"""One `models/<id>/model.yaml`, strict and schema-checked."""

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

VerifyStage = Literal["prepared", "solved", "collected"]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ConfigLayout(_Frozen):
    """Where a workflow keeps its stock and installed config files."""

    # Candidates, first present wins.
    defaults: tuple[str, ...]
    # The user's config candidates, layered on top of the default.
    installed: tuple[str, ...]
    schema_file: str | None = None


GENERIC_CONFIG = ConfigLayout(
    defaults=("config/config.default.yaml", "config.default.yaml"),
    installed=("config/config.yaml", "config.yaml"),
)


class RunTemplates(_Frozen):
    """What a bundle run builds and verifies, as `{dotted.key}` templates."""

    targets: tuple[str, ...]
    verify: dict[VerifyStage, str]
    base_config: dict[str, Any] = {}
    # Dotted config keys. Each non-empty value is joined with a trailing `/`
    # into the derived `{run_dir}` placeholder.
    run_dir: tuple[str, ...] = ()


class SpecsRules(_Frozen):
    """The specs a model requires from pre-bundle."""

    keys: tuple[str, ...]
    min_nodes_all_countries: int | None = None
    single_horizon_overnight: bool = False
    # The coupled sectors a `sectors` spec may name, besides power only.
    sectors: tuple[str, ...] = ()
    # Spec key id to the dotted config path it sets.
    # `sectors` names the block of sector toggles.
    config_paths: dict[str, str] = {}

    @model_validator(mode="after")
    def _sectors_need_their_block(self) -> Self:
        if self.sectors and "sectors" not in self.config_paths:
            msg = "specs.sectors needs a specs.config_paths.sectors entry"
            raise ValueError(msg)
        return self


class Card(_Frozen):
    """The public description of a model."""

    description: Annotated[str, Field(max_length=600)]
    repository: str
    documentation: str | None
    license: str | None
    model_class: str
    scope: str
    resolution: str
    sectors: list[str]
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    maintainers: list[str] = []


class Workflow(_Frozen):
    """How the app runs the model."""

    repository: str
    pinned_ref: str
    # Workdir-relative directories, trailing slash, that the workflow retrieves
    # into rather than versions.
    retrieved_inputs: tuple[str, ...]
    config: ConfigLayout
    run: RunTemplates
    specs: SpecsRules


class Manifest(_Frozen):
    """One model's `model.yaml`."""

    # Aliased: a field named `schema` would shadow `BaseModel.schema`.
    schema_version: Literal[1] = Field(alias="schema")
    id: str
    display_name: str
    status: Literal["curated", "experimental", "deprecated"]
    card: Card
    workflow: Workflow
