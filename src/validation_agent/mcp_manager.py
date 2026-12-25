"""The single MCP entry point (design doc §5.2, §12 step 8).

Option A (user decision, 2026-12-23): interface first, zero new
dependencies. The transport client is injected through the
``MCPClient`` protocol below — there is no MCP SDK and no
``mcp_client.py`` in this step. A real transport later only has to
implement ``list_tools`` / ``call_tool``; nodes keep talking to
``MCPManager.call_tool`` and nothing else changes.

Rules (§5.2): one lock serializes calls, a per-run call budget
(default 20, driver passes ``settings.mcp_call_budget``), arguments
are validated against the tool's input schema before anything is
sent, and every failure comes back as data —
``{"ok": False, "error": ...}`` — never as an exception, because
the caller is an LLM node that can correct itself from a structured
error but dies on a raised one. Each call is capped at 30s (§6.2)
and logged (tool, args, duration, ok/error).
"""

import logging
import threading
import time
from typing import Any, Protocol

logger = logging.getLogger(__name__)

# §6.2: MCP single-call ceiling. A named default, overridable in
# tests; production gets it from here, not a magic number at the
# call site.
DEFAULT_TIMEOUT_S = 30.0
DEFAULT_CALL_BUDGET = 20


class MCPClient(Protocol):
    """Injected transport interface (duck-typed in tests).

    ``list_tools`` returns tool descriptors as dicts shaped like
    ``{"name": str, "inputSchema": {...JSON Schema...}}``
    (``input_schema`` / ``schema`` keys are also accepted).
    ``call_tool`` returns whatever the tool returned; raising is
    allowed — the manager converts it to a structured error.
    """

    def list_tools(self) -> list[dict]: ...

    def call_tool(self, name: str, args: dict) -> Any: ...


_TYPE_CHECKS = {
    "string": lambda v: isinstance(v, str),
    # bool is a subclass of int in Python; JSON Schema keeps them
    # distinct, so exclude it explicitly.
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float))
    and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "null": lambda v: v is None,
}


def _validate_value(value: Any, schema: dict, path: str) -> str | None:
    """One JSON-Schema-subset check; returns an error string or None.

    Covers what §5.2 asks for — missing required fields and wrong
    types — plus enum and nested object/array shapes so a malformed
    nested argument is also stopped before it is sent. Unknown
    schema keywords are ignored rather than guessed at.
    """
    if not isinstance(schema, dict):
        return None
    expected = schema.get("type")
    if isinstance(expected, str) and expected in _TYPE_CHECKS:
        if not _TYPE_CHECKS[expected](value):
            return (
                f"argument {path!r} must be {expected}, "
                f"got {type(value).__name__}"
            )
    if "enum" in schema and value not in schema["enum"]:
        return f"argument {path!r} must be one of {schema['enum']!r}"
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        for required in schema.get("required") or []:
            if required not in value:
                return f"missing required argument: {required!r}"
        if schema.get("additionalProperties") is False:
            unknown = sorted(set(value) - set(properties))
            if unknown:
                return f"unknown argument(s): {', '.join(unknown)}"
        for key, subschema in properties.items():
            if key in value:
                error = _validate_value(
                    value[key], subschema, f"{path}.{key}" if path else key
                )
                if error:
                    return error
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for index, item in enumerate(value):
            error = _validate_value(item, schema["items"], f"{path}[{index}]")
            if error:
                return error
    return None


def _tool_schema(tool: dict) -> dict:
    for key in ("inputSchema", "input_schema", "schema"):
        schema = tool.get(key)
        if isinstance(schema, dict):
            return schema
    return {}


class MCPManager:
    """Sole MCP caller: lock, budget, schema check, structured errors.

    Constructed without a client (no transport built yet) it still
    answers every call — with a loud structured error, never a fake
    success. The driver refuses to build one from ``input/mcp.json``
    until a transport exists; this no-client path is the belt to
    that suspenders.
    """

    def __init__(
        self,
        client: MCPClient | None = None,
        *,
        call_budget: int = DEFAULT_CALL_BUDGET,
        timeout_s: float = DEFAULT_TIMEOUT_S,
    ):
        self._client = client
        self._lock = threading.Lock()
        self._calls_made = 0
        self._call_budget = call_budget
        self._timeout_s = timeout_s
        self._tools: dict[str, dict] | None = None

    @property
    def calls_made(self) -> int:
        return self._calls_made

    def call_tool(self, name: str, args: dict | None = None) -> dict:
        """Call one MCP tool; always returns a result dict.

        ``{"ok": True, "result": ..., "error": None}`` on success,
        ``{"ok": False, "result": None, "error": "..."}`` on any
        failure — no client, unknown tool, schema violation, over
        budget (exactly ``"mcp budget exceeded"``, §5.2), client
        exception, or timeout. Only calls actually sent count
        against the budget; a rejected argument never left the
        building and is not charged.
        """
        args = dict(args or {})
        started = time.monotonic()
        with self._lock:
            result = self._call_locked(name, args)
        duration = time.monotonic() - started
        log = logger.info if result["ok"] else logger.warning
        log(
            "mcp call tool=%s args=%r duration_s=%.3f ok=%s error=%r",
            name,
            args,
            duration,
            result["ok"],
            result["error"],
        )
        return result

    def _fail(self, error: str) -> dict:
        return {"ok": False, "result": None, "error": error}

    def _call_locked(self, name: str, args: dict) -> dict:
        if self._client is None:
            return self._fail(
                "mcp transport not available: MCPManager was built "
                "without a client (real MCP transport is a later "
                "step; see design §5.2 option A)"
            )
        if self._calls_made >= self._call_budget:
            return self._fail("mcp budget exceeded")

        tools = self._load_tools()
        if isinstance(tools, dict) and tools.get("_error"):
            return self._fail(tools["_error"])
        tool = tools.get(name)
        if tool is None:
            return self._fail(
                f"unknown mcp tool: {name!r} "
                f"(available: {sorted(tools)})"
            )
        error = _validate_value(args, _tool_schema(tool), "")
        if error:
            return self._fail(f"invalid arguments for {name!r}: {error}")

        # Charged before sending: a call that times out or raises
        # still spent the external service's effort.
        self._calls_made += 1
        outcome: dict[str, Any] = {}

        def run() -> None:
            try:
                outcome["result"] = self._client.call_tool(name, args)
            except Exception as exc:  # tool errors are data (§5.2)
                outcome["error"] = f"{type(exc).__name__}: {exc}"

        # The client call runs on a daemon thread so the 30s cap
        # (§6.2) holds even if the transport hangs. On timeout the
        # thread is abandoned (daemon, so it cannot block exit);
        # the manager lock is released and later calls proceed —
        # a hung transport degrades to structured errors, not a
        # hung run.
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(self._timeout_s)
        if worker.is_alive():
            return self._fail(
                f"mcp tool {name!r} timed out after "
                f"{self._timeout_s:g}s"
            )
        if "error" in outcome:
            return self._fail(
                f"mcp tool {name!r} failed: {outcome['error']}"
            )
        return {"ok": True, "result": outcome.get("result"), "error": None}

    def _load_tools(self) -> dict:
        """Tool descriptors by name, fetched once and cached.

        A list_tools failure is returned as ``{"_error": ...}`` so
        the caller turns it into a structured error; it is not
        cached, so a later call may retry a transient failure.
        """
        if self._tools is not None:
            return self._tools
        try:
            listed = self._client.list_tools()
        except Exception as exc:
            return {
                "_error": (
                    f"mcp list_tools failed: "
                    f"{type(exc).__name__}: {exc}"
                )
            }
        tools: dict[str, dict] = {}
        for tool in listed or []:
            if isinstance(tool, dict) and isinstance(tool.get("name"), str):
                tools[tool["name"]] = tool
        self._tools = tools
        return tools
