"""The site step: materialise, propose and deliver around a control directory."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import pytest

from runner.plugin.pypsa_app_snapshot import Producer, StoreError, publish
from runner.plugin.pypsa_app_snapshot.__main__ import main
from runner.plugin.pypsa_app_snapshot.site import deliver, materialise_site, propose
from runner.plugin.pypsa_app_snapshot.walk import tier_object
from tests.support.fakes.storeapi import PROJECT, TOKEN

if TYPE_CHECKING:
    from pathlib import Path

    from runner.plugin.pypsa_app_snapshot import HttpStore
    from tests.support.fakes.storeapi import FakeStoreApi


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def put(workdir: Path, rel: str, data: bytes) -> None:
    path = workdir / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def seed(tmp_path: Path, store: HttpStore) -> None:
    """Publish `a.txt` as version 1 from another workdir."""
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a.txt", b"alpha")
    publish(src, tmp_path / "srctier", store, base=None, producer=Producer("write"))


def test_propose_writes_the_document_and_the_blobs_without_network(
    workdir: Path, tier: Path, tmp_path: Path, api: FakeStoreApi
) -> None:
    put(workdir, "a.txt", b"alpha")
    put(workdir, "skip/x.bin", b"x")
    control = tmp_path / "control"

    path = propose(
        workdir, tier, control, run_id="r1", project_id=PROJECT, exclude=("skip",)
    )

    doc = json.loads(path.read_text())
    assert path == control / "proposal.json"
    assert (doc["project_id"], doc["run_id"], doc["base_version"]) == (PROJECT, "r1", 0)
    assert [f["path"] for f in doc["files"]] == ["a.txt"]
    assert doc["blobs"] == [{"hash": sha(b"alpha"), "size": 5}]
    assert tier_object(tier, sha(b"alpha")).read_bytes() == b"alpha"
    assert api.requests == []


def test_propose_after_materialise_names_the_base(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    seed(tmp_path, store)
    assert materialise_site(workdir, tier, store) == 1
    put(workdir, "b.txt", b"beta")

    path = propose(workdir, tier, tmp_path / "c", run_id="r1", project_id=PROJECT)

    doc = json.loads(path.read_text())
    assert doc["base_version"] == 1
    assert doc["blobs"] == [{"hash": sha(b"beta"), "size": 4}]
    assert sorted(f["path"] for f in doc["files"]) == ["a.txt", "b.txt"]


def test_materialise_site_without_a_snapshot_marks_version_zero(
    workdir: Path, tier: Path, store: HttpStore
) -> None:
    put(workdir, "keep.txt", b"k")
    assert materialise_site(workdir, tier, store) == 0
    assert (workdir / "keep.txt").read_bytes() == b"k"
    marker = workdir / ".pypsa-app" / "state" / "snapshot.json"
    assert json.loads(marker.read_text()) == {"version": 0}


def test_materialise_site_prints_progress_and_leaves_lazy_paths_dangling(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    store: HttpStore,
    capsys: pytest.CaptureFixture[str],
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a.txt", b"alpha")
    put(src, "data/big.bin", b"bigbig")
    publish(src, tmp_path / "st", store, base=None, producer=Producer("write"))

    materialise_site(workdir, tier, store, lazy=("data",))

    assert "materialise: fetched 1/1" in capsys.readouterr().out
    assert (workdir / "data/big.bin").is_symlink()
    assert not (workdir / "data/big.bin").exists()


def test_propose_after_a_lazy_materialise_skips_the_unfetched_rows(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    put(src, "a.txt", b"alpha")
    put(src, "data/big.bin", b"bigbig")
    publish(src, tmp_path / "st", store, base=None, producer=Producer("write"))
    materialise_site(workdir, tier, store, lazy=("data",))

    path = propose(workdir, tier, tmp_path / "c", run_id="r1", project_id=PROJECT)

    doc = json.loads(path.read_text())
    assert doc["blobs"] == []
    assert "data/big.bin" in [f["path"] for f in doc["files"]]


def run_and_propose(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore
) -> Path:
    seed(tmp_path, store)
    materialise_site(workdir, tier, store)
    put(workdir, "b.txt", b"beta")
    control = tmp_path / "c"
    propose(workdir, tier, control, run_id="r1", project_id=PROJECT)
    return control


def test_deliver_uploads_listed_blobs_posts_once_and_renames(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    api.requests.clear()
    posts = len(api.snapshot_posts)

    result = deliver(control, tier, store)

    assert (result["version"], result["written"], result["merged"]) == (2, True, False)
    assert len(api.snapshot_posts) == posts + 1
    assert api.snapshot_posts[-1]["base_version"] == 1
    assert api.published(sha(b"beta"))
    assert not (control / "proposal.json").exists()
    assert json.loads((control / "delivered.json").read_text())["version"] == 2
    uploads = [r for r in api.requests if r[0] == "POST" and r[1].endswith("/uploads")]
    assert len(uploads) == 1


def test_a_second_deliver_does_nothing(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    deliver(control, tier, store)
    api.requests.clear()

    assert deliver(control, tier, store) == {}
    assert api.requests == []


def test_a_corrupt_proposal_fails_deliver_loudly(
    tier: Path, tmp_path: Path, store: HttpStore
) -> None:
    control = tmp_path / "c"
    control.mkdir()
    (control / "proposal.json").write_text("{not json")

    with pytest.raises(ValueError, match="property name"):
        deliver(control, tier, store)


def test_a_failing_hub_leaves_the_proposal(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    api.fail = 500

    with pytest.raises(StoreError):
        deliver(control, tier, store)

    assert (control / "proposal.json").exists()
    assert not (control / "delivered.json").exists()


@pytest.mark.parametrize("token", [None, ""])
def test_a_missing_host_or_token_fails_delivery_and_keeps_the_proposal(
    workdir: Path,
    tier: Path,
    tmp_path: Path,
    store: HttpStore,
    capsys: pytest.CaptureFixture[str],
    token: str | None,
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    token_file = tmp_path / "token"
    if token is not None:
        token_file.write_text(token)

    code = main(
        [
            "deliver",
            "--control",
            str(control),
            "--tier",
            str(tier),
            "--host",
            "http://example.invalid",
            "--token-file",
            str(token_file),
            "--project",
            PROJECT,
        ]
    )
    no_host = main(["deliver", "--control", str(control), "--tier", str(tier)])

    assert (code, no_host) == (1, 1)
    err = capsys.readouterr().err
    assert "deliver: no token" in err
    assert "deliver: --host is required" in err
    assert (control / "proposal.json").exists()


def test_cli_delivers_with_a_host_and_token(
    workdir: Path, tier: Path, tmp_path: Path, store: HttpStore, api: FakeStoreApi
) -> None:
    control = run_and_propose(workdir, tier, tmp_path, store)
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN + "\n")

    code = main(
        [
            "deliver",
            "--control",
            str(control),
            "--tier",
            str(tier),
            "--host",
            api.host,
            "--token-file",
            str(token_file),
            "--project",
            PROJECT,
        ]
    )

    assert code == 0
    assert (control / "delivered.json").exists()
