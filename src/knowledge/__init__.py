"""The knowledge reader: cards and policy tables as a pure function of a root.

`Knowledge.open(root, model)` and `Policy.open(root)` are the only
availability checks and return bound handles over the knowledge tree.
The package never imports the app, so the tree's format has one owner.
"""

from knowledge.cards import (
    CARRIER_BOOKS,
    MODELS,
    BoundaryRung,
    Carrier,
    CarrierBook,
    CarrierSection,
    DataQuality,
    InputFigures,
    InputFiguresSection,
    InputFile,
    Knowledge,
    Lever,
    Method,
    MethodRef,
    MethodSection,
    Model,
    PlotRef,
    Rung,
    Topic,
    TopicSection,
    VersionAnchor,
)
from knowledge.errors import KnowledgeError
from knowledge.policy import TABLES, Coverage, Policy, Table

__all__ = [
    "CARRIER_BOOKS",
    "MODELS",
    "TABLES",
    "BoundaryRung",
    "Carrier",
    "CarrierBook",
    "CarrierSection",
    "Coverage",
    "DataQuality",
    "InputFigures",
    "InputFiguresSection",
    "InputFile",
    "Knowledge",
    "KnowledgeError",
    "Lever",
    "Method",
    "MethodRef",
    "MethodSection",
    "Model",
    "PlotRef",
    "Policy",
    "Rung",
    "Table",
    "Topic",
    "TopicSection",
    "VersionAnchor",
]
