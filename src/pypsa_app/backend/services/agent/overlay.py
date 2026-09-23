"""The overlay: the files a submission stitches onto the workflow checkout.

One base workflow serves every project. A study that needs more than
config, a method's pre-tested rule and scripts, a replaced input table, a
custom constraint file, gets those files laid over the pinned commit: the
overlay. It is computed purely from the pinned commit, the cited method
cards' `payload/<model>/` trees (`new/**` verbatim, `edits/*.patch` applied
to the pin through a throwaway index), the bundle's own `code`, `rule` and
`data` changes, and the session's authored source files, as a mapping of
workdir-relative path to full text. Resolving patches to whole files at
staging time makes application idempotent and independent of whatever the
tree holds right now.

`stage_overlay` is what the artifact check and the bundle gate run: it
never writes, and every git failure becomes a finding rather than an
exception, so a bundle write always comes back with a verdict.
`apply_overlay` is the one writer, called by `submit_bundle` before the
run row exists: it takes the previous submission's overlay off the tree
(`.pypsa-app/overlay.json` records what was applied, with a hash per
file), refuses to touch a file someone edited by hand since, writes the
new files and records them. A submission with an empty overlay restores
the pristine tree. Only an app-provisioned clone is ever written to: a
registered directory is the user's, and the app writes nothing but
`.pypsa-app/` there.

Ported from zygon's referee/workspace.py (`materialize_payload`,
`apply_folded`) and check_diff.py (the dry-apply drift oracle), over a git
checkout instead of a hardlinked template.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.process.command import CommandError
from pypsa_app.backend.referee.bundle import (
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
from pypsa_app.backend.services.projects.workdir import (
    app_dir,
    has_workflow_clone,
    project_dir,
    session_file_path,
)
from pypsa_app.backend.utils.validation import InvalidPathError

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable

    from pypsa_app.backend.models import Project

logger = logging.getLogger(__name__)

OVERLAY_RECORD = "overlay.json"
RECORD_VERSION = 1
CHECKER = "overlay"

Mode = Literal["added", "modified"]

# A code or rule change carries a whole file; a diff has nothing here to
# merge it against.
_DIFF_MARKERS = ("--- ", "+++ ", "@@ ")


class OverlayError(DomainError):
    """The overlay could not be applied. Client-facing: fail lines or a plain
    sentence naming a workdir-relative path, never a filesystem path."""

    status_code = 422


@dataclass(frozen=True)
class OverlayFile:
    """One file of the overlay, as the checkout will carry it."""

    path: str
    content: str
    # Where it came from: "methods/<id>/payload" or a bundle address "<it>/<idx>".
    origin: str
    mode: Mode

    @property
    def sha256(self) -> str:
        return _sha256(self.content.encode())


@dataclass(frozen=True)
class Overlay:
    """Everything a submission lays over the pinned commit, path-sorted."""

    sha: str
    files: dict[str, OverlayFile]

    @property
    def empty(self) -> bool:
        return not self.files

    def digest(self) -> str:
        """One hash over the whole overlay, for the manifest."""
        digest = hashlib.sha256()
        for path in sorted(self.files):
            digest.update(path.encode())
            digest.update(b"\0")
            digest.update(self.files[path].content.encode())
            digest.update(b"\0")
        return digest.hexdigest()

    def texts(self) -> dict[str, str]:
        """The referee's view: path to text."""
        return {path: file.content for path, file in self.files.items()}

    def summary(self) -> list[dict[str, str]]:
        """Path, mode and origin per file, for briefs and manifests."""
        return [
            {"path": f.path, "mode": f.mode, "origin": f.origin}
            for f in self.files.values()
        ]


@dataclass(frozen=True)
class AppliedFile:
    path: str
    mode: Mode
    sha256: str
    origin: str


@dataclass(frozen=True)
class AppliedOverlay:
    """What `apply_overlay` last put on the tree, as `.pypsa-app/overlay.json`
    records it."""

    version: int
    sha: str
    digest: str
    applied_at: str
    files: list[AppliedFile]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def empty_overlay(sha: str) -> Overlay:
    return Overlay(sha=sha, files={})


def _valid_path(rel: str) -> str | None:
    """A normalised workdir-relative path, or None when the policy refuses
    it: absolute, `..`, a dot-prefixed segment (`.git`, `.pypsa-app`,
    `.snakemake`), or empty."""
    pure = PurePosixPath(rel)
    parts = pure.parts
    if not parts or pure.is_absolute() or str(pure) in (".", ""):
        return None
    if any(part == ".." or part.startswith(".") for part in parts):
        return None
    return str(pure)


def _looks_like_diff(content: str) -> bool:
    head = "\n".join(content.splitlines()[:5])
    return any(marker in head for marker in _DIFF_MARKERS)


def pin_sha(project: Project) -> str | None:
    """The commit the overlay stages against: the project's pin, else the
    clone's HEAD (a registered project never gets a pin)."""
    if project.workflow_sha is not None:
        return project.workflow_sha
    return workdir_git.head_sha(project)


# ── staging ──────────────────────────────────────────────────────────────────


class _Stager:
    """One staging pass: collects files and findings."""

    def __init__(self, project: Project, sha: str) -> None:
        self.project = project
        self.sha = sha
        self.verdict = Verdict(checker=CHECKER)
        self.files: dict[str, OverlayFile] = {}

    def _mode(self, path: str) -> Mode:
        return (
            "modified"
            if workdir_git.blob_exists(self.project, self.sha, path)
            else "added"
        )

    def _put(self, addr: str, rel: str, content: str, origin: str) -> None:
        path = _valid_path(rel)
        if path is None:
            self.verdict.fail(
                "overlay-path-refused",
                f"{addr}: '{rel}' is not a plain workdir-relative path "
                "(no absolute paths, no '..', no dot-prefixed segment)",
            )
            return
        if path in self.files:
            prior = self.files[path]
            self.verdict.warn(
                "overlay-shadowed",
                f"{addr}: '{path}' replaces the file {prior.origin} brought",
            )
        self.files[path] = OverlayFile(
            path=path, content=content, origin=origin, mode=self._mode(path)
        )

    def payloads(self, specs: Iterable[PayloadSpec]) -> None:
        # (address, origin, patch) in application order.
        patches: list[tuple[str, str, Path]] = []
        for spec in specs:
            addr = f"methods/{spec.method}/payload"
            origin = (
                addr if spec.source == spec.method else f"methods/{spec.source}/payload"
            )
            new_root = spec.payload_dir / "new"
            new_files = (
                sorted(p for p in new_root.rglob("*") if p.is_file())
                if new_root.is_dir()
                else []
            )
            edits = spec.payload_dir / "edits"
            own_patches = sorted(edits.glob("*.patch")) if edits.is_dir() else []
            if not new_files and not own_patches:
                self.verdict.fail(
                    "payload-empty",
                    f"{addr}: the '{spec.source}' payload carries no new/ files "
                    "and no edits/*.patch",
                )
                continue
            for src in new_files:
                rel = src.relative_to(new_root).as_posix()
                if workdir_git.blob_exists(self.project, self.sha, rel):
                    self.verdict.warn(
                        "payload-new-overwrites",
                        f"{addr}: new/{rel} already exists at the pinned commit "
                        "and is replaced wholesale",
                    )
                self._put(addr, rel, src.read_text(errors="replace"), origin)
            for patch in own_patches:
                missing = [
                    t
                    for t in workdir_git.patch_targets(
                        patch.read_text(errors="replace")
                    )
                    if not workdir_git.blob_exists(self.project, self.sha, t)
                ]
                if missing:
                    self.verdict.fail(
                        "payload-target-missing",
                        f"{addr}: {patch.name} edits files absent from the pinned "
                        f"commit: {', '.join(missing)}",
                    )
                    continue
                patches.append((addr, origin, patch))
            self.verdict.ok(
                "payload-staged",
                f"{addr}: {len(new_files)} new file(s), {len(own_patches)} patch(es) "
                f"from the '{spec.source}' payload",
            )
        if not patches:
            return
        texts, failure = workdir_git.patched_files(
            self.project, self.sha, [patch for _addr, _origin, patch in patches]
        )
        if failure is not None:
            addr = next(a for a, _o, p in patches if p == failure.patch)
            self.verdict.fail(
                "payload-stale",
                f"{addr}: {failure.patch.name} does not apply to the pinned commit "
                f"{self.sha[:8]}: {failure.message[:300]}",
            )
            return
        # The first patch touching a path names it; later ones chain on it.
        by_target: dict[str, tuple[str, str]] = {}
        for addr, origin, patch in patches:
            for target in workdir_git.patch_targets(patch.read_text(errors="replace")):
                by_target.setdefault(target, (addr, origin))
        for path, text in texts.items():
            addr, origin = by_target.get(path, ("methods", "methods"))
            self._put(addr, path, text, origin)

    def bundle_changes(self, bundle: Bundle, session_id: uuid.UUID) -> None:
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
                self._put(addr, change.payload.file, content, addr)
            elif isinstance(change, DataChange):
                try:
                    source = session_file_path(
                        self.project, session_id, change.payload.source
                    )
                except InvalidPathError:
                    source = None
                if source is None or not source.is_file():
                    self.verdict.fail(
                        "data-source-missing",
                        f"{addr}: source '{change.payload.source}' is not a file the "
                        "session wrote (write_session_file first)",
                    )
                    continue
                self._put(
                    addr,
                    change.payload.target,
                    source.read_text(errors="replace"),
                    addr,
                )


def stage_overlay(
    project: Project,
    session_id: uuid.UUID,
    bundle: Bundle,
    knowledge_root: Path | None,
) -> tuple[Overlay, Verdict]:
    """The overlay a bundle needs, staged against the pinned commit, plus
    the findings: what could not be staged and why. Writes nothing.

    Without a checkout there is nothing to stage against, so the result is
    empty with a skip. A registered project reports a non-empty overlay as
    a fail rather than skipping it, so the Runner learns at write time.
    """
    verdict = Verdict(checker=CHECKER)
    if not has_workflow_clone(project):
        verdict.skip("no-model-checkout", "overlay not staged -- no workflow checkout")
        return empty_overlay(""), verdict
    try:
        sha = pin_sha(project)
    except CommandError as e:
        verdict.fail(
            "overlay-git-error", f"the checkout's commit could not be read: {e}"
        )
        return empty_overlay(""), verdict
    if sha is None:
        verdict.skip("no-model-checkout", "overlay not staged -- no workflow checkout")
        return empty_overlay(""), verdict

    stager = _Stager(project, sha)
    try:
        if bundle.methods:
            if knowledge_root is not None and knowledge_available(knowledge_root):
                specs, specs_verdict = method_payload_specs(bundle, knowledge_root)
                stager.verdict.merge(specs_verdict)
                stager.payloads(specs)
            else:
                stager.verdict.skip(
                    "overlay-knowledge-skip",
                    "method payloads not staged -- knowledge base unavailable",
                )
        stager.bundle_changes(bundle, session_id)
    except CommandError as e:
        stager.verdict.fail("overlay-git-error", f"git failed while staging: {e}")
        return empty_overlay(sha), stager.verdict

    overlay = Overlay(sha=sha, files=dict(sorted(stager.files.items())))
    if not overlay.empty and project.path is not None:
        stager.verdict.fail(
            "overlay-registered-project",
            f"{len(overlay.files)} file(s) would be written into a registered "
            "directory, which the app never edits; run this study in a "
            "provisioned project",
        )
    elif not overlay.empty:
        stager.verdict.ok(
            "overlay-staged", f"{len(overlay.files)} file(s) staged against {sha[:8]}"
        )
    return overlay, stager.verdict


def needs_overlay(bundle: Bundle) -> bool:
    """Whether a bundle can carry an overlay at all: it cites a method or
    holds a non-config change. A config-only bundle skips staging."""
    if bundle.methods:
        return True
    return any(
        isinstance(change, (CodeChange, RuleChange, DataChange))
        for _addr, change in fold(bundle)
    )


# ── application ──────────────────────────────────────────────────────────────


def _record_path(project: Project) -> Path:
    return app_dir(project) / OVERLAY_RECORD


def read_applied(project: Project) -> AppliedOverlay | None:
    """The overlay last applied to the project's checkout, None when the
    tree is pristine (or the record is unreadable, logged)."""
    path = _record_path(project)
    if not path.is_file():
        return None
    try:
        raw: dict[str, Any] = json.loads(path.read_text())
        return AppliedOverlay(
            version=int(raw["version"]),
            sha=str(raw["sha"]),
            digest=str(raw["digest"]),
            applied_at=str(raw["applied_at"]),
            files=[AppliedFile(**entry) for entry in raw.get("files") or []],
        )
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning(
            "Overlay record unreadable for project %s", project.id, exc_info=True
        )
        return None


def _write_record(project: Project, applied: AppliedOverlay) -> None:
    _record_path(project).write_text(json.dumps(asdict(applied), indent=2))


def _require_writable(project: Project) -> Path:
    if project.path is not None:
        msg = "overlays are never applied to a registered directory"
        raise OverlayError(msg)
    if not has_workflow_clone(project):
        msg = "workspace not ready"
        raise OverlayError(msg)
    return project_dir(project)


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return _sha256(path.read_bytes())


def _is_pristine(project: Project, sha: str, rel: str) -> bool:
    """Whether the working-tree file equals the pinned blob (or both are absent)."""
    return workdir_git.worktree_blob_sha(project, rel) == workdir_git.blob_sha(
        project, sha, rel
    )


def _guard(
    project: Project,
    workdir: Path,
    previous: AppliedOverlay | None,
    overlay: Overlay,
) -> None:
    """Refuse to overwrite or revert a file edited by hand since the last
    application: its content is neither what was applied, nor pristine,
    nor what the new overlay writes anyway."""
    recorded = {f.path: f for f in previous.files} if previous else {}
    for path in sorted(set(recorded) | set(overlay.files)):
        current = _file_sha256(workdir / path)
        if current is None:
            continue
        applied = recorded.get(path)
        if applied is not None and current == applied.sha256:
            continue
        incoming = overlay.files.get(path)
        if incoming is not None and current == incoming.sha256:
            continue
        pin = overlay.sha or (previous.sha if previous else "")
        if pin and _is_pristine(project, pin, path):
            continue
        msg = (
            f"[FAIL] overlay-tree-modified: '{path}' was edited in the checkout "
            "since it was stitched; carry the edited file as a code change in the "
            "bundle, or reset it, before submitting"
        )
        raise OverlayError(msg)


def _prune_empty_dirs(workdir: Path, path: Path) -> None:
    parent = path.parent
    while parent != workdir and parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()
        parent = parent.parent


def apply_overlay(project: Project, overlay: Overlay) -> AppliedOverlay:
    """Set the checkout to exactly `overlay`: take the previous overlay's
    files off (pinned content back for modified files, added files
    removed), write the new files, and record what is on the tree.

    A file both overlays carry with the same content is left alone, so its
    mtime does not trigger snakemake reruns. Raises `OverlayError` for a
    registered project, a missing checkout, a hand-edited file, or a git
    failure while restoring.
    """
    workdir = _require_writable(project)
    previous = read_applied(project)
    _guard(project, workdir, previous, overlay)

    try:
        if previous is not None:
            for applied in previous.files:
                if applied.path in overlay.files:
                    continue
                target = workdir / applied.path
                if applied.mode == "modified":
                    workdir_git.restore_worktree_file(
                        project, previous.sha, applied.path
                    )
                else:
                    target.unlink(missing_ok=True)
                    _prune_empty_dirs(workdir, target)
    except CommandError as e:
        msg = f"the previous overlay could not be taken off the checkout: {e}"
        raise OverlayError(msg) from e

    written: list[AppliedFile] = []
    for path, file in overlay.files.items():
        target = workdir / path
        if _file_sha256(target) != file.sha256:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(file.content)
        written.append(
            AppliedFile(
                path=path, mode=file.mode, sha256=file.sha256, origin=file.origin
            )
        )

    record = AppliedOverlay(
        version=RECORD_VERSION,
        sha=overlay.sha,
        digest=overlay.digest(),
        applied_at=datetime.now(UTC).isoformat(),
        files=written,
    )
    if overlay.empty:
        _record_path(project).unlink(missing_ok=True)
    else:
        _write_record(project, record)
    return record


def revert_overlay(project: Project) -> None:
    """Take whatever overlay is on the tree off again."""
    previous = read_applied(project)
    if previous is None:
        return
    apply_overlay(project, empty_overlay(previous.sha))


__all__ = [
    "CHECKER",
    "OVERLAY_RECORD",
    "AppliedFile",
    "AppliedOverlay",
    "Overlay",
    "OverlayError",
    "OverlayFile",
    "apply_overlay",
    "empty_overlay",
    "needs_overlay",
    "pin_sha",
    "read_applied",
    "revert_overlay",
    "stage_overlay",
]
