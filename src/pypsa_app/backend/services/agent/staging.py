"""The staged files a submission carries in its own directory.

The base workflow checkout is never written. A study that needs more than
config (a method's rule and scripts, a replaced input table, a constraint file)
brings those files in its own directory, and they reach the run through its one
configfile: `custom_rules` lists the staged rules, a data change's `key` points
a config key at its file, and a payload's `config.yaml` is the lowest layer.

`stage_submission` computes that set from the cited methods' `payload/<model>/`
trees, the bundle's `code`, `rule` and `data` changes and the session's source
files. It writes nothing and runs at most a read-only `git rev-parse` (`pin_sha`, for
a registered project), so every check can run it.
`bundle.write_submission_file` is the one writer, at submit.

A code or rule change carries a whole file and only for a new path: a path
the pinned checkout already holds is a core-file change, which is either moved
to a new path or needs a fork change, not a submission.

A data change keyed `solving.options.custom_extra_functionality` stages a
Linopy hook. pypsa-eur's solve imports the file and calls the function named
like its stem with `(n, snapshots, snakemake)` after `n.optimize.create_model()`
(scripts/solve_network.py), so the hook can add constraints to `n.model` and
nothing else: a component added to `n` there never reaches the model, and the
2026-10-30 bundle's hook crashed trying. `check_hook` holds a staged hook to
that shape statically.
"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

import yaml

from pypsa_app.backend.kernel.workdir import (
    MANIFEST_NAME,
    SUBMISSION_CONFIG,
    SUBMISSION_SCENARIOS,
    has_workflow,
    is_plain_relative,
    session_file_path,
    workflow_has_file,
)
from pypsa_app.backend.process.command import CommandError
from pypsa_app.backend.referee.bundle import (
    HOOK_KEY,
    Bundle,
    CodeChange,
    DataChange,
    RuleChange,
    fold,
)
from pypsa_app.backend.referee.citations import knowledge_available
from pypsa_app.backend.referee.methods import PayloadSpec, method_payload_specs
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.services.projects import git as workdir_git
from pypsa_app.backend.utils.validation import InvalidPathError

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable
    from pathlib import Path

    from pypsa_app.backend.models import Project

CHECKER = "staging"

Role = Literal["rule", "script", "data"]

# A code or rule change carries a whole file; a diff has nothing here to
# merge it against.
_DIFF_MARKERS = ("--- ", "+++ ", "@@ ")

# Names the submission writes itself, so no staged file may take them.
_RESERVED_NAMES = frozenset({SUBMISSION_CONFIG, SUBMISSION_SCENARIOS, MANIFEST_NAME})

# The hook's positional parameters, as solve_network calls it.
_HOOK_ARITY = 3
# Network methods that add components, and the component frames a store to
# which adds or rewrites them; neither reaches a model already built.
_ADDING_METHODS = frozenset({"add", "madd"})
_ADDING_METHOD_PREFIX = "import_"
_COMPONENT_FRAMES = frozenset(
    {"links", "buses", "generators", "loads", "stores", "storage_units", "lines"}
)
_HOOK_CHANNEL = (
    "a hook runs after the model is built; a new component or energy path is "
    "a model feature, cite the card's L2+ variant as an open finding"
)


@dataclass(frozen=True)
class StagedFile:
    """One file of the submission, as its directory will carry it."""

    # Submission-relative, e.g. "rules/zygon_cfe.smk".
    path: str
    content: str
    # "methods/<source>/payload", a bundle address "<it>/<idx>" or "session file".
    origin: str
    role: Role

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.content.encode()).hexdigest()


@dataclass(frozen=True)
class Staging:
    """Everything a submission brings besides its config changes."""

    # The workflow pin it stages against, "" when unknown.
    sha: str
    # Insertion-ordered.
    files: dict[str, StagedFile]
    # Submission-relative, include order.
    rule_files: tuple[str, ...]
    # Parsed payload config fragments, merge order.
    layers: tuple[dict[str, Any], ...]
    # (dotted config key, submission-relative path).
    data_keys: tuple[tuple[str, str], ...]

    @property
    def empty(self) -> bool:
        return not self.files

    def texts(self) -> dict[str, str]:
        """The referee's view: path to text."""
        return {path: file.content for path, file in self.files.items()}

    def bundle_texts(self) -> dict[str, str]:
        """The files the bundle's own changes staged (origin a bundle
        address), without the method payloads the cards vetted."""
        return {
            path: file.content
            for path, file in self.files.items()
            if not file.origin.startswith("methods/") and file.origin != "session file"
        }

    def digest(self) -> str:
        """One hash over every staged file, for the manifest."""
        digest = hashlib.sha256()
        for path in sorted(self.files):
            digest.update(path.encode())
            digest.update(b"\0")
            digest.update(self.files[path].content.encode())
            digest.update(b"\0")
        return digest.hexdigest()

    def summary(self) -> list[dict[str, str]]:
        """Path, role and origin per file, for briefs and manifests."""
        return [
            {"path": f.path, "role": f.role, "origin": f.origin}
            for f in self.files.values()
        ]


def empty_staging(sha: str) -> Staging:
    return Staging(sha=sha, files={}, rule_files=(), layers=(), data_keys=())


def _valid_path(rel: str) -> str | None:
    """A normalised submission-relative path, or None when the policy refuses
    it: absolute, `..`, a dot-prefixed segment, or empty."""
    if not is_plain_relative(rel):
        return None
    return str(PurePosixPath(rel))


def _looks_like_diff(content: str) -> bool:
    head = "\n".join(content.splitlines()[:5])
    return any(marker in head for marker in _DIFF_MARKERS)


def _accepts_hook_call(args: ast.arguments) -> bool:
    """Whether the signature takes the hook's three positional arguments."""
    positional = [*args.posonlyargs, *args.args]
    required = len(positional) - len(args.defaults)
    return required <= _HOOK_ARITY and (
        len(positional) >= _HOOK_ARITY or args.vararg is not None
    )


def _hook_function(tree: ast.Module, stem: str) -> ast.FunctionDef | None:
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == stem:
            return node
    return None


def _frame_store(target: ast.expr, network: str) -> str | None:
    """The component frame a store to `target` writes (`n.links = ...`,
    `n.links.loc[...] = ...`, `n.links["x"] = ...`), or None."""
    node = target
    while isinstance(node, ast.Subscript | ast.Attribute):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            if node.value.id == network and node.attr in _COMPONENT_FRAMES:
                return node.attr
            return None
        node = node.value
    return None


def _adding_call(node: ast.Call, network: str) -> str | None:
    """The method name when the call is `network.add/madd/import_*(...)`."""
    func = node.func
    if not (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == network
    ):
        return None
    if func.attr in _ADDING_METHODS or func.attr.startswith(_ADDING_METHOD_PREFIX):
        return func.attr
    return None


def _adds_components(tree: ast.AST, network: str) -> list[str]:
    """What in the hook adds to the network `network`: `network.add(...)`,
    `network.madd(...)`, `network.import_*(...)` and stores into its
    component frames, as source-order descriptions."""
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            method = _adding_call(node, network)
            if method is not None:
                found.append(f"{network}.{method}() at line {node.lineno}")
        elif isinstance(node, ast.Assign | ast.AugAssign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                frame = _frame_store(target, network)
                if frame is not None:
                    found.append(f"a store to {network}.{frame} at line {node.lineno}")
    return found


def check_hook(addr: str, target: str, content: str, verdict: Verdict) -> None:
    """Hold a staged solve hook to the shape pypsa-eur calls: a module whose
    top-level `def <stem>(n, snapshots, snakemake)` constrains `n.model` and
    adds nothing to `n`."""
    stem = PurePosixPath(target).stem
    try:
        tree = ast.parse(content, filename=target)
    except SyntaxError as e:
        verdict.fail(
            "hook-shape",
            f"{addr}: '{target}' does not parse as Python (line {e.lineno}: {e.msg})",
        )
        return
    function = _hook_function(tree, stem)
    if function is None or not _accepts_hook_call(function.args):
        verdict.fail(
            "hook-shape",
            f"{addr}: '{target}' defines no top-level `def {stem}(n, snapshots, "
            f"snakemake)`; pypsa-eur's solve imports the file and calls the "
            "function named like its stem with those three arguments",
        )
        return
    verdict.ok(
        "hook-shape", f"{addr}: '{target}' defines {stem}(n, snapshots, snakemake)"
    )
    # The whole module, not the hook alone: a helper it calls adds just the same.
    positional = [*function.args.posonlyargs, *function.args.args]
    network = positional[0].arg if positional else "n"
    additions = _adds_components(tree, network)
    if additions:
        verdict.fail(
            "hook-adds-components",
            f"{addr}: '{target}' adds to the network ({', '.join(additions)}); "
            f"{_HOOK_CHANNEL}",
        )
    else:
        verdict.ok(
            "hook-adds-components",
            f"{addr}: '{target}' adds no component to the network",
        )


def pin_sha(project: Project) -> str | None:
    """The commit the submission stages against: the project's pin, else the
    clone's HEAD (a registered project never gets a pin)."""
    if project.workflow_sha is not None:
        return project.workflow_sha
    return workdir_git.head_sha(project)


def needs_staging(bundle: Bundle) -> bool:
    """Whether a bundle can bring staged files at all: it cites a method or
    holds a non-config change. A config-only bundle skips staging."""
    if bundle.methods:
        return True
    return any(
        isinstance(change, (CodeChange, RuleChange, DataChange))
        for _addr, change in fold(bundle)
    )


class _Stager:
    """One staging pass: collects files, fragments and findings."""

    def __init__(self, project: Project, sha: str, *, checkout: bool) -> None:
        self.project = project
        self.sha = sha
        self.checkout = checkout
        self.verdict = Verdict(checker=CHECKER)
        self.files: dict[str, StagedFile] = {}
        self.rule_files: list[str] = []
        self.layers: list[dict[str, Any]] = []
        self.data_keys: list[tuple[str, str]] = []

    def _put(
        self, addr: str, rel: str, content: str, origin: str, role: Role
    ) -> str | None:
        path = _valid_path(rel)
        if path is None:
            self.verdict.fail(
                "staged-path-refused",
                f"{addr}: '{rel}' is not a plain relative path "
                "(no absolute paths, no '..', no dot-prefixed segment)",
            )
            return None
        if path in _RESERVED_NAMES:
            self.verdict.fail(
                "staged-path-refused",
                f"{addr}: '{path}' is a file the submission writes itself",
            )
            return None
        prior = self.files.get(path)
        if prior is not None:
            if (
                prior.origin == origin
                and prior.role == role
                and prior.content == content
            ):
                return path
            self.verdict.fail(
                "staged-path-refused",
                f"{addr}: '{path}' is already staged by {prior.origin}",
            )
            return None
        self.files[path] = StagedFile(
            path=path, content=content, origin=origin, role=role
        )
        if role == "rule" and path not in self.rule_files:
            self.rule_files.append(path)
        return path

    def payloads(self, specs: Iterable[PayloadSpec]) -> None:
        for spec in specs:
            addr = f"methods/{spec.method}/payload"
            origin = (
                addr if spec.source == spec.method else f"methods/{spec.source}/payload"
            )
            try:
                fragment = yaml.safe_load(
                    (spec.payload_dir / "config.yaml").read_text(errors="replace")
                )
            except yaml.YAMLError:
                self.verdict.fail(
                    "payload-missing",
                    f"{addr}: methods/{spec.source}/payload config.yaml "
                    "is not valid YAML",
                )
                continue
            if isinstance(fragment, dict):
                self.layers.append(fragment)
            elif fragment is not None:
                self.verdict.fail(
                    "payload-missing",
                    f"{addr}: the '{spec.source}' payload's config.yaml is not "
                    "a mapping",
                )
                continue
            count = 0
            roles: tuple[tuple[str, Role], ...] = (
                ("rules", "rule"),
                ("scripts", "script"),
            )
            for sub, role in roles:
                root = spec.payload_dir / "new" / sub
                if not root.is_dir():
                    continue
                # A payload tree run or imported locally leaves bytecode
                # behind; only its source files are the payload.
                for src in sorted(
                    p
                    for p in root.rglob("*")
                    if p.is_file()
                    and "__pycache__" not in p.parts
                    and p.suffix != ".pyc"
                ):
                    rel = f"{sub}/{src.relative_to(root).as_posix()}"
                    self._put(addr, rel, src.read_text(errors="replace"), origin, role)
                    count += 1
            self.verdict.ok(
                "payload-staged",
                f"{addr}: {count} file(s) from the '{spec.source}' payload",
            )

    def _core_file(self, addr: str, rel: str, kind: str) -> bool:
        """Whether `rel` is a file of the pinned checkout (refused)."""
        if not self.checkout:
            return False
        path = _valid_path(rel)
        if path is not None and workflow_has_file(self.project, path):
            self.verdict.fail(
                "core-file-change",
                f"{addr}: '{path}' is a file of the workflow itself; a {kind} "
                "change brings new files only; target a new path, or the feature "
                "needs a fork change",
            )
            return True
        return False

    def bundle_changes(self, bundle: Bundle, session_id: uuid.UUID) -> None:
        data: list[tuple[str, DataChange]] = []
        for addr, change in fold(bundle):
            if isinstance(change, (CodeChange, RuleChange)):
                content = change.payload.content
                if _looks_like_diff(content):
                    self.verdict.fail(
                        "diff-payload",
                        f"{addr}: '{change.payload.file}' carries a diff; "
                        f"a {change.kind} change carries the whole file",
                    )
                    continue
                if isinstance(change, RuleChange) and not any(
                    line.startswith(f"rule {change.payload.rule_name}:")
                    for line in content.splitlines()
                ):
                    self.verdict.fail(
                        "rule-name-missing",
                        f"{addr}: '{change.payload.file}' defines no rule "
                        f"'{change.payload.rule_name}'",
                    )
                    continue
                if self._core_file(addr, change.payload.file, change.kind):
                    continue
                role: Role = "rule" if isinstance(change, RuleChange) else "script"
                self._put(addr, change.payload.file, content, addr, role)
            elif isinstance(change, DataChange):
                data.append((addr, change))
        for addr, change in data:
            self._data_change(addr, change, session_id)

    def _data_change(
        self, addr: str, change: DataChange, session_id: uuid.UUID
    ) -> None:
        payload = change.payload
        try:
            source = session_file_path(self.project, session_id, payload.source)
        except InvalidPathError:
            source = None
        if source is None or not source.is_file():
            self.verdict.fail(
                "data-source-missing",
                f"{addr}: source '{payload.source}' is not a file the "
                "session wrote (write_session_file first)",
            )
            return
        if payload.key is None:
            target = _valid_path(payload.target)
            readers = [
                f
                for f in self.files.values()
                if f.role == "rule" and target is not None and target in f.content
            ]
            if not readers:
                self.verdict.fail(
                    "data-key-missing",
                    f"{addr}: names no config key and no staged rule reads "
                    f"'{payload.target}'; set `key` to the config key that "
                    "should point at the file",
                )
                return
        content = source.read_text(errors="replace")
        if payload.key == HOOK_KEY:
            check_hook(addr, payload.target, content, self.verdict)
        path = self._put(addr, payload.target, content, "session file", "data")
        if path is not None and payload.key is not None:
            self.data_keys.append((payload.key, path))


def stage_submission(
    project: Project,
    session_id: uuid.UUID,
    bundle: Bundle,
    knowledge_root: Path | None,
) -> tuple[Staging, Verdict]:
    """The files a bundle brings, plus the findings: what could not be
    staged and why. Writes nothing and touches no git state.

    Without a workflow checkout there is nothing to compare new paths
    against, so the core-file check is skipped with a warning.
    """
    checkout = has_workflow(project)
    sha = ""
    if checkout:
        try:
            sha = pin_sha(project) or ""
        except CommandError:
            sha = ""
    stager = _Stager(project, sha, checkout=checkout)
    if not checkout:
        stager.verdict.warn(
            "no-model-checkout",
            "staged paths not checked against the workflow -- no workflow checkout",
        )
    if bundle.methods:
        if knowledge_root is not None and knowledge_available(knowledge_root):
            specs, specs_verdict = method_payload_specs(bundle, knowledge_root)
            stager.verdict.merge(specs_verdict)
            stager.payloads(specs)
        else:
            stager.verdict.warn(
                "knowledge-skip",
                "method payloads not staged -- knowledge base unavailable",
            )
    stager.bundle_changes(bundle, session_id)

    layers = tuple(stager.layers)
    staging = Staging(
        sha=sha,
        files=dict(stager.files),
        rule_files=tuple(stager.rule_files),
        layers=layers,
        data_keys=tuple(stager.data_keys),
    )
    if not staging.empty:
        stager.verdict.ok(
            "submission-staged",
            f"{len(staging.files)} file(s) staged with the submission",
        )
    return staging, stager.verdict


__all__ = [
    "CHECKER",
    "Role",
    "StagedFile",
    "Staging",
    "check_hook",
    "empty_staging",
    "needs_staging",
    "pin_sha",
    "stage_submission",
]
