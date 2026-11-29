"""The hash tiers of `HashResolution` on plain records, no SSH and no filesystem."""

from __future__ import annotations

import pytest

from runner.transports.mirror_hashes import (
    HashResolution,
    Listed,
    Memo,
    Settled,
    parse_memo,
)

MIRROR = "/r/w/mirror"
CACHE = "/r/.cache/output-cache/"
OBJECTS = "/r/.cache/objects"
D1, D2, D3 = "a1" * 32, "b2" * 32, "c3" * 32


def _plain(path: str, size: str = "5", mtime: str = "100") -> Listed:
    return Listed(path, "f", size, mtime)


def _cached(path: str, key: str, size: str = "5", mtime: str = "100") -> Listed:
    return Listed(path, "f", size, mtime, link_target=f"{CACHE}{key}")


def _blob(path: str, digest: str) -> Listed:
    return Listed(path, "f", "5", "100", link_target=f"{OBJECTS}/{digest[:2]}/{digest}")


def _resolution(
    files: list[Listed],
    *,
    dir_links: dict[str, str] | None = None,
    own: dict[str, Memo] | None = None,
    cache: dict[str, Memo] | None = None,
) -> HashResolution:
    return HashResolution(
        files,
        dir_links or {},
        mirror=MIRROR,
        cache_root=CACHE,
        objects_root=OBJECTS,
        own=own or {},
        cache=cache or {},
    )


def _run(
    resolution: HashResolution,
    pointers: dict[str, tuple[str, int]] | None = None,
    digests: dict[str, str] | None = None,
) -> tuple[list[str], Settled]:
    resolution.pointers_wanted()
    todo = resolution.to_hash(pointers or {})
    return [rec.path for rec in todo], resolution.settle(digests or {})


def test_a_blob_link_wins_over_every_later_tier() -> None:
    rec = _blob("one.nc", D1)
    resolution = _resolution([rec], own={"one.nc": Memo("5", "100", D2)})

    todo, settled = _run(resolution, digests={"one.nc": D3})

    assert (todo, settled.hashes) == ([], {"one.nc": D1})


def test_a_pointer_of_the_listed_size_wins_over_the_memo() -> None:
    resolution = _resolution(
        [_cached("one.nc", "key1")], cache={"key1": Memo("5", "100", D2)}
    )

    todo, settled = _run(resolution, pointers={"key1": (D1, 5)})

    assert (todo, settled.hashes) == ([], {"one.nc": D1})


@pytest.mark.parametrize(
    ("memo", "expected_todo", "expected"),
    [
        ({"key1": Memo("5", "100", D2)}, [], D2),
        ({}, ["one.nc"], D3),
    ],
    ids=["memo", "sha256sum"],
)
def test_a_pointer_of_another_size_loses(
    memo: dict[str, Memo], expected_todo: list[str], expected: str
) -> None:
    resolution = _resolution([_cached("one.nc", "key1")], cache=memo)

    todo, settled = _run(
        resolution, pointers={"key1": (D1, 99)}, digests={"one.nc": D3}
    )

    assert (todo, settled.hashes) == (expected_todo, {"one.nc": expected})


def test_a_memo_of_matching_size_and_mtime_wins_over_hashing() -> None:
    resolution = _resolution([_plain("a.txt")], own={"a.txt": Memo("5", "100", D1)})

    todo, settled = _run(resolution)

    assert (todo, settled.hashes) == ([], {"a.txt": D1})


def test_a_memo_of_another_mtime_loses() -> None:
    resolution = _resolution([_plain("a.txt")], own={"a.txt": Memo("5", "99", D1)})

    todo, settled = _run(resolution, digests={"a.txt": D2})

    assert (todo, settled.hashes) == (["a.txt"], {"a.txt": D2})
    assert settled.own_memo == f"a.txt\t5\t100\t{D2}\n"


def test_two_records_on_one_cache_key_hash_once_and_share_the_digest() -> None:
    resolution = _resolution([_cached("one.nc", "key1"), _cached("two.nc", "key1")])

    todo, settled = _run(resolution, digests={"one.nc": D1})

    assert todo == ["one.nc"]
    assert settled.hashes == {"one.nc": D1, "two.nc": D1}
    assert settled.cache_memo == f"key1\t5\t100\t{D1}\n"


def test_a_missing_digest_leaves_its_record_hashless() -> None:
    resolution = _resolution([_plain("a.txt"), _plain("b.txt")])

    todo, settled = _run(resolution, digests={"a.txt": D1})

    assert todo == ["a.txt", "b.txt"]
    assert settled.hashes == {"a.txt": D1}
    assert settled.own_memo == f"a.txt\t5\t100\t{D1}\n"


def test_a_record_on_an_already_memoised_key_takes_that_digest() -> None:
    resolution = _resolution(
        [_cached("one.nc", "key1"), _cached("three.nc", "key1")],
        cache={"key1": Memo("5", "100", D1)},
    )

    todo, settled = _run(resolution)

    assert (todo, settled.hashes) == ([], {"one.nc": D1, "three.nc": D1})


def test_the_own_memo_drops_blob_linked_and_unlisted_paths_sorted_by_key() -> None:
    own = {
        "z.txt": Memo("5", "100", D1),
        "gone.txt": Memo("5", "100", D2),
        "one.nc": Memo("5", "100", D2),
        "b.txt": Memo("5", "100", D3),
    }
    resolution = _resolution(
        [_plain("z.txt"), _blob("one.nc", D1), _plain("b.txt")], own=own
    )

    _, settled = _run(resolution)

    assert settled.own_memo == f"b.txt\t5\t100\t{D3}\nz.txt\t5\t100\t{D1}\n"


def test_the_cache_memo_keeps_unrelated_entries() -> None:
    resolution = _resolution(
        [_cached("one.nc", "key1")], cache={"other": Memo("7", "1", D2)}
    )

    _, settled = _run(resolution, digests={"one.nc": D1})

    assert settled.cache_memo == f"key1\t5\t100\t{D1}\nother\t7\t1\t{D2}\n"


def test_unchanged_input_renders_the_parsed_memo_text_exactly() -> None:
    own_text = f"a.txt\t5\t100\t{D1}\nb.txt\t5\t100\t{D2}\n"
    cache_text = f"key1\t5\t100\t{D3}\nother\t7\t1\t{D2}\n"
    resolution = _resolution(
        [_plain("a.txt"), _plain("b.txt"), _cached("one.nc", "key1")],
        own=parse_memo(own_text),
        cache=parse_memo(cache_text),
    )

    _, settled = _run(resolution)

    assert (settled.own_memo, settled.cache_memo) == (own_text, cache_text)


def test_a_record_outside_the_cache_uses_the_workdir_memo() -> None:
    resolution = _resolution(
        [_plain("a.txt")],
        own={"a.txt": Memo("5", "100", D1)},
        cache={"a.txt": Memo("5", "100", D2)},
    )

    _, settled = _run(resolution, digests={})

    assert settled.hashes == {"a.txt": D1}


def test_a_file_under_a_linked_cache_directory_is_memoised_by_cache_path() -> None:
    resolution = _resolution([_plain("d/sub/a.nc")], dir_links={"d": f"{CACHE}key2"})

    assert resolution.pointers_wanted() == {"key2/sub/a.nc"}
    resolution.to_hash({})
    settled = resolution.settle({"d/sub/a.nc": D1})
    assert settled.cache_memo == f"key2/sub/a.nc\t5\t100\t{D1}\n"
    assert settled.own_memo == ""


def test_pointers_wanted_leaves_out_blob_links_and_records_outside_the_cache() -> None:
    resolution = _resolution(
        [_blob("one.nc", D1), _plain("a.txt"), _cached("two.nc", "key1")]
    )

    assert resolution.pointers_wanted() == {"key1"}


def test_a_step_called_out_of_order_raises() -> None:
    resolution = _resolution([_plain("a.txt")])

    with pytest.raises(RuntimeError):
        resolution.to_hash({})
    resolution.pointers_wanted()
    with pytest.raises(RuntimeError):
        resolution.settle({})
