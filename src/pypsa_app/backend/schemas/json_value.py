"""The JSON value type shared by the study and chart schemas."""

type JsonValue = (
    str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None
)
"""Any JSON value, spelled out because OpenAI refuses the untyped `{}` schema."""
