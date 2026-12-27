"""Why a run is paused or failed, as codes and configuration ids (#48; the administrator's errors
list). Nothing here reads the text of an exception: only its type, and for a provider error its
kind, provider and configuration id."""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy.exc import InterfaceError, OperationalError

from app.config import ConfigurationError
from app.db import DatabaseUnavailable, utc_now
from app.http_client import DnsResolutionError, FetchTimeoutError
from app.models import ProfileRun
from app.providers import StructuredOutputInvalid
from app.providers.errors import (
    ProviderCallError,
    ProviderConfigurationRefused,
    ProviderError,
    ProviderSettingMissing,
)
from app.redaction import RedactionUnavailable
from app.registries.http import RegistryUnavailable

# components/schemas/RunErrorCode
ErrorCode = Literal[
    "configuration_not_approved",
    "setting_missing",
    "provider_timeout",
    "provider_connection",
    "provider_authentication",
    "provider_rate_limited",
    "provider_rejected",
    "provider_unavailable",
    "provider_invalid_response",
    "provider_unexpected",
    "redaction_unavailable",
    "database_unavailable",
    "network_failed",
    "registry_unavailable",
    "website_unavailable",
    "service_not_configured",
    "interrupted",
    "unexpected",
]

# A dependency reported down with no provider error behind it.
_DEPENDENCY_CODES: dict[str, ErrorCode] = {
    "structuring_provider": "provider_unavailable",
    "retrieval_provider": "provider_unavailable",
    "llm_provider": "provider_unavailable",
    "registry": "registry_unavailable",
    "website": "website_unavailable",
    "database": "database_unavailable",
    "network": "network_failed",
}

_CALL_CODES: dict[str, ErrorCode] = {
    "timeout": "provider_timeout",
    "connection": "provider_connection",
    "authentication": "provider_authentication",
    "rate_limited": "provider_rate_limited",
    "rejected": "provider_rejected",
    "unavailable": "provider_unavailable",
    "invalid_response": "provider_invalid_response",
    "unexpected": "provider_unexpected",
}


@dataclass(frozen=True)
class RunFault:
    code: ErrorCode
    provider: str | None = None
    config_id: str | None = None


def _provider_fault(error: ProviderError) -> RunFault:
    code: ErrorCode = "provider_unexpected"
    if isinstance(error, ProviderConfigurationRefused):
        code = "configuration_not_approved"
    elif isinstance(error, ProviderSettingMissing):
        code = "setting_missing"
    elif isinstance(error, ProviderCallError):
        code = _CALL_CODES.get(error.kind, code)
    elif isinstance(error, StructuredOutputInvalid):
        code = "provider_invalid_response"
    return RunFault(code, error.provider, error.config_id)


def fault_of(error: BaseException) -> RunFault:
    """The fault to record for a failure the executor caught."""
    # `DependencyUnavailable` (app.runs.stages) carries the provider error it stands for.
    dependency = getattr(error, "dependency", None)
    cause = getattr(error, "cause", None)
    if isinstance(cause, ProviderError):
        return _provider_fault(cause)
    if isinstance(dependency, str) and dependency in _DEPENDENCY_CODES:
        return RunFault(_DEPENDENCY_CODES[dependency])
    if isinstance(error, ProviderError):
        return _provider_fault(error)
    if isinstance(error, RedactionUnavailable):
        return RunFault("redaction_unavailable")
    if isinstance(error, ConfigurationError):
        return RunFault("service_not_configured")
    if isinstance(error, OperationalError | InterfaceError | DatabaseUnavailable):
        return RunFault("database_unavailable")
    if isinstance(error, DnsResolutionError | FetchTimeoutError | ConnectionError | TimeoutError):
        return RunFault("network_failed")
    if isinstance(error, RegistryUnavailable):
        return RunFault("registry_unavailable")
    return RunFault("unexpected")


def record_fault(run: ProfileRun, fault: RunFault) -> None:
    """The run is paused or failed: why, and when."""
    run.error_code = fault.code
    # The ids come from the operator's configuration; bounded to the columns all the same.
    run.error_provider = fault.provider[:40] if fault.provider else None
    run.error_config_id = fault.config_id[:200] if fault.config_id else None
    run.errored_at = utc_now()


def clear_fault(run: ProfileRun) -> None:
    """The run resumes, goes on, or ends otherwise."""
    run.error_code = None
    run.error_provider = None
    run.error_config_id = None
    run.errored_at = None
