"""Approved provider configurations (spec F6, Data model: ProviderConfig).

The rows mirror the provider configuration file (`app.providers.catalogue`), written at startup,
so that usage records (#12) and the administrator's choice per role (#49) can refer to them. A
configuration removed from the file is kept, disabled, because past usage records refer to it.
There is no key column: API keys are never written to the database.

`ProviderSetting` is the administrator's choice per role (#48), one row per change: the latest row
of a role (by `seq`) is the choice, and the rows are the change record of the usage log.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

PROVIDERS = ("anthropic", "google", "openai", "mistral", "perplexity")


class ProviderConfig(Base):
    __tablename__ = "provider_configs"
    __table_args__ = (
        CheckConstraint(
            "provider IN (" + ", ".join(repr(name) for name in PROVIDERS) + ")", name="provider"
        ),
    )

    # The id written in the configuration file, e.g. "gemini-flash-structuring".
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    provider: Mapped[str] = mapped_column(String(40))
    api: Mapped[str] = mapped_column(String(200))
    model_id: Mapped[str] = mapped_column(String(200))
    endpoint: Mapped[str] = mapped_column(String(500))
    training_setting: Mapped[str] = mapped_column(String(200))
    retention: Mapped[str] = mapped_column(String(200))
    region: Mapped[str] = mapped_column(String(200))
    transfer_mechanism: Mapped[str] = mapped_column(String(200))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    enabled: Mapped[bool] = mapped_column(Boolean)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProviderSetting(Base):
    __tablename__ = "provider_settings"
    __table_args__ = (
        CheckConstraint("role IN ('retrieval', 'structuring')", name="role"),
        Index("ix_provider_settings_role_seq", "role", "seq"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # The order of the changes, whatever their times: saves are serialised (`setting_routes`).
    seq: Mapped[int] = mapped_column(BigInteger, Identity(always=True))
    role: Mapped[str] = mapped_column(String(20))
    # Null: the configuration default. Ids only, no foreign key: a removed id stays chosen.
    provider_config_id: Mapped[str | None] = mapped_column(String(100))
    previous_config_id: Mapped[str | None] = mapped_column(String(100))
    updated_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
