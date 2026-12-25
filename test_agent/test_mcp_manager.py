# Purpose: §12 step 8 acceptance — MCPManager under a stub client
# (§5.2): lock serialization, call budget, schema validation before
# sending, errors as data never raised, 30s cap mechanism, and the
# no-transport path failing loud instead of faking success.
# Scenarios: success returns result; concurrent calls never overlap
# inside the client; over-budget returns the exact §5.2 error and
# sends nothing; missing/wrong-type args are rejected without the
# client seeing a call; client exception and timeout become
# structured errors; no client is a loud structured error.

import sys
import threading
import time
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "src")
)

from validation_agent.mcp_manager import MCPManager

TOOLS = [
    {
        "name": "get_log",
        "inputSchema": {
            "type": "object",
            "properties": {
                "bench": {"type": "string"},
                "lines": {"type": "integer"},
            },
            "required": ["bench"],
        },
    },
]


class StubClient:
    """Records every call; behaviour knobs per test."""

    def __init__(self, *, delay=0.0, raises=None):
        self.calls = []
        self.delay = delay
        self.raises = raises
        self._active = 0
        self.max_active = 0
        self._guard = threading.Lock()

    def list_tools(self):
        return TOOLS

    def call_tool(self, name, args):
        with self._guard:
            self._active += 1
            self.max_active = max(self.max_active, self._active)
            self.calls.append((name, dict(args)))
        try:
            if self.delay:
                time.sleep(self.delay)
            if self.raises:
                raise self.raises
            return {"log": f"{args['bench']} ok"}
        finally:
            with self._guard:
                self._active -= 1


def test_success_returns_result_and_counts_call():
    stub = StubClient()
    manager = MCPManager(stub)
    result = manager.call_tool("get_log", {"bench": "hil-1", "lines": 50})
    assert result == {
        "ok": True, "result": {"log": "hil-1 ok"}, "error": None,
    }
    assert stub.calls == [("get_log", {"bench": "hil-1", "lines": 50})]
    assert manager.calls_made == 1


def test_lock_serializes_concurrent_calls():
    stub = StubClient(delay=0.05)
    manager = MCPManager(stub)
    threads = [
        threading.Thread(
            target=manager.call_tool,
            args=("get_log", {"bench": f"b{i}"}),
        )
        for i in range(6)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    # Six callers, never two inside the client at once (§5.2 lock),
    # and none lost.
    assert stub.max_active == 1
    assert len(stub.calls) == 6
    assert manager.calls_made == 6


def test_over_budget_returns_exact_error_and_sends_nothing():
    stub = StubClient()
    manager = MCPManager(stub, call_budget=2)
    assert manager.call_tool("get_log", {"bench": "a"})["ok"]
    assert manager.call_tool("get_log", {"bench": "a"})["ok"]
    result = manager.call_tool("get_log", {"bench": "a"})
    assert result["ok"] is False
    assert result["error"] == "mcp budget exceeded"
    assert len(stub.calls) == 2  # third call never sent


def test_schema_validation_rejects_without_calling_client():
    stub = StubClient()
    manager = MCPManager(stub)
    missing = manager.call_tool("get_log", {"lines": 10})
    assert missing["ok"] is False
    assert "bench" in missing["error"]
    wrong_type = manager.call_tool(
        "get_log", {"bench": "hil-1", "lines": "fifty"}
    )
    assert wrong_type["ok"] is False
    assert "lines" in wrong_type["error"]
    # bool is not an integer in JSON Schema, despite Python.
    bool_int = manager.call_tool(
        "get_log", {"bench": "hil-1", "lines": True}
    )
    assert bool_int["ok"] is False
    unknown = manager.call_tool("nope", {})
    assert unknown["ok"] is False
    assert "unknown mcp tool" in unknown["error"]
    assert stub.calls == []  # nothing invalid was ever sent
    assert manager.calls_made == 0  # and nothing was charged


def test_client_exception_becomes_structured_error():
    stub = StubClient(raises=ConnectionError("bench unreachable"))
    manager = MCPManager(stub)
    result = manager.call_tool("get_log", {"bench": "hil-1"})
    assert result["ok"] is False
    assert "ConnectionError" in result["error"]
    assert "bench unreachable" in result["error"]
    assert manager.calls_made == 1  # sent calls count, even failed


def test_timeout_becomes_structured_error():
    stub = StubClient(delay=1.0)
    manager = MCPManager(stub, timeout_s=0.1)
    started = time.monotonic()
    result = manager.call_tool("get_log", {"bench": "hil-1"})
    elapsed = time.monotonic() - started
    assert result["ok"] is False
    assert "timed out" in result["error"]
    assert elapsed < 0.9  # returned at the cap, not after the tool


def test_no_client_fails_loud_never_fake_success():
    manager = MCPManager()  # no transport built yet (option A)
    result = manager.call_tool("get_log", {"bench": "hil-1"})
    assert result["ok"] is False
    assert "transport not available" in result["error"]
    assert manager.calls_made == 0
