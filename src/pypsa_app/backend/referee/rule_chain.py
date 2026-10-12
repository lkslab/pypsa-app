"""The rule-chain check: a rule the bundle stages never solves the network.

A bundle's rule change joins the workflow through `custom_rules` beside the
cited method payloads' rules; this check reads the bundle's own, since a
payload's rules are the card author's design. One that runs the solve script,
writes a solved network or takes the solve hook as an input is a copy of the
solve chain: it multiplies the submission's solver work by its scenario
count and answers nothing the standard solve does not. A constraint on the
optimisation is a hook file the bundle points at with a data change (key
`solving.options.custom_extra_functionality`), and a derived number (a
price, a dual, a difference between cases) is read off the solved network
after the run. Static over the staged texts, like `rule_names`.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from pypsa_app.backend.referee.rule_names import mask, split_rules
from pypsa_app.backend.referee.verdict import Verdict

if TYPE_CHECKING:
    from collections.abc import Mapping

_SOLVE_SCRIPTS = re.compile(r"\bsolve(?:_operations)?_network\.py\b")
_SOLVED_OUTPUT = re.compile(r"networks/[^\s\"',]*solved")
_SOLVE_HOOK = re.compile(r"custom_extra_functionality")

_CHANNEL = (
    "a constraint on the optimisation is a hook file the bundle points at with "
    "a data change (key solving.options.custom_extra_functionality), and a "
    "derived number is read off the solved network after the run"
)


def _reason(directives: Mapping[str, str], raw: Mapping[str, str]) -> str | None:
    """Why this rule is a solve, or None."""
    if _SOLVE_SCRIPTS.search(raw.get("script", "")):
        return "runs the workflow's solve script"
    if _SOLVED_OUTPUT.search(raw.get("output", "")):
        return "writes a solved network"
    if _SOLVE_HOOK.search(directives.get("input", "")):
        return "takes the solve hook as an input"
    return None


def check_rule_chain(staged: Mapping[str, str]) -> Verdict:
    """Fail every staged rule that re-solves the network.

    `staged` maps submission-relative paths to the staged texts; only the
    `.smk` files are read. Strings count for the script and output directives
    (a path is a string), so those are matched on the raw text, while the
    input directive is matched with strings masked (a helper name).
    """
    verdict = Verdict(checker="rule-chain")
    rules = {rel: text for rel, text in staged.items() if rel.endswith(".smk")}
    if not rules:
        verdict.skip("no-staged-rules", "no staged rule file to check")
        return verdict
    for rel, text in sorted(rules.items()):
        masked_rules = dict(split_rules(mask(text)))
        offenders = [
            (name, reason)
            for name, raw in split_rules(text)
            if (reason := _reason(masked_rules.get(name, {}), raw)) is not None
        ]
        if not offenders:
            verdict.ok("rule-chain-builds-only", f"{rel}: no staged rule solves")
            continue
        for name, reason in offenders:
            verdict.fail(
                "staged-rule-solves",
                f"{rel}: rule '{name}' {reason}, so it re-solves the network and "
                f"multiplies the run by its scenario count; {_CHANNEL}",
            )
    return verdict
