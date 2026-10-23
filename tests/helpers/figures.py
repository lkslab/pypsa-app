"""Candidates and answers for the figure ranker's tests."""

from __future__ import annotations

from pypsa_app.backend.schemas.decision import ChoiceAnswer, NoulAnswer, ScoreAnswer
from pypsa_app.backend.services.agent.figures.candidates import Candidate
from pypsa_app.backend.services.agent.figures.questions import SCALE

# Three catalogue plots on one network, as `build_candidates` would alias them.
SANKEY = Candidate(
    row_id="runs/a/elec.nc#02-annual-energy-flows",
    slug="02-annual-energy-flows",
    name="Annual energy flows",
    network_path="runs/a/elec.nc",
    network_name="elec 2030",
    role="How much energy each carrier supplies over the year and where it ends up.",
    fingerprint="fp-sankey",
    alias="f1",
    prior=0.60,
    novelty=1.0,
    stage_fit=1.0,
    inputs_open=0.0,
    cached=True,
)
TREEMAP = Candidate(
    row_id="runs/a/elec.nc#06-cost-treemap",
    slug="06-cost-treemap",
    name="System cost treemap",
    network_path="runs/a/elec.nc",
    network_name="elec 2030",
    role="Where the system cost goes, by sector and technology.",
    fingerprint="fp-treemap",
    alias="f2",
    prior=0.60,
    novelty=1.0,
    stage_fit=1.0,
    inputs_open=0.0,
    cached=False,
)
DURATION = Candidate(
    row_id="runs/a/elec.nc#09-price-duration-curve",
    slug="09-price-duration-curve",
    name="Electricity price duration curve",
    network_path="runs/a/elec.nc",
    network_name="elec 2030",
    role="How often electricity is cheap, expensive or at zero price over the year.",
    fingerprint="fp-duration",
    alias="f3",
    prior=0.45,
    novelty=0.5,
    stage_fit=1.0,
    inputs_open=0.5,
    cached=False,
)
THREE = (SANKEY, TREEMAP, DURATION)


def level(name: str) -> str:
    """The scale entry whose name this is."""
    return next(entry for entry in SCALE if entry.startswith(f"{name}:"))


def score_answer(probabilities: dict[str, float]) -> ScoreAnswer:
    """A score answer over level names, its position the most probable."""
    probs = {level(name): p for name, p in probabilities.items()}
    position = max(probs, key=lambda k: probs[k])
    return ScoreAnswer(type="score", position=position, probabilities=probs)


def one_hot(name: str) -> ScoreAnswer:
    return score_answer({name: 1.0})


def pick_answer(probabilities: dict[str, float]) -> ChoiceAnswer:
    choice = max(probabilities, key=lambda k: probabilities[k])
    return ChoiceAnswer(type="choice", choice=choice, probabilities=probabilities)


def act_answer(act: str) -> ChoiceAnswer:
    return ChoiceAnswer(type="choice", choice=act, probabilities={act: 1.0})


def noul(p_yes: float) -> NoulAnswer:
    return NoulAnswer(type="noul", p_yes=p_yes)
