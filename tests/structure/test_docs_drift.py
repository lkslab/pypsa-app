"""Prose docs name only what exists; operator docs name no source path.

Operator docs (`docs/*.md`) name no path under `src/`, `tests/` or `frontend/app/src/`
and are linked from `README.md`. Contributor docs (`docs/dev/`, `frontend/DESIGN.md`,
`frontend/app/README.md`) may name them and are linked from `AGENTS.md`.

The scanned docs are the root `README.md`, `AGENTS.md` and `SECURITY.md`,
`frontend/DESIGN.md`, `frontend/app/README.md` and every markdown file under
`docs/`. A backticked token that looks like a path must name a tracked file or
directory, match one from the right, or be gitignored (a runtime path). A
relative markdown link must resolve from the doc's directory. `make`,
`npm run` and `pre-commit run` in code spans and fenced blocks must name a
Makefile target, a `frontend/app/package.json` script or a hook id. Every doc
under `docs/` must be linked from the index of its audience: `README.md` for
operator docs (`docs/*.md`), `AGENTS.md` for contributor docs (`docs/dev/`,
`frontend/DESIGN.md`, `frontend/app/README.md`). A token that is none of these
but still right (an image name, a path on a remote host) goes in `ALLOWED` with a
reason.
"""

from __future__ import annotations

import json
import posixpath
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]

NAMED_DOCS = (
    "README.md",
    "AGENTS.md",
    "SECURITY.md",
    "frontend/DESIGN.md",
    "frontend/app/README.md",
)
SOURCE_PREFIXES = ("src/", "tests/", "frontend/app/src/")
INDEX_OF = {
    "docs/dev/": "AGENTS.md",
    "docs/": "README.md",
    "frontend/DESIGN.md": "AGENTS.md",
    "frontend/app/README.md": "AGENTS.md",
}
INDEX_DOCS = ("README.md", "AGENTS.md")


def index_of(rel: str) -> str | None:
    """The index doc that must link `rel`, by the longest matching `INDEX_OF` key."""
    keys = [k for k in INDEX_OF if rel.startswith(k)]
    return INDEX_OF[max(keys, key=len)] if keys else None


ALLOWED: dict[str, dict[str, str]] = {
    "frontend/app/README.md": {
        "map/sources": "map endpoint sub-path",
        ".ts": "an extension",
    },
    "AGENTS.md": {
        "lkslab/pypsa-app": "repository slug",
        "LukasFrankenQ/pypsa-eur": "repository slug",
    },
    "docs/dev/development.md": {
        "LukasFrankenQ/pypsa-eur": "repository slug",
        "design/banned-classes": "oxlint rule id",
    },
    "docs/backends.md": {
        "data_dir/backends.yaml": "runtime path under the data dir",
        "config.v8+.yaml": "a profile file on the remote",
        "config.yaml": "a profile file on the remote",
        "workdir-layout.yaml": "a workflow file on the remote",
    },
    "docs/assistant.md": {
        "![caption](figures/plot.png)": "example report image line",
    },
    "docs/runs.md": {
        "config/test/config.validator.yaml": "a pypsa-eur path",
    },
    "docs/dev/testing.md": {
        "linux/amd64": "a Docker platform",
    },
    "docs/dev/architecture.md": {
        ".pypsa-app/project.json": "workdir runtime file",
        "workdir-layout.yaml": "a workflow file on the remote",
    },
    "docs/workdirs.md": {
        "results/output.txt": "example workdir file",
        ".git/info/exclude": "workdir runtime file",
        ".pypsa-app/project.json": "workdir runtime file",
        ".pypsa-app/state": "workdir runtime dir",
        "project.json": "workdir runtime file",
    },
}

_PATH_EXTENSIONS = (
    ".py .ts .tsx .md .yaml .yml .toml .json .sh .cfg .ini .nc .txt .css .html .lock"
).split()
_NOT_PATH_CHARS = re.compile(r"""[\s<>*{}$=@;'"]""")
_SPAN_RE = re.compile(r"`([^`]+)`")
_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
_CMD_START = r"(?:^|&&|\|\||[;|(]|\$\s)\s*(?:[A-Z_][A-Z0-9_]*=\S*\s+)*"
_MAKE_RE = re.compile(_CMD_START + r"make\s+(\S+)")
_NPM_RE = re.compile(r"\bnpm run\s+(\S+)")
_PRECOMMIT_RE = re.compile(r"\bpre-commit run\b([^;&|]*)")
_WORD_RE = re.compile(r"[A-Za-z0-9_.:-]+")
_MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9_.-]+):(?!=)", re.MULTILINE)


@dataclass(frozen=True)
class Finding:
    doc: str
    line: int
    kind: str
    token: str

    def __str__(self) -> str:
        return f"{self.doc}:{self.line} {self.kind} {self.token}"


def docs_in(root: Path) -> list[Path]:
    """The named docs that exist plus every markdown file under `docs/`, sorted."""
    named = [root / name for name in NAMED_DOCS if (root / name).is_file()]
    under_docs = list((root / "docs").rglob("*.md")) if (root / "docs").is_dir() else []
    return sorted(set(named + under_docs))


class _Tree:
    """What exists under a root: tracked paths, their directories and suffixes."""

    def __init__(self, root: Path) -> None:
        self.root = root
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        files = {p for p in out.split("\0") if p}
        dirs = {
            "/".join(parts[:i])
            for p in files
            for parts in [p.split("/")]
            for i in range(1, len(parts))
        }
        self.paths = files | dirs
        self._ignored: dict[str, bool] = {}

    def matches(self, token: str) -> set[str]:
        """Tracked files and directories the token names, matched from the right."""
        stripped = _strip_extension(token)
        by_extension = not token.endswith(tuple(_PATH_EXTENSIONS))
        return {
            p
            for p in self.paths
            if token in _component_suffixes(p)
            or token in _component_suffixes(_strip_extension(p))
            or (by_extension and stripped in _component_suffixes(_strip_extension(p)))
        }

    def has_path(self, token: str) -> bool:
        return (
            bool(self.matches(token))
            or self.is_ignored(token)
            or self.is_ignored(f"{token}/x")
        )

    def is_ignored(self, path: str) -> bool:
        if path not in self._ignored:
            result = subprocess.run(
                ["git", "-C", str(self.root), "check-ignore", "-q", path],
                capture_output=True,
                check=False,
            )
            self._ignored[path] = result.returncode == 0
        return self._ignored[path]


def _component_suffixes(path: str) -> Iterator[str]:
    parts = path.split("/")
    for i in range(len(parts)):
        yield "/".join(parts[i:])


def _strip_extension(path: str) -> str:
    head, _, last = path.rpartition("/")
    if "." not in last.lstrip("."):
        return path
    stem = last[: last.rindex(".")]
    return f"{head}/{stem}" if head else stem


def _path_token(span: str) -> str | None:
    """The path a code span names, or None when it does not look like one."""
    if _NOT_PATH_CHARS.search(span) or span.startswith(("http", "-", "/", "~")):
        return None
    token = span.split("::", 1)[0].rstrip("/")
    if not token or token.split("/", 1)[0].isdigit():
        return None
    if "/" in token or token.endswith(tuple(_PATH_EXTENSIONS)):
        return token
    return None


def _scan_lines(text: str) -> Iterator[tuple[int, str, bool]]:
    """Each line with its number and whether it sits inside a fenced block."""
    fenced = False
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("```"):
            fenced = not fenced
            continue
        yield number, line, fenced


def _resolve_link(doc_rel: str, target: str) -> str | None:
    """The repo-relative path a relative link points at, or None to skip it."""
    if target.startswith(("http", "mailto:", "#")):
        return None
    target = target.split("#", 1)[0]
    if not target:
        return None
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(doc_rel), target))
    return resolved.rstrip("/")


def _make_targets(root: Path) -> set[str]:
    makefile = root / "Makefile"
    if not makefile.is_file():
        return set()
    return set(_MAKE_TARGET_RE.findall(makefile.read_text())) - {".PHONY"}


def _npm_scripts(root: Path) -> set[str]:
    package = root / "frontend/app/package.json"
    if not package.is_file():
        return set()
    return set(json.loads(package.read_text()).get("scripts", {}))


def _hook_ids(root: Path) -> set[str]:
    config = root / ".pre-commit-config.yaml"
    if not config.is_file():
        return set()
    data = yaml.safe_load(config.read_text()) or {}
    return {
        hook["id"]
        for repo in data.get("repos", [])
        for hook in repo.get("hooks", [])
        if "id" in hook
    }


def _word(raw: str) -> str | None:
    match = _WORD_RE.match(raw)
    if not match:
        return None
    word = match.group(0).rstrip(".:,")
    return word or None


def _command_findings(
    chunk: str, targets: set[str], scripts: set[str], hooks: set[str]
) -> Iterator[tuple[str, str]]:
    for match in _MAKE_RE.finditer(chunk):
        raw = match.group(1)
        word = None if raw.startswith("-") else _word(raw)
        if word and word == raw.rstrip(".,;:)`") and word not in targets:
            yield "unknown-make-target", word
    for match in _NPM_RE.finditer(chunk):
        word = _word(match.group(1))
        if word and word not in scripts:
            yield "unknown-npm-script", word
    for match in _PRECOMMIT_RE.finditer(chunk):
        rest = match.group(1).split()
        if "--files" in rest:
            continue
        hook = next((w for w in rest if not w.startswith("-")), None)
        word = _word(hook) if hook else None
        if word and word not in hooks:
            yield "unknown-hook-id", word


def _is_operator_doc(rel: str) -> bool:
    return index_of(rel) == "README.md"


def doc_findings(
    root: Path, allowlist: Mapping[str, Mapping[str, str]] = ALLOWED
) -> list[Finding]:
    """Every dead reference in the docs under root, in doc and line order."""
    tree = _Tree(root)
    targets, scripts, hooks = _make_targets(root), _npm_scripts(root), _hook_ids(root)
    findings: list[Finding] = []
    indexed: dict[str, set[str]] = {}
    for doc in docs_in(root):
        rel = doc.relative_to(root).as_posix()
        allowed = allowlist.get(rel, {})
        for number, line, fenced in _scan_lines(doc.read_text()):
            spans = [] if fenced else _SPAN_RE.findall(line)
            for chunk in [line] if fenced else spans:
                for kind, token in _command_findings(chunk, targets, scripts, hooks):
                    findings.append(Finding(rel, number, kind, token))
            if fenced:
                continue
            for span in spans:
                path = _path_token(span)
                if not path or path in allowed:
                    continue
                if not tree.has_path(path):
                    findings.append(Finding(rel, number, "dead-path", path))
                elif _is_operator_doc(rel):
                    found = tree.matches(path)
                    if found and all(
                        f"{m}/".startswith(SOURCE_PREFIXES) for m in found
                    ):
                        findings.append(Finding(rel, number, "code-path", path))
            for target in _LINK_RE.findall(_SPAN_RE.sub("", line)):
                resolved = _resolve_link(rel, target)
                if resolved is None:
                    continue
                if rel in INDEX_DOCS:
                    indexed.setdefault(rel, set()).add(resolved)
                if resolved not in tree.paths:
                    findings.append(Finding(rel, number, "dead-link", target))
    for doc in docs_in(root):
        rel = doc.relative_to(root).as_posix()
        index = index_of(rel)
        if index and rel not in indexed.get(index, set()):
            findings.append(Finding(rel, 1, "unindexed-doc", rel))
    return findings


def test_every_allowed_token_is_still_named() -> None:
    stale = [
        f"{doc} {token}"
        for doc, tokens in ALLOWED.items()
        for token in tokens
        if f"`{token}`" not in (REPO_ROOT / doc).read_text()
    ]
    assert stale == []


def test_real_docs_name_only_what_exists() -> None:
    findings = doc_findings(REPO_ROOT)
    assert findings == [], "\n".join(str(f) for f in findings)


def _scaffold(tmp_path: Path, docs: dict[str, str]) -> Path:
    files = {
        "pyproject.toml": "[project]\nname = 'x'\n",
        "Makefile": ".PHONY: check\ncheck:\n\techo ok\n",
        "frontend/app/package.json": json.dumps({"scripts": {"build": "vite"}}),
        ".pre-commit-config.yaml": "repos:\n- repo: local\n  hooks:\n  - id: lint\n",
        ".gitignore": "/data/\n",
        "src/pkg/module.py": "VALUE = 1\n",
        "README.md": "# x\n",
    }
    files.update(docs)
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    return tmp_path


def _findings(
    tmp_path: Path, readme: str, agents: str = "# a\n", **docs: str
) -> list[Finding]:
    files = {"README.md": readme, "AGENTS.md": agents} | {
        f"{k.replace('__', '/')}.md": v for k, v in docs.items()
    }
    return doc_findings(_scaffold(tmp_path, files), allowlist={})


def test_dead_slash_path_is_flagged(tmp_path: Path) -> None:
    assert _findings(tmp_path, "See `src/pkg/gone.py`.\n") == [
        Finding("README.md", 1, "dead-path", "src/pkg/gone.py")
    ]


def test_bare_filename_present_elsewhere_passes(tmp_path: Path) -> None:
    assert _findings(tmp_path, "See `module.py` and `pkg/module.py`.\n") == []


def test_stem_match_passes(tmp_path: Path) -> None:
    assert _findings(tmp_path, "See `pkg/module.VALUE` and `pkg/module`.\n") == []


def test_wrong_extension_is_flagged(tmp_path: Path) -> None:
    assert _findings(tmp_path, "See `pkg/module.md`.\n") == [
        Finding("README.md", 1, "dead-path", "pkg/module.md")
    ]


def test_gitignored_path_passes(tmp_path: Path) -> None:
    assert _findings(tmp_path, "Runs land in `data/projects`.\n") == []


def test_dead_relative_link_is_flagged(tmp_path: Path) -> None:
    assert _findings(tmp_path, "Read [this](docs/gone.md).\n") == [
        Finding("README.md", 1, "dead-link", "docs/gone.md")
    ]


def test_make_targets_are_checked(tmp_path: Path) -> None:
    readme = "Run `make check`, then:\n\n```bash\nmake nope\n```\n"
    assert _findings(tmp_path, readme) == [
        Finding("README.md", 4, "unknown-make-target", "nope")
    ]


def test_unknown_npm_script_is_flagged(tmp_path: Path) -> None:
    readme = "`npm run build` then `npm run nope`.\n"
    assert _findings(tmp_path, readme) == [
        Finding("README.md", 1, "unknown-npm-script", "nope")
    ]


def test_unknown_hook_id_is_flagged(tmp_path: Path) -> None:
    readme = "```\npre-commit run lint --all-files; pre-commit run nope\n```\n"
    assert _findings(tmp_path, readme) == [
        Finding("README.md", 2, "unknown-hook-id", "nope")
    ]


def test_unindexed_doc_is_flagged(tmp_path: Path) -> None:
    findings = _findings(
        tmp_path,
        "See [linked](docs/linked.md).\n",
        docs__linked="# a\n",
        docs__orphan="# b\n",
    )
    assert findings == [Finding("docs/orphan.md", 1, "unindexed-doc", "docs/orphan.md")]


def test_operator_doc_naming_source_path_is_flagged(tmp_path: Path) -> None:
    findings = _findings(
        tmp_path,
        "See [ops](docs/ops.md).\n",
        docs__ops="Edit `src/pkg/module.py`.\n",
    )
    assert findings == [Finding("docs/ops.md", 1, "code-path", "src/pkg/module.py")]


def test_contributor_doc_may_name_source_paths(tmp_path: Path) -> None:
    findings = _findings(
        tmp_path,
        "# x\n",
        agents="See [x](docs/dev/x.md).\n",
        docs__dev__x="Edit `src/pkg/module.py`.\n",
    )
    assert findings == []


def test_doc_listed_by_the_wrong_index_is_flagged(tmp_path: Path) -> None:
    ops = _findings(
        tmp_path / "a", "# x\n", agents="[o](docs/ops.md)\n", docs__ops="# o\n"
    )
    assert ops == [Finding("docs/ops.md", 1, "unindexed-doc", "docs/ops.md")]
    dev = _findings(tmp_path / "b", "[x](docs/dev/x.md)\n", docs__dev__x="# x\n")
    assert dev == [Finding("docs/dev/x.md", 1, "unindexed-doc", "docs/dev/x.md")]


def test_frontend_docs_index_is_agents_md(tmp_path: Path) -> None:
    findings = _findings(
        tmp_path, "[d](frontend/DESIGN.md)\n", frontend__DESIGN="# d\n"
    )
    assert findings == [
        Finding("frontend/DESIGN.md", 1, "unindexed-doc", "frontend/DESIGN.md")
    ]


def test_allowlisted_token_passes(tmp_path: Path) -> None:
    root = _scaffold(tmp_path, {"README.md": "Pull `ghcr.io/org/image`.\n"})
    allowlist = {"README.md": {"ghcr.io/org/image": "image name"}}
    assert doc_findings(root, allowlist=allowlist) == []


def test_testing_docs_tier_table_names_every_checks_job() -> None:
    """The non-nightly rows of the tier table name exactly the Checks jobs."""
    lines = (REPO_ROOT / "docs/dev/testing.md").read_text().splitlines()
    start = lines.index("| Tier | When | Jobs |")
    table = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        table.append([cell.strip() for cell in line.strip().strip("|").split("|")])
    named = {
        token
        for tier, _when, jobs in table
        if tier != "nightly"
        for token in re.findall(r"`([^`]+)`", jobs)
    }
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/checks.yaml").read_text())
    assert named == set(workflow["jobs"])
