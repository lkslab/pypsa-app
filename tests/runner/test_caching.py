from __future__ import annotations

from runner.caching import (
    CACHE_QUERY,
    STORAGE_SUBDIR,
    objects_path,
    storage_prefix_path,
    tier_args,
)


class TestPaths:
    def test_objects_path_appends_the_subdir(self):
        assert objects_path("/data/cache") == "/data/cache/objects"

    def test_storage_prefix_path_appends_the_subdir_and_job_id(self):
        assert (
            storage_prefix_path("/data/cache", "j1")
            == f"/data/cache/{STORAGE_SUBDIR}/j1"
        )

    def test_storage_prefix_path_differs_per_job_id(self):
        assert storage_prefix_path("/data/cache", "j1") != storage_prefix_path(
            "/data/cache", "j2"
        )


def test_cache_query_is_the_plugin_scheme() -> None:
    assert CACHE_QUERY == "pypsa-app://"


class TestTierArgs:
    def test_renders_the_documented_flags(self):
        assert tier_args("/data/cache", "j1") == [
            "--cache",
            "--local-storage-prefix",
            "/data/cache/storage/j1",
            "--storage-pypsa-app-root",
            "/data/cache",
        ]

    def test_two_job_ids_give_two_prefixes(self):
        assert tier_args("/data/cache", "j1")[2] != tier_args("/data/cache", "j2")[2]
