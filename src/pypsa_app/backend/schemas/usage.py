"""Usage response schemas, money in integer micro-units of positive spend."""

import uuid
from datetime import date

from pydantic import BaseModel

from pypsa_app.backend.models import Meter


class MeWalletResponse(BaseModel):
    """The current user's wallet, only the currency when gating is off."""

    currency: str
    gating: bool
    balance: int | None = None
    monthly_credit: int | None = None
    hard_limit: bool | None = None
    next_top_up: date | None = None


class ResourceUsage(BaseModel):
    resource: str | None
    unit: str | None
    quantity: float
    amount: int


class MeterUsage(BaseModel):
    meter: Meter
    # Set when every row of the meter shares one unit.
    unit: str | None
    quantity: float
    amount: int
    resources: list[ResourceUsage]


class ProjectUsage(BaseModel):
    # None for usage whose project is gone.
    project_id: uuid.UUID | None
    project_name: str | None
    amount: int
    runs: int
    sessions: int


class DailyUsage(BaseModel):
    day: date
    meter: Meter
    quantity: float
    amount: int


class MeUsageResponse(BaseModel):
    month: str
    currency: str
    priced: bool
    total: int
    meters: list[MeterUsage]
    projects: list[ProjectUsage]
    daily: list[DailyUsage]
    first_month: str | None


class AdminUserUsage(BaseModel):
    user_id: uuid.UUID
    username: str
    balance: int
    # Null for a user without a wallet.
    monthly_credit: int | None
    hard_limit: bool | None
    by_meter: dict[Meter, int]
    total: int


class AdminUsageResponse(BaseModel):
    month: str
    # The earliest month with usage, the lower bound of the month navigator.
    first_month: str | None = None
    currency: str
    priced: bool
    total: int
    outstanding_credit: int
    daily: list[DailyUsage]
    users: list[AdminUserUsage]
