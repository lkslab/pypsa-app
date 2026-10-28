"""The query fields a paradigm-2 plot leaves to the decision model.

A catalogue plot that `decides` a field (the technology costs' `family`) gets
one `choice` question per candidate in the ranker's first request, over the
values its network offers (`catalogue.decision_options`), keyed
`<alias>_<field>`. An input plot that decides one (i16, the technology costs
before any network) is asked over every value
(`catalogue.input_decision_options`): no network narrows them. When the plot
fires, the chosen value is merged into its query; without an answer the
definition's own baseline stands. Seed mode asks nothing: there is no
conversation to choose for.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Final

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.schemas.decision import ChoiceAnswer
from pypsa_app.backend.services.charts.catalogue import (
    decision_options,
    input_decision_options,
)
from pypsa_app.backend.services.charts.inputs.catalogue import input_plot
from pypsa_app.backend.services.charts.ledger import plot_by_slug
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.networks.store import optional_network

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.decision import DecisionAnswer
    from pypsa_app.backend.services.agent.figures.candidates import Candidate

__all__ = [
    "PARAM_KEY",
    "Choices",
    "chosen",
    "param_key",
    "read_choices",
]

logger = logging.getLogger(__name__)

type Choices = dict[str, dict[str, dict[str, str]]]
"""Candidate alias -> decided field -> value -> what the value means."""

PARAM_KEY: Final = re.compile(r"^f\d+_[a-z_]+$")


def param_key(alias: str, name: str) -> str:
    """`f3_family`: the question about candidate `f3`'s field `name`."""
    return f"{alias}_{name}"


def read_choices(project: Project, candidates: Sequence[Candidate]) -> Choices:
    """The decided fields of the candidates whose plot leaves one to the
    decision model, with the values their network offers (every value for
    an input plot); a field the candidate's pin fixes is not asked."""
    out: Choices = {}
    for candidate in candidates:
        pinned = set(candidate.query or ())
        if candidate.family == "inputs":
            inputs = input_plot(candidate.slug)
            if inputs is not None and inputs.decides:
                options = {
                    k: v
                    for k, v in input_decision_options(inputs).items()
                    if k not in pinned
                }
                if options:
                    out[candidate.alias] = options
            continue
        if candidate.family != "results":
            continue
        plot = plot_by_slug(candidate.slug)
        if plot is None or not plot.decides:
            continue
        try:
            record = optional_network(project, candidate.scope_id)
            if record is None:
                continue
            options = decision_options(plot, record_profile(record))
        except DomainError:
            logger.warning(
                "figure ranker: no options for %s", candidate.row_id, exc_info=True
            )
            continue
        options = {k: v for k, v in options.items() if k not in pinned}
        if options:
            out[candidate.alias] = options
    return out


def chosen(
    answers: Mapping[str, DecisionAnswer] | None,
    alias: str,
    choices: Choices,
) -> dict[str, str]:
    """The query fields chosen for candidate `alias`: each answered value
    among its options."""
    picked: dict[str, str] = {}
    for name, options in choices.get(alias, {}).items():
        answer = (answers or {}).get(param_key(alias, name))
        if isinstance(answer, ChoiceAnswer) and answer.choice in options:
            picked[name] = answer.choice
    return picked
