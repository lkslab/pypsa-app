"""testbench configuration - env vars, prefix TESTBENCH_."""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class BenchConfig(BaseSettings):
    """Settings for testbench - target instance, sim, budgets, receiver, CLI."""

    model_config = SettingsConfigDict(env_prefix="TESTBENCH_")

    app_url: str = "http://localhost:8000"
    app_user: str | None = None
    app_email: str | None = None
    app_password: str | None = None
    workflow_url: str = "https://github.com/PyPSA/pypsa-eur"
    workflow_ref: str | None = None
    assistant_model: str | None = None
    # The provider a launched instance's assistant is pointed at (`testbench evals
    # run --launch`): one OpenAI-compatible endpoint, a comma-separated model
    # list whose first entry is the default. Unset, a launched batch is a
    # config error; a `--base-url` batch leaves the target's own settings alone.
    assistant_base_url: str | None = None
    assistant_api_key: str | None = None
    assistant_models: str = ""
    # Unset, `--launch` copies the connection the app's own data dir holds
    # (the one `pypsa-app` serves by default).
    assistant_from_data_dir: Path = Path.home() / ".local/share/pypsa-app"
    sim_model: str = "claude-sonnet-4-5"
    sim_base_url: str = "https://api.anthropic.com/v1/"
    sim_api_key: str | None = None
    # The sim user's sampling temperature; unset leaves the endpoint's default.
    sim_temperature: float | None = None
    # A batch-wide cap on what its runs may cost, in EUR, as the app's
    # ledger charged it. Unset, no cap.
    budget_eur: float | None = None
    # The review's judge; unset, the sim model on the sim endpoint.
    judge_model: str | None = None
    # Under the testbench project itself (`tools/testbench/results`), whatever the
    # cwd, so a batch run and a browse from the repo root find the same files.
    results_dir: Path = Path(__file__).resolve().parents[1] / "results"
    # `evals run --reuse` skips a trial recorded within this many days.
    reuse_window_days: int = 7
    turn_timeout: float = 900
    run_timeout: float = 14400
    sim_timeout: float = 240
    workflow_timeout: float = 600
    poll_interval: float = 5
    # A study customer with an agenda raises one adjustment per reply, so
    # the scoping alone can take a dozen turns before CONFIRMED.
    max_turns: int = 22
    max_oracle: int = 2
    # A study with a few referee rounds and a resume turn passes 4M input tokens.
    token_cap: int = 8_000_000
    data_dir: Path = Path.home() / ".testbench"
    # The data dir of the instance under test, when it runs on this machine:
    # lets the evidence include app-owned files the API hides (the folded
    # config a bundle run executed, for the judge).
    instance_data_dir: Path | None = None
    host: str = "127.0.0.1"
    port: int = 4318
    # Set, `POST /v1/traces` requires `Authorization: Bearer <token>`; unset, the
    # receiver is open (the localhost default).
    receiver_token: SecretStr | None = None
    # Salt for the user and project hashes of instances the console launches.
    instance_salt: str = "testbench-local"
    # Spans older than this many days are deleted by the sweep; unset keeps all.
    retention_days: int | None = None
    # Seconds between sweeps (the first runs at startup).
    sweep_interval_s: float = 3600
    # The app's OTEL `service.name`. Set, the sweep deletes sessions of that
    # service that the admin list no longer holds; unset, it never does.
    app_service_name: str | None = None
    # Proxy addresses uvicorn trusts `X-Forwarded-*` headers from (comma-separated).
    forwarded_allow_ips: str = "127.0.0.1"
    # How the app is started (`testbench up`, `testbench evals run --launch`,
    # `testbench evals browse`), run from `app_repo` so the checkout's `.env`
    # and static bundle are found. Split with shlex.
    app_command: str = "uv run pypsa-app"
    # The pypsa-app checkout; default: the repo this project lives in.
    app_repo: Path | None = None
    app_boot_timeout: float = 180
    # Env-only so the token is never stored or returned by the API.
    repo_url: str | None = None
    repo_token: SecretStr | None = None

    @model_validator(mode="after")
    def _auth_credentials_are_all_or_none(self) -> BenchConfig:
        creds = (self.app_user, self.app_email, self.app_password)
        if any(creds) and not all(creds):
            msg = "app_user, app_email and app_password must all be set or all unset"
            raise ValueError(msg)
        return self

    def priced_models(self) -> tuple[str, ...]:
        """The models the console prices: the sim's and the judge's, once each."""
        judge = self.judge_model or self.sim_model
        return tuple(dict.fromkeys((self.sim_model, judge)))

    @property
    def assistant_model_list(self) -> list[str]:
        """`assistant_models` split on commas, blanks dropped."""
        return [m.strip() for m in self.assistant_models.split(",") if m.strip()]

    @property
    def app_repo_path(self) -> Path:
        """`app_repo`, or the repo root above `tools/testbench`."""
        if self.app_repo is not None:
            return self.app_repo.expanduser().resolve()
        return Path(__file__).resolve().parents[3]

    @property
    def pr_ready(self) -> bool:
        """Whether both the repo URL and token are set, so a `pr` trigger can run."""
        return bool(
            self.repo_url and self.repo_token and self.repo_token.get_secret_value()
        )

    @property
    def auth_enabled(self) -> bool:
        """Whether server-mode login credentials are configured."""
        return all((self.app_user, self.app_email, self.app_password))

    @property
    def db_path(self) -> Path:
        """The receiver's single SQLite file, under data_dir."""
        return self.data_dir / "spans.sqlite"

    @property
    def endpoint(self) -> str:
        """The receiver's own base URL (host:port), for the app to export to."""
        return f"http://{self.host}:{self.port}"

    def instance_telemetry_env(self) -> dict[str, str]:
        """Env that makes a launched app export full-content traces to this console."""
        env = {
            "OTEL_EXPORTER_OTLP_ENDPOINT": self.endpoint,
            "TELEMETRY_LEVEL": "content",
            "TELEMETRY_SALT": self.instance_salt,
        }
        if self.receiver_token is not None:
            token = self.receiver_token.get_secret_value()
            env["OTEL_EXPORTER_OTLP_HEADERS"] = f"Authorization=Bearer%20{token}"
        return env
