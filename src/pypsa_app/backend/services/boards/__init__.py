"""Boards: the figures shown for a record, from the catalogue and stored entries."""

from pypsa_app.backend.services.boards.service import (
    CompareView,
    PlacedEntry,
    add_entry,
    board,
    compare_view,
    figure,
    place_charts,
    remove_entry,
    reorder,
    restore_entry,
)

__all__ = [
    "CompareView",
    "PlacedEntry",
    "add_entry",
    "board",
    "compare_view",
    "figure",
    "place_charts",
    "remove_entry",
    "reorder",
    "restore_entry",
]
