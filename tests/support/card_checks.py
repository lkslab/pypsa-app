"""Checks over a knowledge tree that the reader's per-card parsing does not cover."""

from knowledge import Knowledge, KnowledgeError


def citation_errors(handle: Knowledge) -> list[str]:
    """Every method a topic cites resolves, and every method is cited by a topic."""
    model = handle.model
    errors: list[str] = []
    cited: set[str] = set()
    for topic in handle.topics():
        if topic.section is None:
            continue
        for ref in topic.section.methods:
            cited.add(ref.id)
            try:
                handle.method(ref.id)
            except KnowledgeError as exc:
                errors.append(f"topics/{topic.id}/{model}: method {ref.id}: {exc}")
    errors.extend(
        f"methods/{m.id}/{model}: not cited by any topic"
        for m in handle.methods()
        if m.covered and m.id not in cited
    )
    return errors
