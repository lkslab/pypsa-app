"""Findings: the session's plots-only report, block by block.

The service's markdown grammar (render, parse, splice around user prose),
its refusals, the lazy report row, and the back-channel routes over it.
"""

import json
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserStatus,
)
from pypsa_app.backend.services.agent.errors import SubagentSessionError
from pypsa_app.backend.services.agent.findings import (
    FindingNotFoundError,
    FindingsBlock,
    FindingsError,
    add_block,
    findings_text,
    list_blocks,
    parse_blocks,
    remove_block,
    render_block,
    replace_block,
)
from pypsa_app.backend.services.agent.session_report import (
    FINDINGS_NAME,
    session_report,
)
from pypsa_app.backend.services.figure_bundles import FigureMeta, create_bundle
from pypsa_app.backend.services.projects.workdir import (
    read_report_file,
    write_report_file,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent import mint_turn

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"

FIGURE_JSON = json.dumps(
    {
        "version": 1,
        "option": {"series": [{"type": "bar", "data": [1, 2, 3]}]},
        "datasets": {},
    }
).encode()

FID_A = "a" * 32
FID_B = "b" * 32


# ---------------------------------------------------------------------------
# Pure: render and parse
# ---------------------------------------------------------------------------


def test_render_block_is_the_documented_shape() -> None:
    block = FindingsBlock(
        figure_id=FID_A,
        headline="Storage carries the evening peak",
        gist="Batteries discharge 4 GW each evening.",
        note='Winter week, "DE", 2035 scenario.',
    )
    assert render_block(block) == (
        "### Storage carries the evening peak\n"
        "Batteries discharge 4 GW each evening.\n"
        f'::figure{{id="{FID_A}" title="" subtitle="" '
        "caption=\"Winter week, 'DE', 2035 scenario.\"}"
    )


def test_render_block_omits_the_gist_line_and_writes_an_empty_caption() -> None:
    block = FindingsBlock(figure_id=FID_A, headline="## Wind dominates", gist="  ")
    assert render_block(block) == (
        f'### Wind dominates\n::figure{{id="{FID_A}" title="" subtitle="" caption=""}}'
    )


def test_render_block_keeps_every_field_on_one_line() -> None:
    block = FindingsBlock(
        figure_id=FID_A, headline="A\nB", gist="one\n\ntwo", note="x\ny"
    )
    assert render_block(block) == (
        f'### A B\none two\n::figure{{id="{FID_A}" title="" subtitle="" caption="x y"}}'
    )


def test_parse_blocks_round_trips_a_rendered_block() -> None:
    block = FindingsBlock(
        figure_id=FID_A, headline="Headline", gist="The gist.", note="A note."
    )
    assert parse_blocks(render_block(block)) == [block]


def test_parse_blocks_reads_a_bare_directive_as_a_headline_less_block() -> None:
    text = f'Some prose the user wrote.\n\n::figure{{id="{FID_A}" title=""}}\n'
    assert parse_blocks(text) == [
        FindingsBlock(figure_id=FID_A, headline="", gist="", note=None)
    ]


def test_parse_blocks_ignores_directives_without_a_bundle_id() -> None:
    text = '::figure{id="fig-1"}\n::plot{kind="x"}\n'
    assert parse_blocks(text) == []


def test_parse_blocks_never_reaches_past_a_heading_or_into_a_prior_block() -> None:
    text = "\n".join(
        [
            "## User section",
            "Prose.",
            "### First",
            f'::figure{{id="{FID_A}" title="" subtitle="" caption=""}}',
            "A paragraph the user added under the first chart.",
            f'::figure{{id="{FID_B}" title="" subtitle="" caption="n"}}',
        ]
    )
    blocks = parse_blocks(text)
    assert [b.figure_id for b in blocks] == [FID_A, FID_B]
    assert blocks[0].headline == "First"
    # The second directive has no `### ` of its own: the user's paragraph is
    # not claimed as its gist and the first block's span is not reused.
    assert blocks[1].headline == ""
    assert blocks[1].gist == ""
    assert blocks[1].note == "n"


# ---------------------------------------------------------------------------
# Service over a project
# ---------------------------------------------------------------------------


def _user(db: Session) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", status=UserStatus.ACTIVE)
    db.add(user)
    db.commit()
    return user


def _project(
    db: Session, owner: User, role: ProjectRole = ProjectRole.OWNER
) -> Project:
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=owner.id, role=role))
    db.add(project)
    db.commit()
    return project


def _bundle(project: Project, session: AgentSession, title: str = "Chart") -> str:
    return create_bundle(
        project,
        figure_json=FIGURE_JSON,
        script="",
        meta=FigureMeta(title=title, networks="custom", session_id=session.id),
    )


def _text(db: Session, session: AgentSession) -> str:
    report = session_report(db, session)
    assert report is not None
    return read_report_file(session.project, report.id)


def test_first_add_creates_the_findings_row_and_writes_one_block(
    db: Session,
) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    fid = _bundle(project, session)
    assert findings_text(db, session) == ""
    assert session.report_id is None

    report = add_block(
        db, session, figure_id=fid, headline="Wind leads", gist="12 GW.", note="n"
    )

    assert report.name == FINDINGS_NAME
    assert session.report_id == report.id
    expected = render_block(
        FindingsBlock(figure_id=fid, headline="Wind leads", gist="12 GW.", note="n")
    )
    assert _text(db, session) == expected + "\n"
    assert list_blocks(db, session) == [
        FindingsBlock(figure_id=fid, headline="Wind leads", gist="12 GW.", note="n")
    ]


def test_add_appends_after_user_prose_with_one_blank_line(db: Session) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    a = _bundle(project, session)
    b = _bundle(project, session)
    add_block(db, session, figure_id=a, headline="A", gist="")

    add_block(db, session, figure_id=b, headline="B", gist="g")

    text = _text(db, session)
    assert text.count("\n\n") == 1
    assert [x.figure_id for x in parse_blocks(text)] == [a, b]


def test_add_refuses_a_duplicate_and_an_unknown_figure(db: Session) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    fid = _bundle(project, session)
    add_block(db, session, figure_id=fid, headline="A", gist="")

    with pytest.raises(FindingsError, match="already in Findings"):
        add_block(db, session, figure_id=fid, headline="A again", gist="")
    with pytest.raises(FindingsError, match="not a figure of this project"):
        add_block(db, session, figure_id=FID_B, headline="B", gist="")


def test_replace_swaps_the_chart_and_keeps_words_left_unset(db: Session) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    old = _bundle(project, session)
    new = _bundle(project, session)
    add_block(db, session, figure_id=old, headline="Wind leads", gist="12 GW.")

    replace_block(db, session, old, new_figure_id=new, gist="14 GW.")

    assert list_blocks(db, session) == [
        FindingsBlock(figure_id=new, headline="Wind leads", gist="14 GW.", note=None)
    ]
    assert old not in _text(db, session)


def test_replace_with_the_same_id_changes_only_the_words(db: Session) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    fid = _bundle(project, session)
    add_block(db, session, figure_id=fid, headline="Old", gist="g", note="n")

    replace_block(db, session, fid, headline="New")

    assert list_blocks(db, session) == [
        FindingsBlock(figure_id=fid, headline="New", gist="g", note="n")
    ]


def test_replace_refuses_an_absent_block_and_a_taken_new_id(db: Session) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    a = _bundle(project, session)
    b = _bundle(project, session)
    add_block(db, session, figure_id=a, headline="A", gist="")
    add_block(db, session, figure_id=b, headline="B", gist="")

    with pytest.raises(FindingNotFoundError):
        replace_block(db, session, FID_A, headline="x")
    with pytest.raises(FindingsError, match="already in Findings"):
        replace_block(db, session, a, new_figure_id=b)
    with pytest.raises(FindingsError, match="not a figure"):
        replace_block(db, session, a, new_figure_id=FID_B)


def test_mutations_rewrite_only_the_block_and_keep_user_prose(db: Session) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    a = _bundle(project, session)
    b = _bundle(project, session)
    c = _bundle(project, session)
    add_block(db, session, figure_id=a, headline="A", gist="ga")
    add_block(db, session, figure_id=b, headline="B", gist="gb")
    report = session_report(db, session)
    assert report is not None
    # The user writes around the blocks, the editor's way.
    edited = (
        "Intro the user typed.\n\n"
        + _text(db, session).replace("\n\n", "\n\nA note between the two.\n\n")
        + "\nClosing thoughts.\n"
    )
    write_report_file(project, report.id, edited)

    replace_block(db, session, a, new_figure_id=c, headline="C")
    text = _text(db, session)
    assert text.startswith("Intro the user typed.\n\n### C\nga\n")
    assert "A note between the two." in text
    assert text.endswith("\nClosing thoughts.\n")
    assert [x.figure_id for x in parse_blocks(text)] == [c, b]

    remove_block(db, session, b)
    text = _text(db, session)
    assert "### B" not in text
    assert "\n\n\n" not in text
    assert text.endswith("A note between the two.\n\nClosing thoughts.\n")
    assert [x.figure_id for x in parse_blocks(text)] == [c]


def test_remove_refuses_an_absent_block(db: Session) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    with pytest.raises(FindingNotFoundError):
        remove_block(db, session, FID_A)


def test_every_mutation_moves_the_reports_updated_at(db: Session) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    fid = _bundle(project, session)
    first = add_block(db, session, figure_id=fid, headline="A", gist="")
    stamp = first.updated_at

    second = replace_block(db, session, fid, headline="B")

    assert second.id == first.id
    assert second.updated_at > stamp


def test_a_subagents_child_session_never_gets_findings(db: Session) -> None:
    user = _user(db)
    project = _project(db, user)
    _token, session = mint_turn(db, user, project)
    session.subagent_name = "fixture"
    db.commit()
    fid = _bundle(project, session)

    with pytest.raises(SubagentSessionError):
        add_block(db, session, figure_id=fid, headline="A", gist="")
    assert session_report(db, session) is None


# ---------------------------------------------------------------------------
# The back-channel routes
# ---------------------------------------------------------------------------


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
    )


@pytest.fixture
def agent_client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_get_findings_is_empty_before_the_first_block(
    agent_client: TestClient, db: Session
) -> None:
    user = _user(db)
    project = _project(db, user)
    token, session = mint_turn(db, user, project)

    r = agent_client.get(f"{AGENT_PREFIX}/findings", headers=_auth(token))

    assert r.status_code == 200, r.text
    assert r.json() == {"report_id": None, "name": FINDINGS_NAME, "blocks": []}
    assert session_report(db, session) is None


def test_routes_add_replace_and_remove_a_block(
    agent_client: TestClient, db: Session
) -> None:
    user = _user(db)
    project = _project(db, user)
    token, session = mint_turn(db, user, project)
    a = _bundle(project, session)
    b = _bundle(project, session)

    r = agent_client.post(
        f"{AGENT_PREFIX}/findings/blocks",
        headers=_auth(token),
        json={"figure_id": a, "headline": "Wind leads", "gist": "12 GW."},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    db.refresh(session)
    assert body["report_id"] == str(session.report_id)
    assert body["project_id"] == str(project.id)
    assert body["name"] == FINDINGS_NAME
    assert body["action"] == "added"
    assert body["blocks"] == [
        {"figure_id": a, "headline": "Wind leads", "gist": "12 GW.", "note": None}
    ]

    r = agent_client.put(
        f"{AGENT_PREFIX}/findings/blocks/{a}",
        headers=_auth(token),
        json={"new_figure_id": b, "note": "A note."},
    )
    assert r.status_code == 200, r.text
    assert r.json()["action"] == "replaced"
    assert r.json()["figure_id"] == b
    assert r.json()["blocks"] == [
        {"figure_id": b, "headline": "Wind leads", "gist": "12 GW.", "note": "A note."}
    ]

    r = agent_client.delete(f"{AGENT_PREFIX}/findings/blocks/{b}", headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["action"] == "removed"
    assert r.json()["blocks"] == []
    assert _text(db, session) == ""


def test_routes_refuse_a_duplicate_an_unknown_figure_and_an_absent_block(
    agent_client: TestClient, db: Session
) -> None:
    user = _user(db)
    project = _project(db, user)
    token, session = mint_turn(db, user, project)
    a = _bundle(project, session)
    body = {"figure_id": a, "headline": "A"}
    assert (
        agent_client.post(
            f"{AGENT_PREFIX}/findings/blocks", headers=_auth(token), json=body
        ).status_code
        == 201
    )

    dup = agent_client.post(
        f"{AGENT_PREFIX}/findings/blocks", headers=_auth(token), json=body
    )
    assert dup.status_code == 422
    assert "already in Findings" in dup.json()["detail"]

    unknown = agent_client.post(
        f"{AGENT_PREFIX}/findings/blocks",
        headers=_auth(token),
        json={"figure_id": FID_B, "headline": "B"},
    )
    assert unknown.status_code == 422
    assert "not a figure of this project" in unknown.json()["detail"]

    absent = agent_client.put(
        f"{AGENT_PREFIX}/findings/blocks/{FID_B}",
        headers=_auth(token),
        json={"headline": "x"},
    )
    assert absent.status_code == 404

    malformed = agent_client.post(
        f"{AGENT_PREFIX}/findings/blocks",
        headers=_auth(token),
        json={"figure_id": "fig-1", "headline": "B"},
    )
    assert malformed.status_code == 422


def test_a_viewer_cannot_write_findings(agent_client: TestClient, db: Session) -> None:
    user = _user(db)
    project = _project(db, user, role=ProjectRole.VIEWER)
    token, session = mint_turn(db, user, project)
    fid = _bundle(project, session)

    r = agent_client.post(
        f"{AGENT_PREFIX}/findings/blocks",
        headers=_auth(token),
        json={"figure_id": fid, "headline": "A"},
    )

    assert r.status_code == 403
    assert (
        agent_client.get(f"{AGENT_PREFIX}/findings", headers=_auth(token)).status_code
        == 200
    )
