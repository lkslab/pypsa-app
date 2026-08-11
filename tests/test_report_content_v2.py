"""The v1 to v2 upcast: widths become fractions, hero kpis become a section."""

import pytest
from pydantic import ValidationError

from pypsa_app.backend.schemas.report import ReportContent


def _chart(width: str | float = "half") -> dict:
    return {
        "type": "chart",
        "id": "b1",
        "statistic": "capex",
        "viz": "bar",
        "width": width,
    }


def _kpi(**extra) -> dict:
    return {
        "type": "kpi",
        "id": "k1",
        "title": "Cost",
        "statistic": "system_cost",
        **extra,
    }


def test_v1_widths_become_fractions() -> None:
    content = ReportContent.model_validate(
        {
            "version": 1,
            "kpis": [],
            "sections": [
                {"id": "s1", "title": "A", "blocks": [_chart("half"), _chart("full")]}
            ],
        }
    )
    assert content.version == 2
    assert [b.width for b in content.sections[0].blocks] == [0.5, 1.0]


def test_v1_hero_kpis_fold_into_a_leading_headlines_section() -> None:
    content = ReportContent.model_validate(
        {
            "version": 1,
            "kpis": [_kpi(), _kpi() | {"id": "k2"}],
            "sections": [{"id": "s1", "title": "A", "blocks": []}],
        }
    )
    first = content.sections[0]
    assert first.title == "Headlines"
    assert [b.id for b in first.blocks] == ["k1", "k2"]
    assert all(b.width == 0.33 for b in first.blocks)
    assert content.sections[1].id == "s1"


def test_v1_kpi_inside_a_section_gets_full_width() -> None:
    content = ReportContent.model_validate(
        {
            "version": 1,
            "kpis": [],
            "sections": [{"id": "s1", "title": "A", "blocks": [_kpi()]}],
        }
    )
    assert content.sections[0].blocks[0].width == 1.0


def test_v1_text_widths_upcast_too() -> None:
    content = ReportContent.model_validate(
        {
            "version": 1,
            "kpis": [],
            "sections": [
                {
                    "id": "s1",
                    "title": "A",
                    "blocks": [
                        {"type": "text", "id": "t1", "text": "x", "width": "half"}
                    ],
                }
            ],
        }
    )
    assert content.sections[0].blocks[0].width == 0.5


def test_v2_passes_through_untouched() -> None:
    v2 = {
        "version": 2,
        "sections": [{"id": "s1", "title": "A", "blocks": [_chart(0.25)]}],
    }
    content = ReportContent.model_validate(v2)
    assert content.sections[0].blocks[0].width == 0.25


def test_blob_without_version_reads_as_v1() -> None:
    content = ReportContent.model_validate(
        {
            "kpis": [],
            "sections": [{"id": "s1", "title": "A", "blocks": [_chart("full")]}],
        }
    )
    assert content.version == 2
    assert content.sections[0].blocks[0].width == 1.0


@pytest.mark.parametrize("bad", [0, 0.0, 1.5, -0.5])
def test_widths_outside_the_unit_interval_are_rejected(bad: float) -> None:
    with pytest.raises(ValidationError):
        ReportContent.model_validate(
            {
                "version": 2,
                "sections": [{"id": "s", "title": "A", "blocks": [_chart(bad)]}],
            }
        )


@pytest.mark.parametrize(
    "blob",
    [
        {
            "version": 1,
            "sections": [{"id": "s", "title": "A", "blocks": [_chart([])]}],
        },
        {"version": 1, "sections": 5},
        {"version": 1, "sections": None},
        {"version": 1, "kpis": 5, "sections": []},
        {"version": 1, "sections": [{"id": "s", "title": "A", "blocks": 5}]},
    ],
)
def test_a_malformed_v1_blob_is_a_validation_error_not_a_crash(blob: dict) -> None:
    with pytest.raises(ValidationError):
        ReportContent.model_validate(blob)
