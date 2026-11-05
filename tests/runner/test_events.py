from __future__ import annotations

import dataclasses
import json
import logging
import typing

import pytest

from runner.events import (
    Benchmark,
    Error,
    JobError,
    JobFinished,
    JobInfo,
    JobStarted,
    Progress,
    Rulegraph,
    RunEvent,
    Sacct,
    Section,
    WorkflowStarted,
    parse_events,
    serialize,
)
from runner.plugin.snakemake_logger_plugin_pypsa_app import EVENT_NAMES
from runner.plugin.snakemake_logger_plugin_pypsa_app.events import EVENT_TYPES
from tests.support.events import (
    TS,
    benchmark,
    error,
    job_finished,
    job_info,
    job_started,
    jsonl,
    progress,
)

JOB_ERROR = JobError(
    ts=TS,
    jobid=3,
    message="Error in rule solve:",
    exception="ValueError: bad",
    traceback="Traceback ...",
    log=["logs/solve.log"],
    external_jobid="5346061_3",
    sections=[Section(kind="rule-log", path="logs/solve.log", size=4, tail="tail")],
    sacct=Sacct(state="FAILED", exit_code="1:0", reason=None),
)

EVENTS = [
    WorkflowStarted(ts=TS, schema_version=1),
    Rulegraph(ts=TS, rulegraph={"nodes": [], "links": []}),
    job_info(1, wildcards={"s": "A"}, log=["a.log"], reason="Missing output"),
    job_started(1, 2),
    job_finished(1, cache="hit"),
    JOB_ERROR,
    progress(1, 2),
    error("boom", exception="ValueError: bad"),
    benchmark(1, s=1.5, io_out=2.0),
]


def _valid(**overrides: object) -> str:
    return json.dumps({**dataclasses.asdict(progress(1, 2)), **overrides}, default=str)


class TestParseEvents:
    def test_valid_lines_parse_to_equal_dataclasses(self):
        assert parse_events(jsonl(*EVENTS)) == EVENTS

    def test_run_event_lists_the_plugin_event_types(self):
        assert typing.get_args(RunEvent) == EVENT_TYPES

    def test_event_names_match_the_run_event_discriminators(self):
        discriminators = {
            typing.get_args(typing.get_type_hints(model)["event"])[0]
            for model in typing.get_args(RunEvent)
        }
        assert discriminators == EVENT_NAMES

    def test_every_kind_is_covered(self):
        assert {type(event) for event in EVENTS} == {
            WorkflowStarted,
            Rulegraph,
            JobInfo,
            JobStarted,
            JobFinished,
            JobError,
            Progress,
            Error,
            Benchmark,
        }

    def test_skips_blank_lines(self):
        assert parse_events(f"\n{serialize(progress(1, 2))}\n\n\n") == [progress(1, 2)]

    @pytest.mark.parametrize(
        "line",
        [
            pytest.param(_valid(event="nope"), id="unknown-kind"),
            pytest.param(_valid(extra=1), id="unknown-key"),
            pytest.param(
                serialize(JOB_ERROR).replace('"size": 4', '"size": 4, "extra": 1'),
                id="unknown-section-key",
            ),
            pytest.param(_valid(ts="2025-01-01T10:00:00"), id="naive-ts"),
            pytest.param(
                serialize(JOB_ERROR).replace("5346061_3", "1" * 70),
                id="long-external-jobid",
            ),
            pytest.param("[1, 2]", id="non-object"),
            pytest.param("null", id="null"),
            pytest.param("not json at all", id="non-json"),
        ],
    )
    def test_invalid_line_warns_with_its_number_and_is_skipped(self, caplog, line):
        text = f"{serialize(progress(1, 2))}\n{line}\n{serialize(progress(2, 2))}\n"
        with caplog.at_level(logging.WARNING, logger="runner.events"):
            events = parse_events(text)
        assert events == [progress(1, 2), progress(2, 2)]
        assert "Skipping invalid event on line 2" in caplog.text

    def test_never_raises_on_malformed_input(self):
        assert parse_events("{not json\n{also not json\n") == []

    def test_empty_text_returns_empty_list(self):
        assert parse_events("") == []
