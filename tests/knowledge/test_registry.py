"""The model registry lists manifests and rejects malformed ones."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from knowledge import KnowledgeError, Manifest, Registry
from knowledge.schema import SCHEMA_DIR

FIXTURE = Path(__file__).parent.parent / "fixtures" / "knowledge"


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "base"
    shutil.copytree(FIXTURE / "models", root / "models")
    return root


def _edit(root: Path, change, model: str = "alpha") -> None:
    path = root / "models" / model / "model.yaml"
    data = yaml.safe_load(path.read_text())
    change(data)
    path.write_text(yaml.safe_dump(data))


def test_alpha_is_listed_with_metadata_and_counts():
    (entry,) = Registry.open(FIXTURE).models()
    assert entry.manifest.id == "alpha"
    assert entry.manifest.display_name == "Alpha"
    assert entry.manifest.status == "curated"
    assert entry.manifest.card.currency == "EUR"
    assert (entry.cards, entry.scorecards) == (6, 1)


def test_manifest_by_id_and_unknown_id():
    registry = Registry.open(FIXTURE)
    assert registry.ids() == ("alpha",)
    assert isinstance(registry.manifest("alpha"), Manifest)
    with pytest.raises(KnowledgeError, match="alpha"):
        registry.manifest("nope")


def test_models_order_by_status_then_name(tmp_path):
    root = _copy(tmp_path)
    for name, status in (("b", "deprecated"), ("c", "experimental"), ("a", "curated")):
        shutil.copytree(root / "models" / "alpha", root / "models" / name)

        _edit(
            root,
            lambda d, name=name, status=status: d.update(
                id=name, display_name=name.upper(), status=status
            ),
            model=name,
        )
    order = [e.manifest.id for e in Registry.open(root).models()]
    assert order == ["a", "alpha", "c", "b"]


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.update(extra=1),
        lambda d: d["card"].pop("scope"),
        lambda d: d.update(schema=2),
        lambda d: d.update(id="beta"),
    ],
    ids=["unknown-key", "missing-field", "schema-2", "id-mismatch"],
)
def test_malformed_manifest_fails(tmp_path, change):
    root = _copy(tmp_path)
    _edit(root, change)
    with pytest.raises(KnowledgeError):
        Registry.open(root)


def test_committed_manifest_schema_matches_generated():
    committed = json.loads((SCHEMA_DIR / "manifest.schema.json").read_text())
    assert committed == Manifest.model_json_schema()
