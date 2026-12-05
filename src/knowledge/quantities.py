"""Quantities: the model-free vocabulary of what an answer needs, and per model the
recipe that reads each one from its solved files.

    general/quantities.yaml      QuantityFile: id, title, unit, columns, definition
    models/<id>/quantities.yaml  RecipeFile: the `driver` program and one recipe per
                                 quantity id (how, code, caveats)

A quantity table has the columns `run, weather_year, horizon` (`PREFIX`) and then the
quantity's own `columns`, the last of which is `value`. A recipe's code defines one
function named after its id with `-` as `_`, `(ds, args) -> list[dict]`, over a solved
file opened with xarray. `extraction_script` joins the driver and the named recipes
into the program a project runs as `analysis/extract_quantities.py`.
"""

from typing import Self

from pydantic import Field, model_validator

from knowledge.cards import _Card

PREFIX = ("run", "weather_year", "horizon")
_VALUE = "value"


class Quantity(_Card):
    """One quantity an answer can need, and the columns of its table."""

    id: str = Field(pattern=r"^[a-z][a-z0-9-]*$")
    title: str
    unit: str
    columns: list[str] = Field(min_length=1)
    definition: str = ""

    @model_validator(mode="after")
    def _ends_in_value(self) -> Self:
        if self.columns[-1] != _VALUE:
            msg = f"a quantity's last column is '{_VALUE}'"
            raise ValueError(msg)
        clash = set(self.columns) & set(PREFIX)
        if clash or len(set(self.columns)) != len(self.columns):
            msg = f"columns repeat or reuse {', '.join(PREFIX)}"
            raise ValueError(msg)
        return self

    @property
    def function(self) -> str:
        """The name of the recipe function that yields it."""
        return self.id.replace("-", "_")


class QuantityFile(_Card):
    """The general vocabulary, `general/quantities.yaml`."""

    quantities: list[Quantity]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [q.id for q in self.quantities]
        if len(set(ids)) != len(ids):
            msg = "quantity ids repeat"
            raise ValueError(msg)
        return self


class Recipe(_Card):
    """How one model's solved files yield a quantity."""

    id: str
    how: str
    code: str = ""
    caveats: list[str] = Field(default_factory=list)
    requires: list[str] = Field(default_factory=list)


class RecipeFile(_Card):
    """A model's recipes, `models/<id>/quantities.yaml`."""

    driver: str
    recipes: list[Recipe]

    @model_validator(mode="after")
    def _unique(self) -> Self:
        ids = [r.id for r in self.recipes]
        if len(set(ids)) != len(ids):
            msg = "recipe ids repeat"
            raise ValueError(msg)
        return self


def extraction_script(
    driver: str, recipes: list[Recipe], quantities: list[Quantity]
) -> str:
    """The driver with each quantity's table columns and the recipes' code.

    `recipes` and `quantities` pair up by id; a recipe's `requires` must be in
    `recipes` too.
    """
    named = {r.id for r in recipes}
    missing = sorted({need for r in recipes for need in r.requires} - named)
    if missing:
        msg = f"the recipes need {', '.join(missing)} as well"
        raise ValueError(msg)
    columns = {q.id: q.columns for q in quantities if q.id in named}
    lines = [f"    {q!r}: {cols!r}," for q, cols in columns.items()]
    parts = [
        driver.rstrip(),
        "COLUMNS = {\n" + "\n".join(lines) + "\n}",
        *(r.code.rstrip() for r in recipes),
        'if __name__ == "__main__":\n    raise SystemExit(main())',
    ]
    return "\n\n\n".join(parts) + "\n"
