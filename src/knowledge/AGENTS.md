# Knowledge package

Rules for the cards and the gold cases beside them (`base/models/<id>/gold/`).

- A card PR adds at least one gold case citing the card.
- A card deletion moves its gold cases in the same PR.
- A fork bump is one line: the manifest's `workflow.pinned_ref`, the only anchor.
