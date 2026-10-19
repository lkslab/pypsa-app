"""The filter AST to SQLAlchemy translator, previously at 0% coverage.

This is the code that turns caller-supplied JSON into SQL predicates, so every
operator and every refusal path gets pinned down here, including the LIKE
escaping whose replace ordering silently changes match semantics if touched.
"""

from typing import Any

import pytest
from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.filters.ast import (
    AndNode,
    InNode,
    NotNode,
    OrNode,
    TextNode,
)
from pypsa_app.backend.filters.sqla import (
    FieldSpec,
    apply_filter_to_query,
    enum_coercer,
    name_to_id,
    resolve_filter_ast,
    to_sqla,
)
from pypsa_app.backend.models import User, UserRole, UserStatus

FIELD_MAP = {
    "username": FieldSpec(User.username, str),
    "role": FieldSpec(User.role, enum_coercer(UserRole)),
}

TEXT_FIELDS = (User.username, User.email)


def sql(expr: ColumnElement[bool]) -> str:
    return str(expr.compile(compile_kwargs={"literal_binds": True}))


def test_in_node_compiles_to_an_in_clause() -> None:
    expr = to_sqla(InNode(field="username", values=["alice", "bob"]), FIELD_MAP)

    assert sql(expr) == "users.username IN ('alice', 'bob')"


def test_in_node_with_no_values_is_unsatisfiable() -> None:
    expr = to_sqla(InNode(field="username", values=[]), FIELD_MAP)

    assert sql(expr) == "false"


def test_in_node_coerces_through_the_field_spec() -> None:
    """The enum coercer is case-insensitive and yields the enum member."""
    expr = to_sqla(InNode(field="role", values=["ADMIN"]), FIELD_MAP)

    assert expr.compare(User.role.in_([UserRole.ADMIN]))


def _none_or_str(s: str) -> str | None:
    return None if s == "none" else s


def test_in_node_with_only_none_becomes_is_null() -> None:
    """The unassigned facet value, an IN list can never match NULL."""
    field_map = {"email": FieldSpec(User.email, _none_or_str)}

    expr = to_sqla(InNode(field="email", values=["none"]), field_map)

    assert sql(expr) == "users.email IS NULL"


def test_in_node_mixing_none_with_values_ors_the_two() -> None:
    field_map = {"email": FieldSpec(User.email, _none_or_str)}

    expr = to_sqla(InNode(field="email", values=["none", "a@b.c"]), field_map)

    assert sql(expr) == "users.email IS NULL OR users.email IN ('a@b.c')"


def test_unknown_field_is_refused() -> None:
    with pytest.raises(UnprocessableError, match="Unknown filter field: 'nope'"):
        to_sqla(InNode(field="nope", values=["x"]), FIELD_MAP)


def test_uncoercible_value_is_refused_with_the_field_named() -> None:
    with pytest.raises(UnprocessableError, match="Invalid value for filter 'role'"):
        to_sqla(InNode(field="role", values=["not-a-role"]), FIELD_MAP)


def test_text_node_ilikes_across_all_text_fields() -> None:
    expr = to_sqla(TextNode(value="solar"), FIELD_MAP, TEXT_FIELDS)
    compiled = sql(expr)

    assert "'%solar%'" in compiled
    assert compiled.count("LIKE") == len(TEXT_FIELDS)
    assert " OR " in compiled


def test_text_node_escapes_like_wildcards() -> None:
    r"""100%_x\y must match literally: \\ first, then \% and \_."""
    expr = to_sqla(TextNode(value="100%_x\\y"), FIELD_MAP, (User.username,))

    assert "'%100\\%\\_x\\\\y%'" in sql(expr)


def test_text_node_without_text_fields_is_refused() -> None:
    with pytest.raises(UnprocessableError, match="text search not supported here"):
        to_sqla(TextNode(value="x"), FIELD_MAP)


def test_empty_and_is_true_and_empty_or_is_false() -> None:
    assert sql(to_sqla(AndNode(children=[]), FIELD_MAP)) == "true"
    assert sql(to_sqla(OrNode(children=[]), FIELD_MAP)) == "false"


def test_and_or_and_not_compose() -> None:
    ast = AndNode(
        children=[
            OrNode(
                children=[
                    InNode(field="username", values=["alice"]),
                    InNode(field="username", values=["bob"]),
                ]
            ),
            NotNode(child=InNode(field="role", values=["admin"])),
        ]
    )

    compiled = sql(to_sqla(ast, FIELD_MAP))

    assert "users.username IN ('alice')" in compiled
    assert "users.username IN ('bob')" in compiled
    assert " OR " in compiled
    assert " AND " in compiled
    assert "NOT" in compiled


def test_a_non_ast_object_is_refused() -> None:
    with pytest.raises(UnprocessableError, match="Unknown AST node type"):
        to_sqla(object(), FIELD_MAP)  # type: ignore[arg-type]


def test_resolve_none_means_unconstrained() -> None:
    ast = resolve_filter_ast(None)

    assert isinstance(ast, AndNode)
    assert ast.children == []


def test_resolve_valid_json() -> None:
    ast = resolve_filter_ast('{"type": "in", "field": "role", "values": ["user"]}')

    assert isinstance(ast, InNode)
    assert ast.values == ["user"]


@pytest.mark.parametrize(
    "filter_q",
    ["not json", '{"type": "wat"}', '{"type": "in"}'],
    ids=["not-json", "unknown-type", "missing-fields"],
)
def test_resolve_malformed_json_is_a_422(filter_q: str) -> None:
    with pytest.raises(UnprocessableError) as raised:
        resolve_filter_ast(filter_q)

    assert raised.value.status_code == 422


def test_apply_filter_translates_filter_errors_to_422() -> None:
    with pytest.raises(UnprocessableError) as raised:
        apply_filter_to_query(
            select(User),
            '{"type": "in", "field": "nope", "values": ["x"]}',
            FIELD_MAP,
        )

    assert raised.value.status_code == 422


@pytest.fixture
def db(app_factory) -> Session:
    app_factory()
    with new_session() as session:
        session.add(
            User(username="alice", role=UserRole.MEMBER, status=UserStatus.ACTIVE)
        )
        session.commit()
        yield session


def test_name_to_id_resolves_and_the_query_selects_the_row(db: Session) -> None:
    coerce = name_to_id(db, User, "username", "user")
    field_map = {"owner": FieldSpec(User.id, coerce)}

    query = apply_filter_to_query(
        select(User),
        '{"type": "in", "field": "owner", "values": ["alice"]}',
        field_map,
    )

    assert [u.username for u in db.scalars(query)] == ["alice"]


def test_name_to_id_unknown_name_is_a_422(db: Session) -> None:
    field_map: dict[str, Any] = {
        "owner": FieldSpec(User.id, name_to_id(db, User, "username", "user"))
    }

    with pytest.raises(UnprocessableError) as raised:
        apply_filter_to_query(
            select(User),
            '{"type": "in", "field": "owner", "values": ["nobody"]}',
            field_map,
        )

    assert raised.value.status_code == 422
    assert "Unknown user: nobody" in raised.value.detail
