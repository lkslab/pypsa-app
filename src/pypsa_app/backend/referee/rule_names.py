"""The rule-names check: does every helper a staged rule file calls exist?

A staged rule file (a bundle's rule change, or a cited method payload's rule)
is included into the workflow by `custom_rules`, and Snakemake evaluates its
module-level code and its rules' directives (input, output, params, ...) while
it parses the workflow. A call to a helper nothing defines -- `networks(...)`
where the workflow's own path helper is `resources(...)` -- is a NameError
there, and the run fails before its first job.

Snakemake is not installed beside the app, so the check is static: it masks
strings and comments, reads the names called at parse time off the staged
text (module-level code and every directive but the ones that only run with a
job: run, shell, script, notebook, wrapper, cwl, template_engine, message),
and looks each one up among the names the staged files and the checkout's
Snakefile and rule files define or import, Python's builtins, and the names
Snakemake puts into a Snakefile's namespace. Code inside a `def` body or a
`run:` block is not checked.
"""

from __future__ import annotations

import builtins
import difflib
import keyword
import re
from typing import TYPE_CHECKING

from pypsa_app.backend.referee.verdict import Verdict

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

# The names a Snakefile sees without defining them: the snakemake.workflow
# module namespace the Snakefile executes in, the ioutils it registers there
# and the workflow's own globals (snakemake 9.25, generated from the fork's
# locked env).
SNAKEMAKE_NAMES = frozenset(
    {
        "access", "ancient", "api", "as_py_module", "async_runner", "branch",
        "caching", "chain", "checkpoints", "choose_file", "choose_folder",
        "choose_tmp", "collect", "config", "copy", "cwl", "dataclass",
        "datetime", "directory", "dis", "ensure", "evaluate", "exists",
        "expand", "extract_checksum", "field", "filterfalse", "flag",
        "flatten", "format_resources", "from_queue", "gather", "get_appdirs",
        "get_name_modifier_func", "gitfile", "github", "gitlab",
        "glob_wildcards", "hashlib", "infer_source_file", "is_local_file",
        "jobs_to_rulenames", "lazy_property", "linecache", "local", "logger",
        "lookup", "multiext", "namedtuple", "not_iterable", "notebook", "os",
        "output", "params", "parse", "parse_input", "partial", "pep", "pipe",
        "platform", "prepend_param", "protected", "re", "render_template",
        "repeat", "report", "resources", "rules", "scatter", "script",
        "service", "shell", "simplify_path", "smart_join", "snakemake",
        "sourcecache", "sourcecache_entry", "storage", "subpath", "subprocess",
        "sys", "tarfile", "temp", "tempfile", "temporary", "threading",
        "threads", "touch", "unpack", "update_config", "update_lineno",
        "workflow", "wrapper",
    }
)  # fmt: skip

# Directives whose body only runs with a job (or is plain text), never at parse.
_JOB_TIME_DIRECTIVES = frozenset(
    {
        "run",
        "shell",
        "script",
        "notebook",
        "wrapper",
        "cwl",
        "template_engine",
        "message",
    }
)

# `if (`, `in (`, `not (` read as calls to the call pattern.
_KEYWORDS = frozenset(keyword.kwlist) | frozenset(keyword.softkwlist)

_STRING = re.compile(
    r'(?s)[rRbBuUfF]{0,2}("""(?:\\.|.)*?"""|\'\'\'(?:\\.|.)*?\'\'\''
    r'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\')'
)
_COMMENT = re.compile(r"#[^\n]*")
_CALL = re.compile(r"(?<![\w.])([A-Za-z_]\w*)\s*\(")
_LAMBDA = re.compile(r"\blambda\s+([^:]*):")
_DEF = re.compile(r"^\s*(?:async\s+)?(?:def|class)\s+([A-Za-z_]\w*)", re.MULTILINE)
_ASSIGN = re.compile(
    r"^\s*([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)\s*(?::[^=\n]*)?=(?!=)",
    re.MULTILINE,
)
_FOR = re.compile(r"^\s*for\s+([A-Za-z_][\w\s,]*?)\s+in\b", re.MULTILINE)
_IMPORT = re.compile(r"^\s*import\s+([^\n]+)", re.MULTILINE)
_FROM_IMPORT = re.compile(
    r"^\s*from\s+[\w.]+\s+import\s+(\([^)]*\)|[^\n]+)", re.MULTILINE
)
_RULE_HEADER = re.compile(r"^(?:rule|checkpoint)\b[^:]*:")
_RULE_NAME = re.compile(r"^(?:rule|checkpoint)\s+([A-Za-z_]\w*)\s*:")
_DIRECTIVE = re.compile(r"^([A-Za-z_]\w*)\s*:(.*)$")


def mask(text: str) -> str:
    """`text` with string literals and comments blanked, newlines kept, so
    line structure survives and nothing inside a string reads as a call."""

    def blank(match: re.Match[str]) -> str:
        return re.sub(r"[^\n]", " ", match.group(0))

    return _COMMENT.sub(blank, _STRING.sub(blank, text))


def split_rules(text: str) -> list[tuple[str, dict[str, str]]]:
    """Each rule or checkpoint of a Snakefile text as (name, {directive: body}),
    the body being the directive's own line remainder and its indented lines.
    An anonymous rule is named ''."""
    rules: list[tuple[str, dict[str, str]]] = []
    directives: dict[str, str] | None = None
    directive: str | None = None
    for line in text.splitlines():
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        body = line.strip()
        if indent == 0:
            directives = directive = None
            if _RULE_HEADER.match(body):
                named = _RULE_NAME.match(body)
                directives = {}
                rules.append((named.group(1) if named else "", directives))
            continue
        if directives is None:
            continue
        match = _DIRECTIVE.match(body)
        if match and indent <= 4:  # noqa: PLR2004 a directive's own indent
            directive, rest = match.group(1), match.group(2).strip()
            directives[directive] = rest
        elif directive is not None:
            directives[directive] = f"{directives[directive]}\n{body}".strip()
    return rules


def _split_names(text: str) -> set[str]:
    return set(re.findall(r"[A-Za-z_]\w*", text))


def _outside_rules(masked: str) -> str:
    """The masked lines outside every rule body: a directive's keyword
    argument (`network=...`) assigns nothing in the module namespace."""
    kept: list[str] = []
    in_rule = False
    for line in masked.splitlines():
        if line.strip() and not line[0].isspace():
            in_rule = bool(_RULE_HEADER.match(line.strip()))
        kept.append("" if in_rule else line)
    return "\n".join(kept)


def defined_names(text: str) -> set[str]:
    """Names a Snakefile or Python text defines or imports outside its rules."""
    masked = _outside_rules(mask(text))
    names = set(_DEF.findall(masked))
    for match in _ASSIGN.findall(masked):
        names |= _split_names(match)
    for match in _FOR.findall(masked):
        names |= _split_names(match)
    for match in _IMPORT.findall(masked):
        for part in match.split(","):
            words = part.split()
            if not words:
                continue
            names.add(words[-1] if "as" in words else words[0].split(".")[0])
    for match in _FROM_IMPORT.findall(masked):
        for part in match.strip("()").split(","):
            words = part.split()
            if words:
                names.add(words[-1])
    return names


def parse_time_calls(text: str) -> list[tuple[int, str]]:
    """(line number, name) of every bare call Snakemake evaluates at parse time:
    module-level code and the parse-time directives of each rule, skipping
    `def`/`class` bodies, job-time directives and a lambda's own parameters."""
    calls: list[tuple[int, str]] = []
    in_def = False
    in_rule = False
    directive: str | None = None
    for number, line in enumerate(mask(text).splitlines(), start=1):
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        body = line.strip()
        if indent == 0:
            in_def = body.startswith(("def ", "async def ", "class ", "@"))
            in_rule = bool(_RULE_HEADER.match(body))
            directive = None
            if in_def or in_rule:
                continue
        elif in_def:
            continue
        elif in_rule:
            match = _DIRECTIVE.match(body)
            if match and indent <= 4:  # noqa: PLR2004 - a directive's own indent
                directive, body = match.group(1), match.group(2)
            if directive in _JOB_TIME_DIRECTIVES:
                continue
        local = set()
        for params in _LAMBDA.findall(body):
            local |= _split_names(params)
        calls.extend(
            (number, name) for name in _CALL.findall(body) if name not in local
        )
    return calls


def check_rule_names(
    staged: Mapping[str, str], checkout_texts: Iterable[str]
) -> Verdict:
    """Fail every parse-time call in a staged `.smk` file that nothing defines.

    `staged` maps submission-relative paths to the staged texts (rules and
    scripts alike, so a helper a staged file defines counts), and
    `checkout_texts` are the checkout's Snakefile and rule files.
    """
    verdict = Verdict(checker="rule-names")
    rules = {rel: text for rel, text in staged.items() if rel.endswith(".smk")}
    if not rules:
        verdict.skip("no-staged-rules", "no staged rule file to check")
        return verdict
    known = set(dir(builtins)) | SNAKEMAKE_NAMES | _KEYWORDS
    for text in checkout_texts:
        known |= defined_names(text)
    for text in staged.values():
        known |= defined_names(text)
    for rel, text in sorted(rules.items()):
        missing = sorted(
            (number, name)
            for number, name in set(parse_time_calls(text))
            if name not in known
        )
        if not missing:
            verdict.ok("rule-names-resolved", f"{rel}: every called helper exists")
            continue
        for number, name in missing:
            near = difflib.get_close_matches(name, sorted(known), n=1)
            hint = f"; did you mean '{near[0]}'?" if near else ""
            verdict.fail(
                "undefined-name",
                f"{rel}:{number}: calls '{name}', which neither the staged files, "
                "the workflow's Snakefile and rule files, Python nor Snakemake "
                "define -- Snakemake would stop with a NameError while parsing "
                f"the workflow{hint}",
            )
    return verdict


def checkout_rule_texts(model_root: Path) -> list[str]:
    """The checkout's Snakefile and `rules/**/*.smk` texts, unreadable ones skipped."""
    paths = [model_root / "Snakefile"]
    rules_root = model_root / "rules"
    if rules_root.is_dir():
        paths.extend(sorted(rules_root.rglob("*.smk")))
    texts = []
    for path in paths:
        try:
            texts.append(path.read_text(errors="ignore"))
        except OSError:
            continue
    return texts
