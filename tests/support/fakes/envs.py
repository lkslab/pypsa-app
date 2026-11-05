"""A fixed-manifest `EnvSurface` for agent exec tests."""

from __future__ import annotations

from runner.envstore import EnvRef

MANIFEST = "/store/envs/abc/pixi.toml"


class FakeEnvs:
    """An `EnvSurface` returning one fixed manifest, recording the workdirs asked."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.workdirs: list[str] = []

    async def ensure_env(self, workdir: str) -> EnvRef:
        self.workdirs.append(workdir)
        if self.error is not None:
            raise self.error
        return EnvRef(hash="abc", manifest_path=MANIFEST)
