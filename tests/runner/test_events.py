from __future__ import annotations

import logging

from runner.events import parse_events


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
        with caplog.at_level(logging.WARNING, logger="runner.events"):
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
        with caplog.at_level(logging.WARNING, logger="runner.events"):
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
