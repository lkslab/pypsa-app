"""OAuth provider ids as plain strings.

Settings imports this instead of providers, which builds authlib state at
import. Must stay in sync with OAUTH_PROVIDERS in providers.py, which checks.
"""

OAUTH_PROVIDER_IDS = ("github",)
