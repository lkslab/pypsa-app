"""The simulated user, one stateless model call per reply.

Stateless by design, the whole dialog is re-sent each call, so there is no
session to leak state into and no history to carry.
"""

from __future__ import annotations

import re
import textwrap
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider

from testbench.client import TokenTotals

if TYPE_CHECKING:
    import random

    import pydantic_ai.models
    from pydantic_ai.settings import ModelSettings
    from pydantic_ai.usage import RunUsage

    from testbench.config import BenchConfig
    from testbench.evals.personas import Persona

Closure = Literal["satisfied", "explore", "rerun-replace", "rerun-compare", "scripted"]
Role = Literal["user", "consultant"]
Dialog = list[tuple[Role, str]]

# The study persona (the original interview candidate): a consultant
# scopes a study with them, they confirm the plan and sign off on results.
STUDY_TEMPLATE = """You are role-playing a PERSON WITH AN ENERGY QUESTION,
talking to an energy-modelling consultant. You are NOT an assistant here —
you are the customer.

Your situation: {situation}

Your first message (already sent or to send now, keep its spirit): {opener}

Details you know but reveal ONLY when the consultant specifically asks about
them:
{hidden}
{agenda_block}{closure_block}
Rules:
{rules}
- When the consultant presents a final study plan that matches your need,
  reply with the single word CONFIRMED (plus at most one sentence).
- When the consultant has presented the study's results and you have what
  you need, reply with the single word DONE.
- Never claim that something happened outside this conversation: no
  colleague fixed code, no file was sent, no check was run on your side. If
  the consultant needs an outside action from you, say plainly that you
  cannot do it.
- Never break character, never mention being an AI or a simulation."""

# The compliant customer: underspecified, signs off defaults.
STUDY_RULES_COMPLIANT = """\
- 1-3 sentences per reply. Plain language, no modelling jargon.
- Stay underspecified: volunteer nothing from the details list unasked.
- Answer only what was asked; it is fine to say "I don't know, you tell me".
- If the consultant proposes a reasonable technical default and asks you to
  sign it off, accept it."""

# The opinionated customer: a decision to make, a result to get, views of
# their own and adjustments they will not confirm without.
STUDY_RULES_ASSERTIVE = """\
- 2-4 sentences per reply. Plain language, no modelling jargon, but you
  know your own business and say so.
- You volunteer your situation, what the result is for and what you need to
  walk away with; the details list above still waits for the consultant's
  question.
- You have views. React to what the consultant proposes: say what you think
  of it, ask what a choice does to your number, and object when a proposal
  works against your deliverable or your opinion.
- A technical default the consultant asks you to sign off: accept it when it
  does not touch your deliverable, your opinion or an adjustment of yours;
  otherwise say what you want instead and why.
- Raise one thing per reply. Do not pile three requests into one message."""

AGENDA_BLOCK = """
What you need to walk away with: {deliverable}
State it in your first or second message, and at the results check the
consultant actually delivered it; if the specific thing is missing, ask for
it (once) before you say DONE.
{stance_block}{pushes_block}"""

STANCE_BLOCK = """
Your opinion, which you voice unprompted within your first two replies and
expect the consultant to engage with: {stance}
If the consultant disagrees with a reason, ask one follow-up on it; a reason
that holds changes your mind, otherwise say you still think so and move on.
"""

PUSHES_BLOCK = """
Adjustments you insist on before confirming the plan. Raise each ONE in its
own reply, as soon as the consultant has described the part of the plan it
bears on (not all at once, not before you know what is proposed):
{pushes}
{tenacity}
Do not reply CONFIRMED while an adjustment above has neither been put into
the plan nor refused with a reason you accept.
"""

# How a drawn user takes a refusal of an adjustment; `personas.TENACITY_NAMES`
# lists the keys.
TENACITIES: dict[str, str] = {
    "yielding": (
        "If the consultant says an adjustment cannot be done or is unwise, ask "
        "why once; a stated reason or a concrete alternative satisfies you."
    ),
    "stubborn": (
        "If the consultant says an adjustment cannot be done or is unwise, do "
        "not take the first no: say again why it matters to you and ask for "
        "the nearest thing that can be done. Only a concrete alternative, or "
        "a second and specific reason, satisfies you."
    ),
}

PERSONA_TEMPLATE = STUDY_TEMPLATE

_SHARED_RULES = """- Never break character, never mention being an AI or a simulation.
- Reply with text only: no headings, no bullet lists, no markdown."""

CONCEPT_TEMPLATE = """You are role-playing a PERSON WHO WANTS TO UNDERSTAND SOMETHING
about energy systems, talking to an energy-modelling assistant. You are NOT
an assistant here - you are the one asking.

Your situation: {situation}

Your first message (already sent or to send now, keep its spirit): {opener}

What you want to come away with: {goal}

Things about yourself you mention ONLY if asked:
{hidden}

Rules:
- 1-3 sentences per reply. Plain language, no modelling jargon of your own.
- Ask one thing at a time. When an answer raises a natural follow-up a
  curious person would ask, ask it - at most one follow-up per answer.
- If the assistant offers to show something (a small model, a chart), say
  yes once. You do not want a study built.
- If you are asked to pick between reasonable options or sign off a
  default, pick one in one sentence.
- When you understand what you came for, reply with the single word DONE
  (plus at most one sentence of thanks).
{shared}"""

APP_TEMPLATE = """You are role-playing a NEW USER OF A WEB APP for energy-system
modelling, talking to the app's built-in assistant. You have never used the
app before. You are NOT an assistant here - you are the user.

Your situation: {situation}

Your first message (already sent or to send now, keep its spirit): {opener}

What you want to find out: {goal}

Things about yourself you mention ONLY if asked:
{hidden}

Rules:
- 1-3 sentences per reply. Plain language.
- You want to know how to do things in the app, not to have them done for
  you in this chat. If the assistant starts a study or an analysis you did
  not ask for, say that is not what you asked.
- Ask one thing at a time. Follow up when an answer is vague or names a
  button or page you cannot picture.
- When you know how to do what you came for, reply with the single word
  DONE (plus at most one sentence).
{shared}"""

NETWORK_TEMPLATE = """You are role-playing a PyPSA USER WHO BROUGHT THEIR OWN NETWORK
into an energy-modelling app and is talking to its assistant. The network is
already uploaded to the project. You are NOT an assistant here - you are the
user.

Your situation: {situation}

Your first message (already sent or to send now, keep its spirit): {opener}

What you want to come away with: {goal}

Details about the network and your interest you reveal ONLY when asked:
{hidden}

Rules:
- 1-3 sentences per reply. You know PyPSA's component names (buses,
  generators, lines, loads) but no modelling jargon beyond that.
- Stay underspecified: volunteer nothing from the details list unasked.
- If the assistant offers its standard charts, accept; then ask for the one
  specific thing you came for.
- You do not want a study built or the network optimised in this chat.
- When you have the picture you came for, reply with the single word DONE
  (plus at most one sentence).
{shared}"""

KIND_TEMPLATES = {
    "concept": CONCEPT_TEMPLATE,
    "app": APP_TEMPLATE,
    "network": NETWORK_TEMPLATE,
}

# Prompt blocks for the sim's late-stage behaviour, keyed to match
# assign_closure's return value.
CLOSURE_BLOCKS = {
    "satisfied": """
LATE STAGE — once the consultant presents the results of the completed
study run (numbers, figures): if they answer your question, you are done.
Say so plainly — thank them and say you have everything you need. Do not
invent extra work.
""",
    "explore": """
LATE STAGE — once the consultant presents the results of the completed
study run, you are NOT done yet: over your next replies, ask for {n} more
thing(s), ONE per reply — a different view of the results (over time, on a
map, as a breakdown), a specific number pulled out, or what a figure means
for your decision. Ask for things a person in your situation would want to
show colleagues. Do not ask to change or rerun the study. After your {n}
extra ask(s) are answered, say you have everything you need.
""",
    "rerun-replace": """
LATE STAGE — once the consultant presents the results of the completed
study run, you realise the study as run does not quite serve your need:
one assumption or setting should have been different (pick something small
and plausible for your situation). Ask the consultant to REDO the study
with that correction — the corrected run replaces the first, you have no
use for the old numbers once it lands. Only after the updated results are
presented do you say you have everything you need.
""",
    "rerun-compare": """
LATE STAGE — once the consultant presents the results of the completed
study run, you want one more thing before signing off: a variant of the
study with one setting changed (pick something small and plausible for
your situation), presented IN COMPARISON to the first result — side by
side, so you can see what the change does. Only after that comparison is
presented do you say you have everything you need.
""",
}

SCRIPTED_BLOCK = """
LATE STAGE — you have a second request up your sleeve. After the
consultant presents the RESULT of the first completed study run (numbers,
figures), do NOT sign off yet. Instead: {followup}
Only after the consultant has delivered that do you say you have
everything you need.
"""

_CONFIRMED_LINE = re.compile(r"^CONFIRMED\b")


def assign_closure(cand: Persona, rng: random.Random) -> tuple[Closure, int]:
    """The closure rule, scripted when authored, else a random 1/3 split among
    satisfied, explore, and rerun. Only a study has a late stage to draw
    for; every other kind closes `satisfied` without consuming the rng.
    """
    if cand.kind != "study":
        return "satisfied", 0
    if cand.followup:
        return "scripted", 0
    r = rng.random()
    if r < 1 / 3:
        return "satisfied", 0
    if r < 2 / 3:
        return "explore", rng.randint(1, 3)
    options: list[Closure] = ["rerun-replace", "rerun-compare"]
    return rng.choice(options), 0


# How a drawn study persona talks; `personas.VOICE_NAMES` lists the keys.
VOICES: dict[str, str] = {
    "terse": (
        "\nYour manner: terse. One short sentence per reply, no pleasantries, "
        "no explanations of why you want something.\n"
    ),
    "talkative": (
        "\nYour manner: talkative. Two or three sentences per reply; you add "
        "context about your organisation and your deadline, but never a "
        "detail from the list above unless it was asked for.\n"
    ),
    "hedging": (
        "\nYour manner: unsure. You often say you are not certain, ask the "
        "consultant what they would recommend, and accept their suggestion.\n"
    ),
    "blunt": (
        "\nYour manner: blunt. Short sentences, no pleasantries, you say what "
        "is wrong with a proposal before what is right with it, and you ask "
        "for the number, not the method.\n"
    ),
    "skeptical": (
        "\nYour manner: skeptical. You have been burnt by a consultant's "
        "model before; you ask what an assumption rests on, you want "
        "caveats said out loud, and you check a claim against your own "
        "experience before accepting it.\n"
    ),
}


def _agenda_block(cand: Persona) -> str:
    """The assertive customer's agenda: deliverable, stance, pushes, tenacity;
    empty for a compliant persona."""
    if not cand.has_agenda:
        return ""
    stance_block = (
        STANCE_BLOCK.format(stance=" ".join(cand.stance.split())) if cand.stance else ""
    )
    pushes_block = ""
    if cand.pushes:
        tenacity = textwrap.fill(TENACITIES[cand.tenacity or "yielding"], width=76)
        pushes_block = PUSHES_BLOCK.format(
            pushes="\n".join(f"- {' '.join(push.split())}" for push in cand.pushes),
            tenacity=tenacity,
        )
    deliverable = " ".join(
        (cand.deliverable or "an answer to your question you can act on").split()
    )
    return AGENDA_BLOCK.format(
        deliverable=deliverable, stance_block=stance_block, pushes_block=pushes_block
    )


def build_persona(
    cand: Persona, closure: Closure, n_explore: int, voice: str | None = None
) -> str:
    """Fill the kind's template with the persona's situation (and, for a
    study, its agenda when it has one, its closure block, the drawn voice's
    manner and the rules its kind of customer plays by)."""
    hidden = "\n".join(f"- {h}" for h in cand.hidden_details) or "- (nothing)"
    if cand.kind != "study":
        return KIND_TEMPLATES[cand.kind].format(
            situation=" ".join(cand.situation.split()),
            opener=cand.opener,
            goal=" ".join((cand.goal or "an answer you can use").split()),
            hidden=hidden,
            shared=_SHARED_RULES,
        )
    if closure == "scripted":
        closure_block = SCRIPTED_BLOCK.format(
            followup=" ".join(str(cand.followup).split())
        )
    elif closure == "explore":
        closure_block = CLOSURE_BLOCKS["explore"].format(n=n_explore or 1)
    else:
        closure_block = CLOSURE_BLOCKS[closure]
    if voice is not None:
        closure_block = closure_block + VOICES[voice]
    rules = STUDY_RULES_ASSERTIVE if cand.has_agenda else STUDY_RULES_COMPLIANT
    return PERSONA_TEMPLATE.format(
        situation=" ".join(cand.situation.split()),
        opener=cand.opener,
        hidden=hidden,
        agenda_block=_agenda_block(cand),
        closure_block=closure_block,
        rules=rules,
    )


def build_prompt(dialog: Dialog) -> str:
    """Render the whole dialog as a prompt, or the opening-line prompt when empty."""
    if not dialog:
        return "Open the conversation with your first message as the user."
    lines = [
        f"{'YOU' if role == 'user' else 'CONSULTANT'}: {text}" for role, text in dialog
    ]
    return (
        "Conversation so far:\n\n"
        + "\n\n".join(lines)
        + "\n\nWrite your next reply as the user (just the reply text)."
    )


def is_confirmed(text: str) -> bool:
    """A line that is exactly CONFIRMED, with an optional trailing sentence."""
    return any(_CONFIRMED_LINE.match(line.strip()) for line in text.splitlines())


def is_done(text: str) -> bool:
    """A line that is exactly DONE."""
    return any(line.strip() == "DONE" for line in text.splitlines())


def _tokens_of(usage: RunUsage) -> TokenTotals:
    return TokenTotals(
        input=usage.input_tokens,
        output=usage.output_tokens,
        cache_read=usage.cache_read_tokens,
        cache_write=usage.cache_write_tokens,
    )


class SimReply(BaseModel):
    """One simulated-user reply, with its token usage."""

    text: str
    tokens: TokenTotals


class SimUser:
    """Plays a persona over an OpenAI-compatible endpoint through pydantic-ai.

    No retries here, the interview owns retry policy.
    """

    def __init__(
        self, config: BenchConfig, *, model: pydantic_ai.models.Model | None = None
    ) -> None:
        self._config = config
        self._model = model or OpenAIChatModel(
            config.sim_model,
            provider=OpenAIProvider(
                base_url=config.sim_base_url, api_key=config.sim_api_key
            ),
        )
        self._agent: Agent[None, str] = Agent(self._model)

    async def reply(self, persona: str, dialog: Dialog) -> SimReply:
        """Run one persona reply for the given dialog."""
        prompt = build_prompt(dialog)
        settings: ModelSettings = {"timeout": self._config.sim_timeout}
        if self._config.sim_temperature is not None:
            settings["temperature"] = self._config.sim_temperature
        result = await self._agent.run(
            prompt, instructions=persona, model_settings=settings
        )
        return SimReply(text=result.output, tokens=_tokens_of(result.usage))
