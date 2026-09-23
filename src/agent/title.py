"""One-shot session title generator. User text plus assistant text in,
a short title out, no tools and no conversation state carried across calls.
"""

from pydantic import BaseModel
from pydantic_ai import Agent

from agent import interview
from agent.llm import build_model
from agent.schemas import ModelConfig

# Chars kept from each message before it reaches the model, a hard ceiling
# so a long first exchange never blows the title prompt's budget.
TITLE_INPUT_BUDGET = 2000

_TRAILING_PUNCTUATION = ".!?…:"
_QUOTE_CHARS = "\"'\u2018\u2019\u201c\u201d`"


class TitleRequest(BaseModel):
    model: ModelConfig
    user_text: str
    assistant_text: str


class TitleResponse(BaseModel):
    title: str


title_agent: Agent[None, str] = Agent(instructions=interview.TITLE)


def clean_title(raw: str) -> str:
    """Collapse whitespace, keep the first line, and strip surrounding
    quotes/backticks plus trailing sentence punctuation."""
    collapsed = " ".join(raw.split("\n", maxsplit=1)[0].split())
    stripped = collapsed.strip(_QUOTE_CHARS)
    return stripped.rstrip(_TRAILING_PUNCTUATION)


async def generate_title(request: TitleRequest) -> str:
    model = build_model(request.model)
    user_text = request.user_text[:TITLE_INPUT_BUDGET]
    assistant_text = request.assistant_text[:TITLE_INPUT_BUDGET]
    prompt = f"User: {user_text}\n\nAssistant: {assistant_text}"
    result = await title_agent.run(prompt, model=model)
    return clean_title(result.output)
