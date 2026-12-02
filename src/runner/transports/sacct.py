"""Parse `sacct -P` output into the run's cumulative `UsageSample`s."""

from __future__ import annotations

from runner.models import UsageSample

# The `-o` list `parse_sacct` reads, in order.
SACCT_FIELDS = "JobIDRaw,AllocCPUS,ElapsedRaw,WorkDir"


def parse_sacct(text: str, workdir: str) -> list[UsageSample]:
    """One sample per allocation whose WorkDir is `workdir`, malformed rows skipped.

    `workdir` is the resolved path Slurm records.
    """
    samples: list[UsageSample] = []
    for line in text.splitlines():
        fields = line.strip().split("|")
        if len(fields) != len(SACCT_FIELDS.split(",")) or fields[3] != workdir:
            continue
        job_id, cpus, elapsed, _ = fields
        try:
            cpu_count, seconds = int(cpus), int(elapsed)
        except ValueError:
            continue
        if not job_id or cpu_count < 0 or seconds < 0:
            continue
        samples.append(
            UsageSample(
                job_id=job_id,
                unit="core_second",
                quantity=float(cpu_count * seconds),
                watermark=float(seconds),
            )
        )
    return samples
