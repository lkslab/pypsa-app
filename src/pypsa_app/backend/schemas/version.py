"""Version response schemas"""

from typing import Literal

from pydantic import BaseModel

# The assistant surface: missing from the instance, lacking an LLM config, or usable.
AgentState = Literal["unavailable", "unconfigured", "ready"]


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
    auth_enabled: bool
    runs_enabled: bool
    agent: AgentState
    # Models users may pick for the assistant. The first entry is the default.
    agent_models: list[str]
    # Code execution (assistant tool calls and report cells) is on.
    exec_enabled: bool
    auth: AuthCapabilities
    sharing: SharingCapabilities
    map_style_url: str
    map_style_url_dark: str
