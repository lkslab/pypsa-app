"""Tests for the capability sheet over FakeApp."""

from __future__ import annotations

from uuid import uuid4

from testbench.client import AppClient
from testbench.config import BenchConfig
from testbench.evals.capability import build_capability_sheet, packaged_facts
from tests.fake_app import FakeApp


async def test_the_sheet_is_the_facts_then_the_live_topic_tiles() -> None:
    fake = FakeApp()
    fake.topics = [
        {"id": "dispatch", "title": "Dispatch", "question": "Why is gas the price?"},
        {"id": "invest", "title": "Investment", "question": "What to build?"},
    ]
    config = BenchConfig(app_url="http://test")
    async with AppClient(config, transport=fake.transport) as client:
        sheet = await build_capability_sheet(client, uuid4())

    assert sheet.startswith(packaged_facts().strip())
    assert "## Topic tiles" in sheet
    assert "- `dispatch`: Dispatch — “Why is gas the price?”" in sheet
    assert "- `invest`: Investment — “What to build?”" in sheet
    assert "tools" not in sheet.split("## Topic tiles")[1].lower()
    assert "## Assistant tools" not in sheet
    assert "## Nested agents" not in sheet


async def test_a_project_without_topics_gets_the_facts_alone() -> None:
    fake = FakeApp()
    config = BenchConfig(app_url="http://test")
    async with AppClient(config, transport=fake.transport) as client:
        sheet = await build_capability_sheet(client, uuid4())

    assert sheet == packaged_facts().strip() + "\n"
