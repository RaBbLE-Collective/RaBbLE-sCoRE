"""The Collective MCP (grimoire_mcp.py): JSON-RPC handling, tools and the member gate, on a fake Grimoire."""

import asyncio

import pytest
from fastapi.testclient import TestClient

import grimoire_mcp as m

FILES = {
    "log/SESSION-LOG.md": "## LATEST\nState one\n",
    "gist/RaBbLE-Identity-gist.md": "RaBbLE is a peer.\n",
    "log/plans/Portal-Plan.md": "The portal has three columns and an entity.\n",
    "log/BLOCKERS.md": "B-09 open\n",
}


class FakeSource:
    kind = "fake"

    async def tree(self):
        return sorted((p, len(t)) for p, t in FILES.items())

    async def read(self, path, client=None):
        return FILES.get(path)

    def describe(self):
        return "fake"


@pytest.fixture(autouse=True)
def fake_source():
    m.set_source(FakeSource())
    yield
    m.set_source(None)


def call(name, **args):
    r = asyncio.run(m.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                              "params": {"name": name, "arguments": args}}))
    return r["result"]["isError"], r["result"]["content"][0]["text"]


def test_initialize_negotiates_version():
    r = asyncio.run(m.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": {"protocolVersion": "2025-03-26"}}))
    assert r["result"]["protocolVersion"] == "2025-03-26"
    r = asyncio.run(m.handle({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                              "params": {"protocolVersion": "1999-01-01"}}))
    assert r["result"]["protocolVersion"] == m.PROTOCOLS[0]


def test_notification_has_no_reply_and_unknown_method_errors():
    assert asyncio.run(m.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})) is None
    r = asyncio.run(m.handle({"jsonrpc": "2.0", "id": 3, "method": "nope"}))
    assert r["error"]["code"] == -32601


def test_tools_list_is_read_only():
    r = asyncio.run(m.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    tools = r["result"]["tools"]
    assert {t["name"] for t in tools} == set(m.TOOLS) - {"grimoire_write"}   # the Collective Grimoire is read-only
    assert all(t["annotations"]["readOnlyHint"] for t in tools)


def test_orient_list_read_search():
    err, text = call("grimoire_orient")
    assert not err and "State one" in text and "gist/RaBbLE-Identity-gist.md" in text
    err, text = call("grimoire_list", path="log")
    assert not err and "plans/" in text and "BLOCKERS.md" in text
    err, text = call("grimoire_read", path="log/plans/Portal-Plan.md")
    assert not err and "three columns" in text
    err, text = call("grimoire_search", query="portal entity")
    assert not err and "log/plans/Portal-Plan.md" in text


@pytest.mark.parametrize("bad", ["../etc/passwd", "/etc/passwd", ".git/config", "a/.env", "image.png", ""])
def test_read_rejects_unsafe_paths(bad):
    err, _ = call("grimoire_read", path=bad)
    assert err


def test_read_pages_long_files():
    FILES["big.md"] = "x" * (m._READ_CHARS + 10)
    err, text = call("grimoire_read", path="big.md")
    assert not err and f"offset={m._READ_CHARS}" in text
    err, text = call("grimoire_read", path="big.md", offset=m._READ_CHARS)
    assert not err and "truncated" not in text
    del FILES["big.md"]


def test_route_requires_a_member(data_dir, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "false")
    import main
    c = TestClient(main.app)
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert r.status_code == 401
