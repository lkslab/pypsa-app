"""The knowledge package's one error.

Messages are model-facing and never carry a filesystem path.
"""


class KnowledgeError(Exception):
    """A card or table could not be resolved."""
