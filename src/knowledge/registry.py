"""Every `models/*/model.yaml` under a root, validated."""

from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import yaml
from pydantic import ValidationError

from knowledge.cards import Knowledge, orphan_cards
from knowledge.errors import KnowledgeError
from knowledge.manifest import Manifest

_STATUS_ORDER = {"curated": 0, "experimental": 1, "deprecated": 2}
_CARD_DIRS = ("topics", "carriers", "methods")


class ModelEntry(NamedTuple):
    """A manifest with the card and scorecard counts derived from its tree."""

    manifest: Manifest
    cards: int
    scorecards: int


@dataclass(frozen=True)
class Registry:
    """The models under a knowledge root."""

    root: Path

    @classmethod
    def open(cls, root: Path) -> "Registry":
        """Validate every manifest under `root`, or raise `KnowledgeError`."""
        registry = cls(root)
        registry._manifests()
        return registry

    def _manifests(self) -> dict[str, Manifest]:
        found: dict[str, Manifest] = {}
        for path in sorted((self.root / "models").glob("*/model.yaml")):
            where = f"models/{path.parent.name}/model.yaml"
            try:
                manifest = Manifest.model_validate(yaml.safe_load(path.read_text()))
            except (yaml.YAMLError, ValidationError) as exc:
                msg = f"invalid model manifest {where}: {exc}"
                raise KnowledgeError(msg) from exc
            if manifest.id != path.parent.name:
                msg = (
                    f"model manifest {where} has id {manifest.id!r}, "
                    f"expected {path.parent.name!r}"
                )
                raise KnowledgeError(msg)
            found[manifest.id] = manifest
        return found

    def ids(self) -> tuple[str, ...]:
        return tuple(self._manifests())

    def manifest(self, id: str) -> Manifest:  # noqa: A002
        manifests = self._manifests()
        if id not in manifests:
            known = ", ".join(manifests) or "none"
            msg = f"unknown model {id!r}, known models: {known}"
            raise KnowledgeError(msg)
        return manifests[id]

    def knowledge(self, model_id: str | None) -> Knowledge:
        """The handle for one model, or a general-only one without an id.

        Raises `KnowledgeError` for an unknown id or a model card with no
        general twin.
        """
        if model_id is None:
            return Knowledge(self.root)
        manifest = self.manifest(model_id)
        orphans = orphan_cards(self.root, model_id)
        if orphans:
            msg = f"model card {orphans[0]} has no general card under general/"
            raise KnowledgeError(msg)
        return Knowledge(self.root, model_id, manifest.workflow.pinned_ref)

    def models(self) -> list[ModelEntry]:
        """Every model, curated first, then by display name."""
        entries = []
        for manifest in self._manifests().values():
            directory = self.root / "models" / manifest.id
            cards = sum(
                1 for sub in _CARD_DIRS for _ in (directory / sub).rglob("*.md")
            )
            scorecards = sum(
                1 for _ in (directory / "data_quality" / "countries").glob("*.yaml")
            )
            entries.append(ModelEntry(manifest, cards, scorecards))
        return sorted(
            entries,
            key=lambda e: (_STATUS_ORDER[e.manifest.status], e.manifest.display_name),
        )
