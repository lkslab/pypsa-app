"""`parse_sacct` on captured `sacct -P` output, and `SlurmSshTransport.usage`."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from runner import control
from runner.models import UsageSample
from runner.transports import slurm_ssh
from runner.transports.sacct import parse_sacct

if TYPE_CHECKING:
    from collections.abc import Callable

    import pytest

    from runner.transports.slurm_ssh import SlurmSshTransport

WORKDIR = "/beegfs/scratch/run-ab12cd34"


def _sample(job_id: str, cpus: int, seconds: int) -> UsageSample:
    return UsageSample(
        job_id=job_id,
        unit="core_second",
        quantity=float(cpus * seconds),
        watermark=float(seconds),
    )


def test_keeps_rows_of_the_workdir_and_drops_the_rest() -> None:
    text = (
        f"101|4|60|{WORKDIR}\n102|8|30|/beegfs/scratch/other-run\n103|2|10|{WORKDIR}\n"
    )

    assert parse_sacct(text, WORKDIR) == [_sample("101", 4, 60), _sample("103", 2, 10)]


def test_skips_malformed_and_blank_lines() -> None:
    text = (
        "\n"
        f"101|4|60|{WORKDIR}\n"
        f"junk|{WORKDIR}\n"
        f"102|x|60|{WORKDIR}\n"
        f"103|4||{WORKDIR}\n"
        f"|4|60|{WORKDIR}\n"
        f"104|4|60|{WORKDIR}|extra\n"
        "   \n"
    )

    assert parse_sacct(text, WORKDIR) == [_sample("101", 4, 60)]


def test_a_running_job_grows_between_calls() -> None:
    early = parse_sacct(f"101|4|60|{WORKDIR}\n", WORKDIR)
    later = parse_sacct(f"101|4|90|{WORKDIR}\n", WORKDIR)

    assert early[0].watermark < later[0].watermark
    assert later == [_sample("101", 4, 90)]


class TestTransportUsage:
    @staticmethod
    async def _mirror(transport: SlurmSshTransport, workdir: Path) -> str:
        """The mirror as Slurm records it, resolved and present as on a real node."""
        mirror = Path(await transport.mirror(str(workdir)))
        mirror.mkdir(parents=True, exist_ok=True)
        marker = Path(
            await transport._remote(
                str(control.control_file(str(workdir), "job", control.RUN_SCRIPT))
            )
        )
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
        return str(mirror.resolve())

    @staticmethod
    def _answer(shim_dir: Path, text: str) -> None:
        (shim_dir / "sacct.txt").write_text(text)

    @staticmethod
    def _calls(shim_dir: Path) -> int:
        log = (shim_dir / "calls.log").read_text().splitlines()
        return sum(1 for line in log if line.startswith("sacct "))

    async def test_asks_sacct_for_the_mirrors_jobs(
        self,
        make_transport: Callable[..., SlurmSshTransport],
        workdir: Path,
        shim_dir: Path,
    ) -> None:
        transport = make_transport()
        mirror = await self._mirror(transport, workdir)
        self._answer(shim_dir, f"101|4|60|{mirror}\n102|4|60|/elsewhere\n")

        samples = await transport.usage("job", str(workdir))

        assert samples == [_sample("101", 4, 60)]
        call = next(
            line
            for line in (shim_dir / "calls.log").read_text().splitlines()
            if line.startswith("sacct ")
        )
        assert "--user=u" in call
        assert "-X -n -P" in call
        assert "-o JobIDRaw,AllocCPUS,ElapsedRaw,WorkDir" in call

    async def test_memo_holds_within_the_interval_and_final_refreshes(
        self,
        make_transport: Callable[..., SlurmSshTransport],
        workdir: Path,
        shim_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        clock = [1000.0]
        monkeypatch.setattr(slurm_ssh.time, "monotonic", lambda: clock[0])
        transport = make_transport()
        mirror = await self._mirror(transport, workdir)
        self._answer(shim_dir, f"101|4|60|{mirror}\n")
        first = await transport.usage("job", str(workdir))
        self._answer(shim_dir, f"101|4|90|{mirror}\n")

        clock[0] += slurm_ssh.SACCT_INTERVAL - 1
        assert await transport.usage("job", str(workdir)) == first
        assert self._calls(shim_dir) == 1

        assert await transport.usage("job", str(workdir), final=True) == [
            _sample("101", 4, 90)
        ]
        assert self._calls(shim_dir) == 2

        clock[0] += slurm_ssh.SACCT_INTERVAL
        await transport.usage("job", str(workdir))
        assert self._calls(shim_dir) == 3

    async def test_a_failed_sacct_answers_nothing(
        self,
        make_transport: Callable[..., SlurmSshTransport],
        workdir: Path,
        shim_dir: Path,
    ) -> None:
        (shim_dir / "sacct.fail").write_text("")
        transport = make_transport()

        assert await transport.usage("job", str(workdir)) == []

    async def test_a_run_without_a_launch_marker_answers_nothing(
        self,
        make_transport: Callable[..., SlurmSshTransport],
        workdir: Path,
        shim_dir: Path,
    ) -> None:
        transport = make_transport()
        mirror = Path(await transport.mirror(str(workdir)))
        mirror.mkdir(parents=True, exist_ok=True)
        self._answer(shim_dir, f"101|4|60|{mirror.resolve()}\n")

        assert await transport.usage("job", str(workdir)) == []
