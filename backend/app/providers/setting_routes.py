"""The provider settings of the administrator console (openapi.yaml, tag `admin`; spec F6; #48).

    GET /admin/provider-configs    every configuration of the file, and the key settings by name
    GET /admin/provider-settings   the choice per role
    PUT /admin/provider-settings   save it

Administrator only; never cached. No answer holds a key value or a fragment, nor a submitted id
that is not in the file (someone may paste a key into the wrong place).
"""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.dependencies import AdministratorPrincipal, require_administrator
from app.db import DbSession, utc_now
from app.errors import INVALID_REQUEST
from app.invitations.routes import NO_STORE
from app.models import ProviderSetting, User
from app.providers.catalogue import KEY_SETTINGS, ROLES, ProviderName, Role
from app.providers.choice import latest_settings
from app.providers.registry import Providers

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_administrator)])

# Saves take this transaction-level advisory lock, so that each change record's previous id is the
# id of the record before it.
_SAVE_LOCK = 0x49534341_00000048

# components/schemas/ProviderUnusableReason
Reason = Literal[
    "not_in_file", "wrong_role", "disabled", "not_verified", "key_not_set", "no_adapter"
]


class ProviderConfigRoleOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Role
    unusable: list[Reason]


class ProviderConfigOut(BaseModel):
    """Mirrors components/schemas/ProviderConfig."""

    model_config = ConfigDict(extra="forbid")

    id: str
    provider: ProviderName
    api: str
    model_id: str
    endpoint: str
    training_setting: str
    retention: str
    region: str
    transfer_mechanism: str
    verified_at: datetime | None
    enabled: bool
    key_setting: str
    roles: list[ProviderConfigRoleOut]


class ProviderKeySettingOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    present: bool


class ProviderConfigListOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    configs: list[ProviderConfigOut]
    key_settings: list[ProviderKeySettingOut]


class ProviderRoleSettingOut(BaseModel):
    """Mirrors components/schemas/ProviderRoleSetting."""

    model_config = ConfigDict(extra="forbid")

    config_id: str | None
    default_config_id: str
    effective_config_id: str
    updated_by_email: str | None
    updated_at: datetime | None
    unusable: list[Reason]


class ProviderSettingsOut(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retrieval: ProviderRoleSettingOut
    structuring: ProviderRoleSettingOut


class ProviderSettingsUpdate(BaseModel):
    """Mirrors components/schemas/ProviderSettingsUpdate: null is the configuration default."""

    model_config = ConfigDict(extra="forbid")

    retrieval: str | None
    structuring: str | None


def _providers(request: Request) -> Providers:
    providers: Providers = request.app.state.providers
    return providers


@router.get("/provider-configs", response_model=ProviderConfigListOut)
def list_provider_configs(request: Request, response: Response) -> ProviderConfigListOut:
    providers = _providers(request)
    configs = [
        ProviderConfigOut.model_validate(
            {
                **config.model_dump(),
                "key_setting": config.key_setting,
                "roles": [
                    {"role": role, "unusable": providers.unusable(role, config.id)}
                    for role in ROLES
                    if role in config.roles
                ],
            }
        )
        for config in providers.catalogue.provider_configs
    ]
    keys = [
        ProviderKeySettingOut(name=name, present=providers.key_present(name))
        for name in KEY_SETTINGS.values()
    ]
    response.headers.update(NO_STORE)
    return ProviderConfigListOut(configs=configs, key_settings=keys)


def _settings(db: Session, providers: Providers) -> ProviderSettingsOut:
    latest = latest_settings(db)
    emails: dict[object, str] = {
        user_id: email
        for user_id, email in db.execute(
            select(User.id, User.email).where(User.id.in_([r.updated_by for r in latest.values()]))
        )
    }

    def of(role: Role) -> ProviderRoleSettingOut:
        row = latest.get(role)
        chosen = row.provider_config_id if row else None
        default = providers.catalogue.default_for(role)
        saved = row if chosen is not None else None
        return ProviderRoleSettingOut.model_validate(
            {
                "config_id": chosen,
                "default_config_id": default,
                "effective_config_id": chosen or default,
                "updated_by_email": emails.get(saved.updated_by) if saved else None,
                "updated_at": saved.updated_at if saved else None,
                "unusable": providers.unusable(role, chosen or default),
            }
        )

    return ProviderSettingsOut(retrieval=of("retrieval"), structuring=of("structuring"))


@router.get("/provider-settings", response_model=ProviderSettingsOut)
def get_provider_settings(
    request: Request, response: Response, db: DbSession
) -> ProviderSettingsOut:
    response.headers.update(NO_STORE)
    return _settings(db, _providers(request))


def _refusal(providers: Providers, role: Role, config_id: str, reasons: list[str]) -> str:
    """The 422 message of a role. An id that is not in the file is never repeated."""
    if reasons == ["not_in_file"]:
        return f"This {role} configuration is not in the approved list."
    config = providers.catalogue.by_id[config_id]
    words = {
        "wrong_role": f"it does not support the {role} role",
        "disabled": "it is disabled",
        "not_verified": "it has not been verified",
        "key_not_set": f"the key setting {config.key_setting} is not set",
        "no_adapter": f"no {role} adapter exists for its API",
    }
    why = "; ".join(words[reason] for reason in reasons)
    return f"The {role} configuration '{config.id}' cannot be used: {why}."


@router.put("/provider-settings", response_model=ProviderSettingsOut)
def put_provider_settings(
    body: ProviderSettingsUpdate,
    request: Request,
    response: Response,
    db: DbSession,
    administrator: AdministratorPrincipal,
) -> ProviderSettingsOut | JSONResponse:
    providers = _providers(request)
    db.execute(select(func.pg_advisory_xact_lock(_SAVE_LOCK)))
    latest = latest_settings(db)
    errors: list[dict[str, str]] = []
    changes: list[tuple[Role, str | None, str | None]] = []
    for role in ROLES:
        new: str | None = getattr(body, role)
        row = latest.get(role)
        old = row.provider_config_id if row else None
        if new == old:
            continue  # not checked again, and nothing written
        if new is not None:
            reasons = providers.unusable(role, new)
            if reasons:
                message = _refusal(providers, role, new, reasons)
                errors.append({"field": role, "message": message})
        changes.append((role, old, new))
    if errors:  # nothing is saved for either role
        db.rollback()
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content={"detail": INVALID_REQUEST, "errors": errors},
        )
    now = utc_now()  # after the lock: the times follow the order of the changes
    for role, old, new in changes:
        db.add(
            ProviderSetting(
                role=role,
                provider_config_id=new,
                previous_config_id=old,
                updated_by=administrator.user_id,
                updated_at=now,
            )
        )
    db.commit()
    response.headers.update(NO_STORE)
    return _settings(db, providers)
