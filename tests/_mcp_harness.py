"""Talk to the real MCP server in-process, on mcp 1.x or 2.x.

The plugin resolves mcp 2.x, while installs registered by the older `mcp<2`
launch command still resolve 1.x, so the protocol tests run on both. The two
SDK lines connect differently (1.x: `create_connected_server_and_client_session`;
2.x: `mcp.client.Client`), and `Conn` hides that difference.
"""

import asyncio
import importlib.metadata
import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_DIR = REPO_ROOT / "integrations" / "obsidian-mcp-server"


def mcp_major() -> int:
    """The installed mcp major version, or 0 when mcp is not installed
    (the Windows CI job runs without it, and skip conditions call this)."""
    try:
        return int(importlib.metadata.version("mcp").split(".")[0])
    except importlib.metadata.PackageNotFoundError:
        return 0


def load_server():
    pytest.importorskip("mcp")
    if str(SERVER_DIR) not in sys.path:
        sys.path.insert(0, str(SERVER_DIR))
    spec = importlib.util.spec_from_file_location("osb_mcp_server", SERVER_DIR / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Conn:
    def __init__(self, client, major: int):
        self.client = client
        self.major = major

    def capabilities(self) -> dict:
        caps = (
            self.client.server_capabilities
            if self.major >= 2
            else self.client.get_server_capabilities()
        )
        return caps.model_dump() if caps is not None else {}

    async def tools(self) -> list:
        return [tool.name for tool in (await self.client.list_tools()).tools]

    async def call(self, name: str, args: dict) -> str:
        result = await self.client.call_tool(name, args)
        is_error = getattr(result, "is_error", None) or getattr(result, "isError", None)
        assert not is_error, f"{name} returned an MCP error: {result}"
        return result.content[0].text

    async def read(self, uri: str):
        item = (await self.client.read_resource(uri)).contents[0]
        mime = getattr(item, "mime_type", None) or getattr(item, "mimeType", None)
        return item.text, mime

    async def request(self, method: str, params: dict) -> dict:
        """Send a request the SDK has no method for (2.x only)."""
        import mcp.types as t

        class Params(t.RequestParams):
            model_config = {"extra": "allow"}

        class Req(t.Request[Params, str]):
            method: str
            params: Params

        class Raw(t.Result):
            model_config = {"extra": "allow"}

        req = Req(method=method, params=Params(**params))
        result = await self.client.session.send_request(req, Raw, request_read_timeout_seconds=10)
        return result.model_dump()


def run(server_module, client_name: str, body):
    """Connect as `client_name`, run `await body(conn)`, return its result."""
    import mcp.types as t

    info = t.Implementation(name=client_name, version="1")

    async def go():
        if mcp_major() >= 2:
            from mcp.client import Client

            async with Client(server_module.mcp, client_info=info, read_timeout_seconds=10) as c:
                return await body(Conn(c, 2))
        from datetime import timedelta

        from mcp.shared.memory import create_connected_server_and_client_session

        async with create_connected_server_and_client_session(
            server_module.mcp._mcp_server,
            client_info=info,
            read_timeout_seconds=timedelta(seconds=10),
        ) as c:
            return await body(Conn(c, 1))

    return asyncio.run(go())
