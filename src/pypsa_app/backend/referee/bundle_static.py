"""Every static check a bundle passes before it runs, in one call.

The artifact service runs this on every bundle.yaml write and the bundle
gate runs it again at submit, so the model reads the same verdict both
times: the structural check (`check_bundle`), the config surface against
the model checkout plus the staged submission (`check_config_static`, which
folds the cited method cards' entries in), and the frame against the
specs (`check_frame`). Pure over text, roots, the payload config layers and
the staged consumer texts; no app machinery, so staging the submission is
the caller's.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.referee.bundle import Bundle, check_bundle
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.frame import check_frame
from pypsa_app.backend.referee.specs import settled_entries

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from pypsa_app.backend.referee.verdict import Verdict
    from pypsa_app.backend.workflows.profile import WorkflowProfile


def check_bundle_static(  # noqa: PLR0913, PLR0917 a pure check's full input surface
    text: str,
    specs_text: str | None,
    model_root: Path,
    knowledge_root: Path | None,
    workflow_sha: str | None,
    layers: Sequence[Mapping[str, Any]] | None = None,
    consumers: Mapping[str, str] | None = None,
    profile: WorkflowProfile | None = None,
) -> tuple[Bundle | None, Verdict]:
    """The parsed bundle (None when it does not parse) and the merged verdict."""
    bundle, verdict = check_bundle(text)
    if bundle is None:
        return None, verdict
    verdict.merge(
        check_config_static(
            bundle,
            model_root,
            knowledge_root,
            workflow_sha=workflow_sha,
            layers=layers,
            consumers=consumers,
            profile=profile,
        )
    )
    if specs_text is None:
        verdict.skip("frame-skip", "frame not checked -- specs.yaml not written")
    else:
        verdict.merge(check_frame(bundle, settled_entries(specs_text)))
    return bundle, verdict
