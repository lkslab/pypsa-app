from __future__ import annotations

from runner.sitetier import (
    STORAGE_SUBDIR,
    objects_path,
    output_cache_url,
    storage_prefix_path,
    tier_args,
    tier_root,
)


class TestPaths:
    def test_objects_path_appends_the_subdir(self):
        assert objects_path("/data/cache") == "/data/cache/objects"

    def test_tier_root_is_one_directory_inside_the_store(self):
        assert tier_root("/data/store") == "/data/store/tier"

    def test_storage_prefix_path_appends_the_subdir_and_job_id(self):
        assert (
            storage_prefix_path("/data/cache", "j1")
            == f"/data/cache/{STORAGE_SUBDIR}/j1"
        )

    def test_storage_prefix_path_differs_per_job_id(self):
        assert storage_prefix_path("/data/cache", "j1") != storage_prefix_path(
            "/data/cache", "j2"
        )


def test_cache_query_carries_the_host() -> None:
    assert output_cache_url("app.example:8080") == "pypsa-app://app.example:8080"


def test_cache_query_with_an_empty_host_keeps_the_scheme() -> None:
    assert output_cache_url("") == "pypsa-app://"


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
