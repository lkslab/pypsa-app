"""The recipe registry: lookup, listing and the one validated render entry point."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ValidationError

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.charts.recipes import (
    attribute,
    capacity_map,
    conversion_graph,
    cost_treemap,
    sankey,
    statistics,
    views,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError, ChartSpec

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.services.charts.recipe import Recipe

# The registry order. Each recipe task appends its module's recipe instances
# (e.g. views.DURATION_CURVE, views.HEATMAP) here, in the order duration_curve,
# heatmap, attribute, sankey, cost_treemap, capacity_map, conversion_graph.
_BUILTIN: tuple[Recipe, ...] = (
    statistics.RECIPE,
    views.DURATION_CURVE,
    views.HEATMAP,
    attribute.RECIPE,
    sankey.RECIPE,
    cost_treemap.RECIPE,
    capacity_map.RECIPE,
    conversion_graph.RECIPE,
)

RECIPES: dict[str, Recipe] = {recipe.name: recipe for recipe in _BUILTIN}


class UnknownRecipeError(DomainError):
    """The named recipe is not registered."""

    status_code = 422

    def __init__(self, name: str) -> None:
        super().__init__(
            f"unknown recipe {name!r}, known recipes: {', '.join(RECIPES)}"
        )


class RecipeInfo(BaseModel):
    """A recipe as the listing endpoint and the model's tool describe it."""

    name: str
    description: str
    max_networks: int
    params_schema: dict[str, Any]


def get_recipe(name: str) -> Recipe:
    """The recipe registered as `name`."""
    try:
        return RECIPES[name]
    except KeyError:
        raise UnknownRecipeError(name) from None


def recipe_infos() -> list[RecipeInfo]:
    """Every recipe, in registry order."""
    return [
        RecipeInfo(
            name=recipe.name,
            description=recipe.description,
            max_networks=recipe.max_networks,
            params_schema=recipe.params_model.model_json_schema(),
        )
        for recipe in RECIPES.values()
    ]


def render_recipe(
    recipe: str,
    params: dict[str, Any],
    records: Sequence[Path],
    network_ids: Sequence[str],
) -> ChartSpec:
    """Validate `params`, check the network count, then render `recipe`."""
    chosen = get_recipe(recipe)
    validated = validate_params(recipe, params)
    check_network_count(chosen, network_ids)
    return chosen.render(validated, records, network_ids)


def check_network_count(recipe: Recipe, network_ids: Sequence[str]) -> None:
    """Refuse an empty network list or one beyond the recipe's `max_networks`."""
    if not network_ids:
        msg = f"recipe {recipe.name!r} needs at least one network"
        raise ChartRenderError(msg)
    if len(network_ids) > recipe.max_networks:
        msg = (
            f"recipe {recipe.name!r} draws at most {recipe.max_networks} "
            f"network(s), got {len(network_ids)}"
        )
        raise ChartRenderError(msg)


def validate_params(recipe: str, params: dict[str, Any]) -> BaseModel:
    """`params` as the recipe's params model, else a `ChartRenderError`."""
    try:
        return get_recipe(recipe).params_model.model_validate(params)
    except ValidationError as err:
        raise ChartRenderError(_describe(recipe, err)) from err


def _describe(recipe: str, err: ValidationError) -> str:
    parts = [
        f"{'.'.join(str(p) for p in e['loc']) or 'params'}: {e['msg']}"
        for e in err.errors()
    ]
    return f"invalid params for recipe {recipe!r}: " + "; ".join(parts)
