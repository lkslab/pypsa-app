from __future__ import annotations

import logging

from snakedispatch.events import EVENT_NAMES, latest_progress, parse_events


class TestEventNames:
    def test_has_exactly_the_nine_names(self):
        assert EVENT_NAMES == {
            "workflow_started",
            "rulegraph",
            "job_info",
            "job_started",
            "job_finished",
            "job_error",
            "progress",
            "error",
            "benchmark",
        }


class TestParseEvents:
    def test_parses_one_object_per_line(self):
        text = '{"event": "progress", "done": 1, "total": 2}\n{"event": "error"}\n'
        events = parse_events(text)
        assert events == [
            {"event": "progress", "done": 1, "total": 2},
            {"event": "error"},
        ]

    def test_skips_blank_lines(self):
        text = '{"event": "progress", "done": 1, "total": 2}\n\n\n'
        assert parse_events(text) == [{"event": "progress", "done": 1, "total": 2}]

    def test_skips_malformed_line_and_keeps_the_rest(self, caplog):
        text = (
            '{"event": "progress", "done": 1, "total": 2}\n'
            "not json at all\n"
            '{"event": "progress", "done": 2, "total": 2}\n'
        )
        with caplog.at_level(logging.WARNING, logger="snakedispatch.events"):
            events = parse_events(text)
        assert events == [
            {"event": "progress", "done": 1, "total": 2},
            {"event": "progress", "done": 2, "total": 2},
        ]
        assert "line 2" in caplog.text

    def test_never_raises_on_malformed_input(self):
        parse_events("{not json\n{also not json\n")

    def test_skips_valid_json_non_object_lines(self, caplog):
        text = (
            '{"event": "progress", "done": 1, "total": 2}\n'
            "null\n"
            "123\n"
            '["a", "list"]\n'
            '{"event": "progress", "done": 2, "total": 2}\n'
        )
        with caplog.at_level(logging.WARNING, logger="snakedispatch.events"):
            events = parse_events(text)
        assert events == [
            {"event": "progress", "done": 1, "total": 2},
            {"event": "progress", "done": 2, "total": 2},
        ]
        assert "line 2" in caplog.text
        assert "line 3" in caplog.text
        assert "line 4" in caplog.text

    def test_empty_text_returns_empty_list(self):
        assert parse_events("") == []


class TestLatestProgress:
    def test_returns_the_last_progress_pair(self):
        events = [
            {"event": "progress", "done": 1, "total": 5},
            {"event": "job_info", "jobid": 1},
            {"event": "progress", "done": 3, "total": 5},
        ]
        assert latest_progress(events) == (3, 5)

    def test_returns_none_when_no_progress_event(self):
        events = [{"event": "job_info", "jobid": 1}]
        assert latest_progress(events) is None

    def test_returns_none_for_empty_iterable(self):
        assert latest_progress([]) is None
