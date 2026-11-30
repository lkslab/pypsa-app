"""The diagnostic answer judge: does the answer state the gold facts?"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from testbench.evals.retrieval.score import AnswerVerdict

if TYPE_CHECKING:
    import pydantic_ai.models

    from testbench.config import BenchConfig
    from testbench.evals.retrieval.gold import GoldCase, GoldFact

ANSWER_INSTRUCTIONS = """You grade an energy-modelling assistant's answer against
gold facts. Compare the answer with each numbered fact claim and with the required
units.

- pass: the answer states every fact and contradicts none.
- fail: a fact is missing or contradicted.
- unknown: only when the answer leaves you unable to tell.

Give a one-line `reason`."""


class AnswerDraft(BaseModel):
    verdict: Literal["pass", "fail", "unknown"]
    reason: str


def _where(fact: GoldFact) -> str:
    return " ".join(p for p in (fact.card, fact.section or fact.key) if p)


def build_answer_prompt(case: GoldCase, answer: str) -> str:
    facts = "\n".join(
        f"{i}. [{_where(f)}] {f.claim}" for i, f in enumerate(case.facts, 1)
    )
    units = ", ".join(case.units) or "(none)"
    return "\n\n".join(
        [
            f"# Question\n{case.question}",
            f"# Facts\n{facts or '(none)'}",
            f"# Units\n{units}",
            f"# Answer\n{answer}",
        ]
    )


class AnswerJudge:
    """Judges one retrieval answer, through pydantic-ai."""

    def __init__(
        self, config: BenchConfig, *, model: pydantic_ai.models.Model | None = None
    ) -> None:
        self._config = config
        self.model_name = config.judge_model or config.sim_model
        self._model = model or OpenAIChatModel(
            self.model_name,
            provider=OpenAIProvider(
                base_url=config.sim_base_url, api_key=config.sim_api_key
            ),
        )
        self._agent: Agent[None, AnswerDraft] = Agent(
            self._model, output_type=AnswerDraft, instructions=ANSWER_INSTRUCTIONS
        )

    async def judge(self, case: GoldCase, answer: str) -> AnswerVerdict:
        try:
            result = await self._agent.run(
                build_answer_prompt(case, answer),
                model_settings={
                    "timeout": self._config.sim_timeout,
                    "temperature": 0.0,
                },
            )
        except Exception as exc:  # noqa: BLE001 - any model failure leaves the verdict unknown
            return AnswerVerdict(
                verdict="unknown",
                reason=f"the judge failed: {exc!r}",
                judge_model=self.model_name,
            )
        return AnswerVerdict(**result.output.model_dump(), judge_model=self.model_name)
