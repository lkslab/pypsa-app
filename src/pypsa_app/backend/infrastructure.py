"""Server-mode infrastructure check, shared by the api boot and the worker."""

from pypsa_app.backend.settings import Settings


def check_server_infrastructure(settings: Settings) -> None:
    """Refuse to boot server mode without the full stack. Local mode needs none.

    Auth is always on and the first-run setup page provisions the initial admin,
    so no auth method is set in env.
    """
    if settings.is_local:
        return
    if not settings.database_url.startswith("postgresql"):
        msg = "DATABASE_URL must be a postgresql URL for MODE=server"
        raise RuntimeError(msg)
    if not settings.redis_url:
        msg = "REDIS_URL is required for MODE=server"
        raise RuntimeError(msg)
    needs_exec_host = settings.exec_runtime != "disabled"
    if (needs_exec_host or settings.exec_host_url) and not (
        settings.exec_host_url and settings.exec_host_secret
    ):
        msg = (
            "EXEC_HOST_URL and EXEC_HOST_SECRET are required when "
            "EXEC_RUNTIME is not 'disabled', and EXEC_HOST_SECRET whenever "
            "EXEC_HOST_URL is set"
        )
        raise RuntimeError(msg)
