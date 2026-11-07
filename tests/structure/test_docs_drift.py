"""Prose docs name only paths, links, make targets, npm scripts and hooks that exist.

The scanned docs are the root `README.md`, `AGENTS.md` and `SECURITY.md`,
`frontend/DESIGN.md`, `frontend/app/README.md` and every markdown file under
`docs/`. A backticked token that looks like a path must name a tracked file or
directory, match one from the right, or be gitignored (a runtime path). A
relative markdown link must resolve from the doc's directory. `make`,
`npm run` and `pre-commit run` in code spans and fenced blocks must name a
Makefile target, a `frontend/app/package.json` script or a hook id. Every doc
under `docs/` must be linked from `README.md` or `AGENTS.md`. A token that is
none of these but still right (an image name, a path on a remote host) goes in
`ALLOWED` with a reason.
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
INDEX_DOCS = ("README.md", "AGENTS.md")

ALLOWED: dict[str, dict[str, str]] = {
    "README.md": {
        "ghcr.io/lkslab/pypsa-app-vm": "image name",
        "VM_PIXI_DIR/envs": "path under an env var",
        "map/sources": "map endpoint sub-path",
        ".ts": "an extension",
    },
    "AGENTS.md": {
        "lkslab/pypsa-app": "repository slug",
        "lkslab/pypsa-eur": "repository slug",
        "lkslab/zygon-knowledge": "repository slug",
        "lkstrp/pypsa-app": "repository slug",
    },
    "docs/agent.md": {
        "lkslab/zygon-knowledge": "repository slug",
    },
    "docs/development.md": {
        "lkslab/pypsa-eur": "repository slug",
        "lkslab/zygon-knowledge": "repository slug",
        "CLAUDE.md": "in the knowledge submodule",
        "try/except": "Python syntax",
    },
    "docs/backends.md": {
        "data_dir/backends.yaml": "runtime path under the data dir",
        "config.v8+.yaml": "a profile file on the remote",
    },
    "docs/runs.md": {
        "config/test/config.validator.yaml": "a pypsa-eur path",
    },
    "docs/workdirs.md": {
        "results/output.txt": "example workdir file",
        ".git/info/exclude": "workdir runtime file",
        ".pypsa-app/project.json": "workdir runtime file",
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
        self.suffixes = {s for p in self.paths for s in _component_suffixes(p)}
        self.stems = {
            s for p in files for s in _component_suffixes(_strip_extension(p))
        }
        self._ignored: dict[str, bool] = {}

    def has_path(self, token: str) -> bool:
        return (
            token in self.suffixes
            or token in self.stems
            or (
                not token.endswith(tuple(_PATH_EXTENSIONS))
                and _strip_extension(token) in self.stems
            )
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


def doc_findings(
    root: Path, allowlist: Mapping[str, Mapping[str, str]] = ALLOWED
) -> list[Finding]:
    """Every dead reference in the docs under root, in doc and line order."""
    tree = _Tree(root)
    targets, scripts, hooks = _make_targets(root), _npm_scripts(root), _hook_ids(root)
    findings: list[Finding] = []
    indexed: set[str] = set()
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
                token = _path_token(span)
                if token and token not in allowed and not tree.has_path(token):
                    findings.append(Finding(rel, number, "dead-path", token))
            for target in _LINK_RE.findall(_SPAN_RE.sub("", line)):
                resolved = _resolve_link(rel, target)
                if resolved is None:
                    continue
                if rel in INDEX_DOCS:
                    indexed.add(resolved)
                if resolved not in tree.paths:
                    findings.append(Finding(rel, number, "dead-link", target))
    for doc in docs_in(root):
        rel = doc.relative_to(root).as_posix()
        if rel.startswith("docs/") and rel not in indexed:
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


def _findings(tmp_path: Path, readme: str, **docs: str) -> list[Finding]:
    files = {"README.md": readme} | {f"docs/{k}.md": v for k, v in docs.items()}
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
        tmp_path, "See [linked](docs/linked.md).\n", linked="# a\n", orphan="# b\n"
    )
    assert findings == [Finding("docs/orphan.md", 1, "unindexed-doc", "docs/orphan.md")]


def test_allowlisted_token_passes(tmp_path: Path) -> None:
    root = _scaffold(tmp_path, {"README.md": "Pull `ghcr.io/org/image`.\n"})
    allowlist = {"README.md": {"ghcr.io/org/image": "image name"}}
    assert doc_findings(root, allowlist=allowlist) == []
