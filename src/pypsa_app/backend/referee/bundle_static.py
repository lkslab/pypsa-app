"""Every static check a bundle passes before it runs, in one call.

The artifact service runs this on every bundle.yaml write and the bundle
gate runs it again at submit, so the model reads the same verdict both
times: the structural check (`check_bundle`), the config surface against
the model checkout plus the staged overlay (`check_config_static`, which
folds the cited method cards' entries in), and the frame against the
tracker (`check_frame`). Pure over text, roots and the overlay mapping; no
app machinery, so staging the overlay (git against the checkout) is the
caller's.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.referee.bundle import Bundle, check_bundle
from pypsa_app.backend.referee.config_static import check_config_static
from pypsa_app.backend.referee.frame import check_frame
from pypsa_app.backend.referee.tracker import settled_entries

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from pypsa_app.backend.referee.verdict import Verdict


def check_bundle_static(
    text: str,
    tracker_text: str | None,
    model_root: Path,
    knowledge_root: Path | None,
    workflow_sha: str | None,
    overlay: Mapping[str, str] | None = None,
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
            overlay=overlay,
        )
    )
    if tracker_text is None:
        verdict.skip("frame-skip", "frame not checked -- tracker.yaml not written")
    else:
        verdict.merge(check_frame(bundle, settled_entries(tracker_text)))
    return bundle, verdict
