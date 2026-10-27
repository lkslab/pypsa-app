"""Scripted OpenAI-compatible fake model server, standard library only.

Drives the assistant black-box over HTTP in the integration suite. It reads
the `tools` a request carries only to spot an emulated decision's
`final_result`, and otherwise scripts nine of the tools the agent registers
(`run_shell`, `run_python`, `snakemake`, `clone_workflow`, `run_config`,
`load_skill`, `write_artifact`, `submit_bundle`, `ask_user`), picked from a directive in
the last user message. `!hold <seconds>` streams one text chunk, sleeps, then
streams the rest, so a turn can be cancelled mid-stream. A tool result always
ends a turn in plain text, so exactly one tool call happens per turn. A
`!hold <seconds>` line after the directive pauses that final answer, so a turn
can be held past a tool call.

Runnable standalone (`python tests/helpers/fakellm.py [--port N]`), and as
the `fakellm` service in `compose/compose.fakellm.yaml` (built off
`python:3.14-slim`, no dependencies to install).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

MODEL_ID = "fake-scripted"
DEFAULT_PORT = 8080


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, object]


@dataclass(frozen=True)
class Reply:
    text: str | None
    tool_call: ToolCall | None
    # Seconds a streamed reply waits between its first text chunk and the rest.
    hold: float | None = None
    # Further calls of the same step: a message scripting several `!ask`
    # blocks puts its cards up in one step.
    more_calls: tuple[ToolCall, ...] = ()

    @property
    def tool_calls(self) -> tuple[ToolCall, ...]:
        return (self.tool_call, *self.more_calls) if self.tool_call else ()


def parse_directive(text: str) -> ToolCall | None:
    """Parse the scripted directive grammar out of a message's first line.

    `!shell <command>` -> `run_shell`. `!python` (script on the following
    lines) -> `run_python`. `!dryrun <configfile> [<extra arg> ...]` ->
    `snakemake` with `execute: false`. `!workflow <url>` -> `clone_workflow`.
    `!run <configfile> [<backend>]` -> `run_config`, `backend` left out when
    not given. `!skill <name>` -> `load_skill`. `!artifact <name>` (content on
    the following lines) -> `write_artifact`. `!submit` -> `submit_bundle`.
    `!ask <key> [<kind>] <question>` (options on the following lines) ->
    `ask_user`; a further `!ask` line starts the next card of the same step
    (`parse_directives` returns them all). Anything else is not a directive.
    """
    return next(iter(parse_directives(text)), None)


def parse_directives(text: str) -> list[ToolCall]:
    """Every call a scripted message makes in one step: its directive, plus
    one `ask_user` per further `!ask` block."""
    first_line, _, rest = text.partition("\n")
    if first_line.strip().startswith("!ask "):
        head, *blocks = f"\n{rest}".split("\n!ask ")
        calls = [parse_ask(first_line.strip().removeprefix("!ask "), head)]
        for block in blocks:
            line, _, options = block.partition("\n")
            calls.append(parse_ask(line, options))
        return calls
    call = _parse_one(first_line.strip(), rest)
    return [call] if call is not None else []


def _parse_one(first_line: str, rest: str) -> ToolCall | None:
    """The one call a non-card directive makes, None for prose."""
    if first_line.startswith("!shell "):
        command = first_line.removeprefix("!shell ")
        return ToolCall(name="run_shell", arguments={"command": command})

    if first_line == "!python":
        return ToolCall(name="run_python", arguments={"script": rest})

    if first_line.startswith("!dryrun "):
        configfile, *extra_args = first_line.removeprefix("!dryrun ").split()
        return ToolCall(
            name="snakemake",
            arguments={
                "execute": False,
                "configfile": configfile,
                "extra_args": extra_args,
            },
        )

    if first_line.startswith("!run "):
        configfile, *backend = first_line.removeprefix("!run ").split(maxsplit=1)
        arguments: dict[str, object] = {"configfile": configfile}
        if backend:
            arguments["backend"] = backend[0]
        return ToolCall(name="run_config", arguments=arguments)

    if first_line.startswith("!workflow "):
        url = first_line.removeprefix("!workflow ")
        return ToolCall(name="clone_workflow", arguments={"url": url})

    if first_line.startswith("!skill "):
        skill = first_line.removeprefix("!skill ").strip()
        return ToolCall(name="load_skill", arguments={"skill": skill})

    if first_line.startswith("!artifact "):
        name = first_line.removeprefix("!artifact ").strip()
        return ToolCall(
            name="write_artifact", arguments={"name": name, "content": rest}
        )

    if first_line == "!submit":
        return ToolCall(name="submit_bundle", arguments={})

    if first_line.startswith("!ask "):
        return parse_ask(first_line.removeprefix("!ask "), rest)

    return None


def parse_ask(head: str, rest: str) -> ToolCall:
    """`!ask <key> [<kind>] <question>` with one option per following line,
    `value|label[|detail[|default]]`, -> `ask_user`."""
    key, _, tail = head.strip().partition(" ")
    kind = "single"
    for candidate in ("single", "multi", "number", "confirm", "open"):
        if tail.startswith(candidate + " ") or tail == candidate:
            kind = candidate
            tail = tail.removeprefix(candidate).strip()
            break
    options: list[dict[str, object]] = []
    for line in rest.splitlines():
        if not line.strip():
            continue
        value, label, *more = [f.strip() for f in line.split("|")]
        option: dict[str, object] = {"value": value, "label": label or value}
        if more and more[0]:
            option["detail"] = more[0]
        if len(more) > 1 and more[1] == "default":
            option["default"] = True
        options.append(option)
    return ToolCall(
        name="ask_user",
        arguments={
            "key": key,
            "question": tail or key,
            "kind": kind,
            "options": options,
        },
    )


def parse_hold(text: str) -> float | None:
    """The seconds of a `!hold <seconds>` first line, else None."""
    first_line = text.partition("\n")[0].strip()
    if not first_line.startswith("!hold "):
        return None
    return float(first_line.removeprefix("!hold "))


def _is_decision_output(tool: dict) -> bool:
    function = tool.get("function", {})
    return function.get("name") == "final_result" and "answer" in function.get(
        "parameters", {}
    ).get("properties", {})


def reply_for(messages: list[dict], tools: list[dict] | None = None) -> Reply:
    """Script the next assistant turn from the conversation's last message.

    A request whose `tools` include pydantic-ai's `final_result` output tool
    with an `answer` property (an emulated decision) gets a `final_result`
    call answering `no`, ahead of any directive parsing. Other structured
    outputs, which pydantic-ai names `final_result` too, are not intercepted.

    A trailing tool message is echoed back verbatim as text (the turn's
    final answer once the tool result is in). A trailing user message with a
    directive becomes that tool call, a `!hold <seconds>` one a text reply that
    pauses mid-stream. Anything else gets a flat `ok`.
    """
    if any(_is_decision_output(t) for t in tools or []):
        return Reply(
            text=None,
            tool_call=ToolCall(name="final_result", arguments={"answer": "no"}),
        )

    if not messages:
        return Reply(text="ok", tool_call=None)

    last = messages[-1]

    if last.get("role") == "tool":
        # A `!hold <seconds>` line after the directive pauses the final answer too.
        prompt = next(
            (m for m in reversed(messages) if m.get("role") == "user"), {}
        ).get("content")
        hold = next(
            (
                float(line.removeprefix("!hold "))
                for line in str(prompt or "").splitlines()[1:]
                if line.startswith("!hold ")
            ),
            None,
        )
        return Reply(text=last.get("content"), tool_call=None, hold=hold)

    if last.get("role") == "user":
        content = last.get("content") or ""
        hold = parse_hold(content)
        if hold is not None:
            return Reply(text="held", tool_call=None, hold=hold)
        calls = parse_directives(content)
        if calls:
            return Reply(text=None, tool_call=calls[0], more_calls=tuple(calls[1:]))

    return Reply(text="ok", tool_call=None)


def completion_body(reply: Reply, model: str) -> dict:
    """Render a non-streaming `chat.completion` body for `reply`."""
    message: dict[str, object] = {"role": "assistant", "content": reply.text}
    finish_reason = "stop"

    if reply.tool_call is not None:
        message["content"] = None
        message["tool_calls"] = [
            {
                "id": f"call_{i + 1}",
                "type": "function",
                "function": {
                    "name": call.name,
                    "arguments": json.dumps(call.arguments),
                },
            }
            for i, call in enumerate(reply.tool_calls)
        ]
        finish_reason = "tool_calls"

    return {
        "id": "chatcmpl-fake",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
    }


def completion_chunks(reply: Reply, model: str) -> Iterator[str]:
    """Render `reply` as SSE `data:` lines, ending in `data: [DONE]`."""
    created = int(time.time())
    base = {
        "id": "chatcmpl-fake",
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
    }

    def chunk(delta: dict, finish_reason: str | None = None) -> str:
        payload = {
            **base,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }
        return f"data: {json.dumps(payload)}\n\n"

    yield chunk({"role": "assistant"})

    if reply.tool_call is not None:
        yield chunk(
            {
                "tool_calls": [
                    {
                        "index": i,
                        "id": f"call_{i + 1}",
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments),
                        },
                    }
                    for i, call in enumerate(reply.tool_calls)
                ]
            }
        )
        yield chunk({}, "tool_calls")
    elif reply.hold is not None:
        text = reply.text or ""
        half = len(text) // 2
        yield chunk({"content": text[:half]})
        time.sleep(reply.hold)
        yield chunk({"content": text[half:]})
        yield chunk({}, "stop")
    else:
        yield chunk({"content": reply.text})
        yield chunk({}, "stop")

    yield "data: [DONE]\n\n"


class _Handler(BaseHTTPRequestHandler):
    def _send_json(self, payload: dict, status: int = 200) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json({"status": "ok"})
            return
        if self.path == "/v1/models":
            model_entry = {"id": MODEL_ID, "object": "model", "owned_by": "fakellm"}
            self._send_json({"object": "list", "data": [model_entry]})
            return
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_response(404)
            self.end_headers()
            return

        # A test double should fail loud on a malformed request (missing
        # Content-Length, a body that fails to parse, no `messages`) rather
        # than paper over a wiring bug with a green `ok` turn.
        length = int(self.headers["Content-Length"])
        raw = self.rfile.read(length)
        body = json.loads(raw)
        messages = body["messages"]
        model = body.get("model") or MODEL_ID
        reply = reply_for(messages, body.get("tools"))

        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in completion_chunks(reply, model):
                self.wfile.write(piece.encode("utf-8"))
            return

        self._send_json(completion_body(reply, model))

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        # One line per request to stderr, the behavior scripts driving the
        # compose service key off of.
        sys.stderr.write(f"fakellm: {self.address_string()} - {format % args}\n")


def serve(port: int = DEFAULT_PORT) -> None:
    server = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
    server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    serve(args.port)


if __name__ == "__main__":
    main()
