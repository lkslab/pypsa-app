"""The corpus manifest validates, the store skips cleanly, the build script plans."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from pydantic import ValidationError

from pypsa_app.backend.kernel.record import write_network_record
from scripts.build_chart_corpus import main
from tests.corpus.manifest import (
    MANIFEST,
    SLUG_PATTERN,
    STRESSES,
    CorpusEntry,
    CorpusManifest,
    CorpusOrigin,
    load_manifest,
)
from tests.corpus.store import DIR_ENV, REQUIRED_ENV, CorpusStore, corpus_root

if TYPE_CHECKING:
    from pathlib import Path


def entry_dict(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "slug": "toy",
        "title": "A toy",
        "origin": {"kind": "local", "path": "scripts/seed-networks/missing.nc"},
        "licence": "MIT",
        "kind": "synthetic",
        "region": "none",
        "solved": True,
        "size_mb": 0.1,
        "stresses": ["solved"],
    }
    return {**base, **overrides}


def tiny_network() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2030-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "wind"])
    n.add("Bus", "b0", carrier="AC")
    n.add("Generator", "g0", bus="b0", carrier="wind", p_nom=1.0)
    n.add("Load", "l0", bus="b0", carrier="AC", p_set=[0.5, 0.5])
    return n


def test_checked_in_manifest_validates() -> None:
    manifest = load_manifest()
    assert manifest.version == 1
    assert len(manifest.records) >= 10
    assert len(set(manifest.slugs)) == len(manifest.slugs)
    for entry in manifest.records:
        assert set(entry.stresses) <= STRESSES
        assert entry.notes, f"{entry.slug} says nothing about what it stresses"


def test_load_manifest_defaults_to_checked_in_path() -> None:
    assert load_manifest().slugs == load_manifest(MANIFEST).slugs


@pytest.mark.parametrize("slug", ["Upper", "-lead", "has space", ""])
def test_bad_slug_rejected(slug: str) -> None:
    with pytest.raises(ValidationError, match="should match pattern") as info:
        CorpusEntry.model_validate(entry_dict(slug=slug))
    assert SLUG_PATTERN in str(info.value)


def test_unknown_stress_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown stresses"):
        CorpusEntry.model_validate(entry_dict(stresses=["solved", "fancy"]))


def test_repeated_stress_rejected() -> None:
    with pytest.raises(ValidationError, match="repeat"):
        CorpusEntry.model_validate(entry_dict(stresses=["solved", "solved"]))


def test_solved_flag_and_stress_must_agree() -> None:
    with pytest.raises(ValidationError, match="disagree"):
        CorpusEntry.model_validate(entry_dict(solved=False, stresses=["solved"]))


def test_large_flag_and_stress_must_agree() -> None:
    with pytest.raises(ValidationError, match="must agree"):
        CorpusEntry.model_validate(entry_dict(stresses=["solved", "large"]))
    entry = CorpusEntry.model_validate(
        entry_dict(stresses=["solved", "large"], large=True)
    )
    assert entry.large


def test_duplicate_slug_rejected() -> None:
    with pytest.raises(ValidationError, match="twice"):
        CorpusManifest.model_validate(
            {"version": 1, "records": [entry_dict(), entry_dict()]}
        )


@pytest.mark.parametrize(
    ("origin", "message"),
    [
        ({"kind": "local"}, "needs"),
        ({"kind": "local", "path": "a.nc", "url": "http://x"}, "does not take"),
        ({"kind": "url", "url": "http://x", "sha256": "abc"}, "64 lowercase hex"),
        ({"kind": "builder", "callable": "no_colon"}, "module:name"),
        ({"kind": "pypsa-example"}, "needs"),
    ],
    ids=["local-missing", "local-stray", "url-sha", "builder-shape", "example-missing"],
)
def test_origin_fields_follow_kind(origin: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        CorpusOrigin.model_validate(origin)


def test_origin_describe_is_one_string_per_kind() -> None:
    assert CorpusOrigin(kind="local", path="~/a.nc").describe() == "~/a.nc"
    assert (
        CorpusOrigin(kind="url", url="http://x/y.rar", member="n/a.nc").describe()
        == "http://x/y.rar#n/a.nc"
    )
    assert CorpusOrigin(kind="pypsa-example", name="ac_dc_meshed").describe() == (
        "pypsa-example:ac_dc_meshed"
    )
    assert CorpusOrigin(kind="builder", callable="m:f").describe() == "builder:m:f"


def test_store_slugs_need_no_files(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path / "nowhere", load_manifest())
    assert store.slugs() == load_manifest().slugs
    assert store.available() == ()


def test_store_skips_unbuilt_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(REQUIRED_ENV, raising=False)
    store = CorpusStore(tmp_path, load_manifest())
    slug = store.slugs()[0]
    with pytest.raises(pytest.skip.Exception, match=f"{slug} not built"):
        store.get(slug)


def test_store_fails_unbuilt_record_when_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(REQUIRED_ENV, "1")
    store = CorpusStore(tmp_path, load_manifest())
    slug = store.slugs()[0]
    with pytest.raises(pytest.fail.Exception, match="make chart-corpus"):
        store.get(slug)


def test_store_unknown_slug_is_a_key_error(tmp_path: Path) -> None:
    store = CorpusStore(tmp_path, load_manifest())
    with pytest.raises(KeyError):
        store.get("no-such-slug")


def test_store_serves_built_record(tmp_path: Path) -> None:
    manifest = load_manifest()
    slug = manifest.slugs[0]
    store = CorpusStore(tmp_path, manifest)
    write_network_record(tiny_network(), store.path_of(slug))
    assert store.available() == (slug,)
    record = store.get(slug)
    assert record.slug == slug
    assert record.path == tmp_path / f"{slug}.record"
    assert record.entry is manifest.get(slug)


def test_corpus_root_reads_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(DIR_ENV, str(tmp_path))
    assert corpus_root() == tmp_path
    monkeypatch.delenv(DIR_ENV)
    assert corpus_root().name == "chart-corpus"


def test_corpus_store_fixture(corpus_store: CorpusStore) -> None:
    assert corpus_store.slugs() == load_manifest().slugs
    assert set(corpus_store.available()) <= set(corpus_store.slugs())


def test_build_script_dry_run_lists_every_entry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["--dry-run", "--out", str(tmp_path / "corpus"), "--repo-root", str(tmp_path)]
    )
    out = capsys.readouterr().out
    assert code == 0
    assert not (tmp_path / "corpus").exists()
    for slug in load_manifest().slugs:
        assert f"{slug} " in out
    assert "dry-run" in out
    assert "source absent" in out


def test_build_script_rejects_unknown_slug(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--dry-run", "--out", str(tmp_path), "--only", "no-such-slug"])
    assert code == 2
    assert "unknown slugs" in capsys.readouterr().err
