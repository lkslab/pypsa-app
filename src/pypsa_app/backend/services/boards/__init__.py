"""Boards: the figures shown for a record, from the catalogue and stored entries."""

from pypsa_app.backend.services.boards.service import (
    CompareView,
    PlacedEntry,
    board,
    compare_view,
    place_charts,
    remove_entry,
    restore_entry,
)

__all__ = [
    "CompareView",
    "PlacedEntry",
    "board",
    "compare_view",
    "place_charts",
    "remove_entry",
    "restore_entry",
]
