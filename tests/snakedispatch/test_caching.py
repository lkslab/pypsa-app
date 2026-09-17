from __future__ import annotations

from snakedispatch.caching import (
    OUTPUT_CACHE_ENV,
    OUTPUT_CACHE_SUBDIR,
    STORAGE_SUBDIR,
    cache_args,
    cache_env,
    output_cache_path,
    storage_prefix_path,
)


class TestPaths:
    def test_output_cache_path_appends_the_subdir(self):
        assert output_cache_path("/data/cache") == f"/data/cache/{OUTPUT_CACHE_SUBDIR}"

    def test_storage_prefix_path_appends_the_subdir_and_job_id(self):
        assert (
            storage_prefix_path("/data/cache", "j1")
            == f"/data/cache/{STORAGE_SUBDIR}/j1"
        )

    def test_storage_prefix_path_differs_per_job_id(self):
        assert storage_prefix_path("/data/cache", "j1") != storage_prefix_path(
            "/data/cache", "j2"
        )


class TestCacheEnv:
    def test_renders_the_output_cache_env_var(self):
        assert cache_env("/data/cache") == {
            OUTPUT_CACHE_ENV: "/data/cache/output-cache"
        }


class TestCacheArgs:
    def test_renders_the_documented_flags(self):
        assert cache_args("/data/cache", "j1") == [
            "--cache",
            "--local-storage-prefix",
            "/data/cache/storage/j1",
        ]

    def test_cache_flag_is_immediately_followed_by_local_storage_prefix(self):
        args = cache_args("/data/cache", "j1")
        assert args[0] == "--cache"
        assert args[1] == "--local-storage-prefix"

    def test_two_job_ids_give_two_prefixes(self):
        args_1 = cache_args("/data/cache", "j1")
        args_2 = cache_args("/data/cache", "j2")
        assert args_1[2] != args_2[2]
