"""Package-wide constants."""

# Name of the app-owned state directory inside every project checkout. Mirrors
# snakedispatch.backends.base.CONTROL_DIR, kept as an own constant because
# snakedispatch is an independent package pypsa_app must not import.
APP_DIR_NAME = ".pypsa-app"
