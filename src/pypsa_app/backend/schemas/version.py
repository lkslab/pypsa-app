"""Version response schemas"""

from typing import Literal

from pydantic import BaseModel

# The assistant surface: lacking an LLM config, or usable.
AgentState = Literal["unconfigured", "ready"]


class AuthCapabilities(BaseModel):
    """What the auth system offers, so the client knows which screens to show."""

    enabled: bool
    registration_enabled: bool
    # True when a self-registered account lands PENDING instead of ACTIVE, so
    # the register page can word its success message accordingly.
    registration_approval: bool
    # True only while auth is on and no user exists yet, i.e. first-run bootstrap.
    setup_required: bool
    password_login_enabled: bool
    oidc_enabled: bool
    # Login button label. None when OIDC is off.
    oidc_provider_name: str | None


class SharingCapabilities(BaseModel):
    """Which sharing settings are on, so the client knows which UI to offer.

    Local mode reports both false: there is only one user, so neither
    instance-wide visibility nor a member search means anything there.
    """

    instance_visible: bool
    member_lookup: bool


class VersionResponse(BaseModel):
    version: str
    pypsa_version: str
    mode: Literal["local", "server"]
    # The instance's billing currency, which cost amounts are in.
    currency: str
    auth_enabled: bool
    runs_enabled: bool
    agent: AgentState
    # Models users may pick for the assistant. The first entry is the default.
    agent_models: list[str]
    auth: AuthCapabilities
    sharing: SharingCapabilities
    # The app can browse and register directories on the user's disk.
    local_files: bool
    # The app stores feedback and turn ratings.
    feedback_inbox: bool
    # Where the current user configures models, None when they may not.
    model_management: Literal["admin_page", "settings_dialog"] | None
    # Where the current user edits instance settings, None when they may not.
    instance_settings: Literal["admin_page", "settings_dialog"] | None
    # False when jobs run in-process and `PIXI_PATH` resolves to nothing.
    pixi_available: bool
    # Usage is gated on wallets, so wallet controls apply.
    billing: bool
    map_style_url: str
    map_style_url_dark: str
