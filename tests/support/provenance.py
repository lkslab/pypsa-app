"""Resolve the `path:symbol` provenance entries of carrier cards in a fork checkout."""

import ast
import io
import re
import tokenize
from dataclasses import dataclass
from pathlib import Path

from knowledge import Knowledge

_WORD = re.compile(r"[A-Za-z_]\w*")


@dataclass(frozen=True)
class Entry:
    card: str
    field: str
    path: str
    symbol: str

    def __str__(self) -> str:
        return f"{self.card} {self.field}: {self.path}:{self.symbol}"


def parse(provenance: str) -> list[tuple[str, str]]:
    """The `(path, symbol)` parts of one provenance string worth resolving."""
    out: list[tuple[str, str]] = []
    for part in provenance.split(";"):
        path, sep, symbol = part.strip().partition(":")
        if not sep or path.startswith("data/"):
            continue
        out.append((path.strip(), symbol.strip()))
    return out


def provenance_entries(handle: Knowledge) -> list[Entry]:
    """Every provenance entry in levers, where-blocks and out-of-box blocks."""
    entries: list[Entry] = []
    for carrier in handle.carriers():
        section = carrier.section
        if section is None:
            continue
        card = f"carriers/{carrier.book}/{carrier.id}"
        fields = [
            (f"levers[{i}].provenance", lever.provenance)
            for i, lever in enumerate(section.levers)
        ]
        fields += [
            (f"where[{i}].provenance", str(block.get("provenance", "")))
            for i, block in enumerate(section.where)
        ]
        fields.append(("out_of_box.provenance", section.out_of_box.provenance))
        for field, text in fields:
            entries.extend(Entry(card, field, p, s) for p, s in parse(text))
    return entries


def unresolved(entries: list[Entry], fork_root: Path) -> list[Entry]:
    """The entries whose path or symbol is not in the fork checkout."""
    files: dict[str, _File | None] = {}
    return [e for e in entries if not _resolves(e, fork_root, files)]


@dataclass
class _File:
    text: str
    py: bool
    names: set[str]
    strings: list[str]
    words: set[str]


def _load(path: Path) -> _File:
    text = path.read_text(errors="replace")
    if path.suffix != ".py":
        return _File(text, py=False, names=set(), strings=[], words=set())
    strings = _strings(text)
    words = {w for s in strings for w in _WORD.findall(s)}
    return _File(text, py=True, names=_py_names(text), strings=strings, words=words)


def _resolves(entry: Entry, root: Path, files: dict[str, _File | None]) -> bool:
    path = root / entry.path
    if entry.path not in files:
        files[entry.path] = _load(path) if path.is_file() else None
    file = files[entry.path]
    if file is None:
        return False
    if not file.py:
        return entry.symbol.rsplit(".", 1)[-1] in file.text
    symbol = entry.symbol.removeprefix("def ").removeprefix("class ").strip()
    if symbol in file.names or any(symbol in s for s in file.strings):
        return True
    # a dotted path binds its last segment, `{engine}` stands for any text
    last = symbol.rsplit(".", 1)[-1]
    if last in file.names:
        return True
    pattern = re.compile(".*".join(re.escape(p) for p in re.split(r"\{\w+\}", symbol)))
    if any(pattern.search(s) for s in file.strings):
        return True
    # a code snippet quoted verbatim, spacing aside
    return _squash(symbol) in _squash(file.text)


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _py_names(text: str) -> set[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set()
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg)
    return names


def _strings(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    found = [
        n.value
        for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str)
    ]
    # cards also cite phrases from the comments next to the code
    comments = [
        tok.string
        for tok in tokenize.generate_tokens(io.StringIO(text).readline)
        if tok.type == tokenize.COMMENT
    ]
    return found + comments
