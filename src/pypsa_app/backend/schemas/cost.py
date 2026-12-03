"""The cost block the session view and the run status carry."""

from pydantic import BaseModel


class CostBlock(BaseModel):
    """Spend read from the ledger, in micro-units of the instance currency."""

    amount: int
    currency: str
    # Resources (model or backend names) charged at a zero unit price.
    unpriced: list[str]
