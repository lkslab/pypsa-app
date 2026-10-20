"""The visible workdir: resolution guards, listing and size-limited writes."""

import os
import stat
import uuid
from pathlib import Path

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ForbiddenError, NotFoundError, PayloadTooLargeError
from pypsa_app.backend.models import Project
from pypsa_app.backend.workdir.guest_stat import guest_symlink_target
from pypsa_app.backend.workdir.paths import (
    WorkflowNotReadyError,
    app_dir,
    ensure_app_dir,
    project_dir,
    snakemake_cache_dir,
)
from pypsa_app.backend.workdir.tree import (
    WorkdirEntry,
    list_workdir,
    resolve_visible,
    resolve_workdir_file,
    top_level_symlinks,
    write_workdir_file,
)
from tests.helpers.workdir import (
    link_cached_output,
    pseudo_link,
    put_file,
)
from tests.helpers.xattr import plant_guest_stat


def put_cache_file(rel_path: str, data: bytes = b"cached bytes") -> Path:
    """A file under the shared snakemake cache, as if snakemake had moved it there."""
    path = snakemake_cache_dir() / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def pseudo_link_with_nul_target(project: Project, rel_path: str) -> Path:
    """A pseudo-symlink whose raw target text carries an embedded NUL byte.

    `guest_symlink_target` decodes this to `None` (the symlink-target decoder
    refuses to hand back an undecodable target), even though the xattr's mode
    still says `S_ISLNK` — the gap `write_workdir_file`'s pre-write unlink
    check must not miss.
    """
    path = project_dir(project) / rel_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"results/\x00nope.txt")
    plant_guest_stat(path, uid=os.getuid(), gid=os.getgid(), mode=stat.S_IFLNK | 0o777)
    return path


def _detached(**kwargs) -> Project:
    """A Project that was never persisted, enough for pure path math."""
    return Project(id=uuid.uuid4(), name="p", **kwargs)


def test_app_dir_stays_out_of_the_listing_and_resolution(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    put_file(project, "Snakefile")

    assert [e.path for e in list_workdir(project)] == ["Snakefile"]
    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, ".pypsa-app/project.json")


def test_resolve_returns_the_file_inside_the_workdir(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "data/input.csv")

    resolved = resolve_workdir_file(project, "data/input.csv")

    assert resolved == project_dir(project) / "data" / "input.csv"
    assert resolved.is_file()


def test_resolve_reads_inside_a_registered_directory(registered_env) -> None:
    _db, _user, project = registered_env
    put_file(project, "config/config.yaml", b"scenario: base\n")

    resolved = resolve_workdir_file(project, "config/config.yaml")

    assert resolved == Path(project.path) / "config" / "config.yaml"
    assert resolved.read_bytes() == b"scenario: base\n"


def test_resolve_rejects_parent_traversal(store_env) -> None:
    _db, _user, project = store_env
    outside = project_dir(project).parent / "outside.txt"
    outside.write_bytes(b"secret")

    with pytest.raises(ForbiddenError):
        resolve_workdir_file(project, "../outside.txt")


def test_resolve_rejects_parent_traversal_out_of_a_registered_dir(
    registered_env,
) -> None:
    _db, _user, project = registered_env
    outside = Path(project.path).parent / "outside.txt"
    outside.write_bytes(b"secret")

    with pytest.raises(ForbiddenError):
        resolve_workdir_file(project, "../outside.txt")


def test_resolve_rejects_absolute_paths(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(ForbiddenError):
        resolve_workdir_file(project, "/etc/passwd")


def test_resolve_rejects_symlink_escape(store_env, tmp_path: Path) -> None:
    _db, _user, project = store_env
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    (project_dir(project) / "link.txt").symlink_to(secret)

    with pytest.raises(ForbiddenError):
        resolve_workdir_file(project, "link.txt")


def test_resolve_rejects_dot_prefixed_segments(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, ".git/config")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, ".git/config")


def test_resolve_follows_a_cached_output_symlink(store_env) -> None:
    """A cache hit resolves and reads the cached bytes, and lists as a file
    with the cached size.
    """
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    link_cached_output(project, "results/shared.txt", cache_file)

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved.read_bytes() == b"cached bytes"
    assert list_workdir(project, "results") == [
        WorkdirEntry("shared.txt", "results/shared.txt", "file", len(b"cached bytes"))
    ]


def test_resolve_follows_a_cached_output_symlink_in_a_registered_directory(
    registered_env,
) -> None:
    _db, _user, project = registered_env
    cache_file = put_cache_file("output-cache/abc123")
    link_cached_output(project, "results/shared.txt", cache_file)

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved.read_bytes() == b"cached bytes"


def test_resolve_rejects_a_dot_prefixed_key_even_into_the_cache(store_env) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    link_cached_output(project, ".pypsa-app/x", cache_file)

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, ".pypsa-app/x")


def test_list_of_a_cache_directory_symlink_lists_its_children(store_env) -> None:
    """A `directory()` cache hit restores as a symlink whose resolved target
    is a directory. Listing it must key children on the request path, not
    the resolved (out-of-root) target, and never raise a bare ValueError.
    """
    _db, _user, project = store_env
    cache_dir = snakemake_cache_dir() / "output-cache" / "bundle-hash"
    cache_dir.mkdir(parents=True)
    (cache_dir / "part1.csv").write_bytes(b"ab")
    link_cached_output(project, "results/bundle", cache_dir)

    entries = list_workdir(project, "results/bundle")

    assert entries == [WorkdirEntry("part1.csv", "results/bundle/part1.csv", "file", 2)]


def test_resolve_returns_the_resolved_cache_target_not_the_link(store_env) -> None:
    """TOCTOU guard. The returned path is the cache target itself, not the
    still-live symlink, so a later open cannot be retargeted by flipping the
    link after this check has already run.
    """
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    link = link_cached_output(project, "results/shared.txt", cache_file)

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved == cache_file.resolve()
    assert resolved != link
    assert not resolved.is_symlink()


def test_resolve_rejects_a_symlink_aliasing_the_hidden_tree(store_env) -> None:
    """A symlink whose own key carries no dot segment but whose target does
    (an alias committed inside a cloned workflow repo) must not expose the
    dot-hidden app tree.
    """
    _db, _user, project = store_env
    ensure_app_dir(project)

    (project_dir(project) / "alias").symlink_to(app_dir(project))

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "alias/project.json")


def test_list_rejects_a_symlink_aliasing_the_hidden_tree(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)

    (project_dir(project) / "alias").symlink_to(app_dir(project))

    with pytest.raises(NotFoundError):
        list_workdir(project, "alias")


def test_resolve_rejects_a_symlink_reading_the_workdirs_git_config(store_env) -> None:
    """A symlink can alias `.git/config` directly, which can carry a
    credentialed clone URL, without any dot segment in its own key.
    """
    _db, _user, project = store_env
    put_file(project, ".git/config", b"[remote]\nurl = https://user:pw@host/repo\n")
    (project_dir(project) / "leaf.json").symlink_to(
        project_dir(project) / ".git" / "config"
    )

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "leaf.json")


def test_resolve_missing_file_raises(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "data/nope.csv")


# --- pseudo-symlinks (guest-written, xattr-carrying regular files) ---------


def test_resolve_follows_a_pseudo_symlink_into_the_cache(store_env) -> None:
    """A run microVM records a guest symlink as a regular file carrying an
    xattr rather than a real symlink. It must resolve exactly like the real
    cache-hit symlink case.
    """
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    pseudo_link(project, "results/shared.txt", str(cache_file))

    resolved = resolve_workdir_file(project, "results/shared.txt")

    assert resolved == cache_file.resolve()
    assert resolved.read_bytes() == b"cached bytes"


def test_resolve_follows_a_relative_pseudo_symlink_into_a_sibling_file(
    store_env,
) -> None:
    _db, _user, project = store_env
    put_file(project, "results/other.txt", b"sibling bytes")
    pseudo_link(project, "results/alias.txt", "other.txt")

    resolved = resolve_workdir_file(project, "results/alias.txt")

    assert resolved == project_dir(project) / "results" / "other.txt"
    assert resolved.read_bytes() == b"sibling bytes"


def test_resolve_rejects_a_pseudo_symlink_pointing_outside_both_containments(
    store_env,
) -> None:
    _db, _user, project = store_env
    pseudo_link(project, "leaf.txt", "/etc/passwd")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "leaf.txt")


def test_resolve_rejects_a_pseudo_symlink_pointing_at_a_missing_target(
    store_env,
) -> None:
    _db, _user, project = store_env
    pseudo_link(project, "leaf.txt", "results/nope.txt")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "leaf.txt")


def test_resolve_rejects_a_pseudo_symlink_aliasing_the_hidden_tree(
    store_env,
) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    pseudo_link(project, "sub/alias.json", "../.pypsa-app/project.json")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "sub/alias.json")


def test_list_shows_a_pseudo_symlinks_target_size(store_env) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    pseudo_link(project, "results/shared.txt", str(cache_file))

    assert list_workdir(project, "results") == [
        WorkdirEntry("shared.txt", "results/shared.txt", "file", len(b"cached bytes"))
    ]


def test_list_shows_zero_size_for_a_pseudo_symlink_with_a_missing_target(
    store_env,
) -> None:
    _db, _user, project = store_env
    pseudo_link(project, "results/dangling.txt", "results/nope.txt")

    assert list_workdir(project, "results") == [
        WorkdirEntry("dangling.txt", "results/dangling.txt", "file", 0)
    ]


def test_list_shows_zero_size_for_a_pseudo_symlink_outside_containment(
    store_env,
) -> None:
    """A listing must never become a metadata oracle. A guest-controlled
    target string pointing at a host path outside both the project root and
    the shared cache (here `/etc/passwd`) reports as size 0, not the real
    file's size or existence, the same as a missing target.
    """
    _db, _user, project = store_env
    pseudo_link(project, "results/escape.txt", "/etc/passwd")

    assert list_workdir(project, "results") == [
        WorkdirEntry("escape.txt", "results/escape.txt", "file", 0)
    ]


def test_resolve_rejects_a_pseudo_symlink_chain(store_env) -> None:
    """`_resolve_pseudo_symlink` follows exactly one hop: a pseudo-symlink
    whose target is itself another pseudo-symlink refuses like a dangling
    link, rather than serving the intermediate link's raw target text.
    """
    _db, _user, project = store_env
    put_file(project, "results/real.txt", b"real bytes")
    pseudo_link(project, "results/inner.txt", "real.txt")
    pseudo_link(project, "results/outer.txt", "inner.txt")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "results/outer.txt")


def test_resolve_rejects_a_pseudo_symlink_pointing_at_a_directory(store_env) -> None:
    """A directory target 404s the same way a dangling link does, rather
    than serving the directory's own inode metadata as a file.
    """
    _db, _user, project = store_env
    (project_dir(project) / "results" / "adir").mkdir(parents=True)
    pseudo_link(project, "results/to_dir.txt", "adir")

    with pytest.raises(NotFoundError):
        resolve_workdir_file(project, "results/to_dir.txt")


def test_list_shows_zero_size_for_a_pseudo_symlink_chain(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "results/real.txt", b"real bytes")
    pseudo_link(project, "results/inner.txt", "real.txt")
    pseudo_link(project, "results/outer.txt", "inner.txt")

    entries = {e.name: e for e in list_workdir(project, "results")}

    assert entries["outer.txt"] == WorkdirEntry(
        "outer.txt", "results/outer.txt", "file", 0
    )


def test_list_shows_zero_size_for_a_pseudo_symlink_pointing_at_a_directory(
    store_env,
) -> None:
    _db, _user, project = store_env
    (project_dir(project) / "results" / "adir").mkdir(parents=True)
    pseudo_link(project, "results/to_dir.txt", "adir")

    entries = {e.name: e for e in list_workdir(project, "results")}

    assert entries["to_dir.txt"] == WorkdirEntry(
        "to_dir.txt", "results/to_dir.txt", "file", 0
    )


def test_write_over_a_nul_target_pseudo_symlink_unlinks_it_first(store_env) -> None:
    """A pseudo-symlink whose target text embeds a NUL byte fails to decode
    (`guest_symlink_target` returns `None`), but its xattr mode still says
    `S_ISLNK`. The pre-write unlink must key off that mode, or the upload
    writes through into a file still carrying the link xattr instead of
    replacing it.
    """
    _db, _user, project = store_env
    pseudo_link_with_nul_target(project, "results/nul.txt")

    entry = write_workdir_file(
        project, "results/nul.txt", [b"new bytes"], max_bytes=100
    )

    assert entry == WorkdirEntry("nul.txt", "results/nul.txt", "file", 9)
    written = project_dir(project) / "results" / "nul.txt"
    assert written.read_bytes() == b"new bytes"
    assert guest_symlink_target(written) is None


def test_write_to_a_pseudo_symlink_replaces_it_without_touching_the_cache(
    store_env,
) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    pseudo_link(project, "results/shared.txt", str(cache_file))

    entry = write_workdir_file(
        project, "results/shared.txt", [b"new bytes"], max_bytes=100
    )

    assert entry == WorkdirEntry("shared.txt", "results/shared.txt", "file", 9)
    assert cache_file.read_bytes() == b"cached bytes"
    written = project_dir(project) / "results" / "shared.txt"
    assert not written.is_symlink()
    assert written.read_bytes() == b"new bytes"


# --- listing --------------------------------------------------------------


def test_list_root_puts_dirs_first_then_files_case_insensitive(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "config.yaml", b"cfg")
    put_file(project, "Zeta.txt", b"ab")
    put_file(project, "Results/deep/b.csv", b"abcd")
    put_file(project, "data/a.csv", b"ab")

    entries = list_workdir(project)

    assert entries == [
        WorkdirEntry("data", "data", "dir", None),
        WorkdirEntry("Results", "Results", "dir", None),
        WorkdirEntry("config.yaml", "config.yaml", "file", 3),
        WorkdirEntry("Zeta.txt", "Zeta.txt", "file", 2),
    ]


def test_list_subdirectory_returns_direct_children_with_full_paths(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "data/a.csv", b"ab")
    put_file(project, "data/deep/b.csv", b"abcd")

    entries = list_workdir(project, "data")

    assert entries == [
        WorkdirEntry("deep", "data/deep", "dir", None),
        WorkdirEntry("a.csv", "data/a.csv", "file", 2),
    ]


def test_list_skips_dot_prefixed_names(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, ".git/config")
    put_file(project, ".snakemake/log.txt")
    put_file(project, "data/.hidden")
    put_file(project, "data/kept.csv")

    assert [e.path for e in list_workdir(project)] == ["data"]
    assert [e.path for e in list_workdir(project, "data")] == ["data/kept.csv"]


def test_list_rejects_dot_segments_and_traversal(store_env) -> None:
    _db, _user, project = store_env
    ensure_app_dir(project)
    put_file(project, "data/kept.csv")

    with pytest.raises(ForbiddenError):
        list_workdir(project, "data/../.git")
    with pytest.raises(NotFoundError):
        list_workdir(project, ".pypsa-app")


def test_list_of_a_file_raises(store_env) -> None:
    _db, _user, project = store_env
    put_file(project, "config.yaml")

    with pytest.raises(NotFoundError):
        list_workdir(project, "config.yaml")


def test_list_of_a_missing_subdirectory_raises(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(NotFoundError):
        list_workdir(project, "nope")


def test_list_of_a_registered_directory_hides_dotfiles(registered_env) -> None:
    _db, _user, project = registered_env
    put_file(project, "Snakefile", b"rule all:\n")
    put_file(project, ".pypsa-app/project.json", b"{}")

    assert [e.path for e in list_workdir(project)] == ["Snakefile"]


def test_list_of_a_missing_workdir_is_empty(app_factory) -> None:
    app_factory()

    assert list_workdir(_detached()) == []


# --- writing --------------------------------------------------------------


def test_write_creates_parents_and_reports_the_entry(store_env) -> None:
    _db, _user, project = store_env

    entry = write_workdir_file(
        project, "data/sub/new.txt", [b"ab", b"cd"], max_bytes=100
    )

    assert entry == WorkdirEntry("new.txt", "data/sub/new.txt", "file", 4)
    written = project_dir(project) / "data" / "sub" / "new.txt"
    assert written.read_bytes() == b"abcd"


def test_write_accepts_a_networks_key_as_repo_content(store_env) -> None:
    _db, _user, project = store_env

    entry = write_workdir_file(project, "networks/n.nc", [b"x"], max_bytes=100)

    assert entry == WorkdirEntry("n.nc", "networks/n.nc", "file", 1)


def test_write_lands_in_a_registered_directory(registered_env) -> None:
    _db, _user, project = registered_env

    entry = write_workdir_file(project, "data/new.txt", [b"abcd"], max_bytes=100)

    assert entry == WorkdirEntry("new.txt", "data/new.txt", "file", 4)
    assert (Path(project.path) / "data" / "new.txt").read_bytes() == b"abcd"


def test_write_before_the_clone_refuses(app_factory) -> None:
    app_factory()
    with new_session() as db:
        project = Project(name="p")
        db.add(project)
        db.commit()
        db.refresh(project)

        with pytest.raises(WorkflowNotReadyError):
            write_workdir_file(project, "config.yaml", [b"x"], max_bytes=100)

        # Nothing was created, so a later clone still finds an empty target.
        assert not project_dir(project).exists()


def test_write_refuses_escapes(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(ForbiddenError):
        write_workdir_file(project, "../evil.txt", [b"x"], max_bytes=100)


def test_write_to_a_cache_symlink_replaces_it_without_touching_the_cache(
    store_env,
) -> None:
    _db, _user, project = store_env
    cache_file = put_cache_file("output-cache/abc123")
    link = link_cached_output(project, "results/shared.txt", cache_file)
    assert link.is_symlink()

    entry = write_workdir_file(
        project, "results/shared.txt", [b"new bytes"], max_bytes=100
    )

    assert entry == WorkdirEntry("shared.txt", "results/shared.txt", "file", 9)
    assert cache_file.read_bytes() == b"cached bytes"
    written = project_dir(project) / "results" / "shared.txt"
    assert not written.is_symlink()
    assert written.read_bytes() == b"new bytes"


def test_write_over_the_limit_raises_and_leaves_no_file(store_env) -> None:
    _db, _user, project = store_env

    with pytest.raises(PayloadTooLargeError, match="too large"):
        write_workdir_file(project, "data/big.bin", [b"x" * 6], max_bytes=5)

    assert not (project_dir(project) / "data" / "big.bin").exists()


# --- top-level symlinks and the bare guard ----------------------------------


def test_top_level_symlinks_lists_a_root_link_and_not_a_nested_one(
    store_env, tmp_path: Path
) -> None:
    _db, _user, project = store_env
    root = project_dir(project)
    target = tmp_path / "shared"
    target.mkdir()
    (root / "results").symlink_to(target)
    put_file(project, "Snakefile")
    (root / "sub").mkdir()
    (root / "sub" / "inner").symlink_to(target)

    assert top_level_symlinks(project) == ["results"]


def test_visible_key_resolution_allows_a_missing_key_only_when_not_required(
    store_env,
) -> None:
    _db, _user, project = store_env

    assert resolve_visible(project, "new/file.txt", must_exist=False) == (
        project_dir(project).resolve() / "new" / "file.txt"
    )
    with pytest.raises(NotFoundError):
        resolve_visible(project, "new/file.txt", must_exist=True)
    with pytest.raises(NotFoundError):
        resolve_visible(project, ".git/config", must_exist=False)
