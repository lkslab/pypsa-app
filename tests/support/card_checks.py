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


def reference_errors(handle: Knowledge) -> list[str]:
    """Every id a topic, config, run or recipe names resolves in the tree.

    A topic's `quantities` are in the vocabulary and its `analysis` is a method.
    A config's `provides` ids are in the vocabulary and have the model's recipe;
    `based_on` names a config; a run's `config` names a config. Reading the
    recipes checks that each is for a vocabulary id.
    """
    model = handle.model
    errors: list[str] = []
    try:
        vocabulary = {q.id for q in handle.quantities()}
        recipes = {r.id for r in handle.recipes()}
    except KnowledgeError as exc:
        return [f"quantities/{model}: {exc}"]
    methods = {method.id for method in handle.methods()}
    for topic in handle.topics():
        where = f"topics/{topic.id}"
        errors.extend(
            f"{where}: quantity {ref.id} is not a quantity"
            for ref in topic.quantities
            if ref.id not in vocabulary
        )
        if topic.analysis is not None and topic.analysis not in methods:
            errors.append(f"{where}: analysis {topic.analysis} is not a method")
    configs = {config.id: config for config in handle.configs()}
    for config in configs.values():
        where = f"configs/{config.id}/{model}"
        if config.based_on is not None and config.based_on not in configs:
            errors.append(f"{where}: based_on {config.based_on} is not a config")
        for quantity in config.provides or []:
            if quantity not in vocabulary:
                errors.append(f"{where}: provides {quantity}, not a quantity")
            elif quantity not in recipes:
                errors.append(f"{where}: provides {quantity}, which has no recipe")
    errors.extend(
        f"runs/{run.id}/{model}: config {run.config} is not a config"
        for run in handle.runs()
        if run.config not in configs
    )
    return errors
