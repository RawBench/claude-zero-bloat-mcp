import os
import sys
import tempfile
import unittest
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class MCPIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_server_exposes_and_calls_vault_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, VAULT_DB_PATH=str(Path(tmp) / "vault.sqlite3"))
            params = StdioServerParameters(
                command=sys.executable, args=["vault_mcp.py"], env=env
            )
            async with (
                stdio_client(params) as (reader, writer),
                ClientSession(reader, writer) as session,
            ):
                await session.initialize()
                tools = await session.list_tools()
                self.assertEqual(
                    {tool.name for tool in tools.tools},
                    {"vault_search", "vault_ingest", "vault_slice", "vault_verify"},
                )
                page = Path(tmp) / "source.html"
                page.write_text("<h1>Proof</h1><p>Exact statement.</p>")
                result = await session.call_tool(
                    "vault_ingest", {"url_or_path": str(page)}
                )
                self.assertFalse(result.isError)
                self.assertIn("source_id", result.content[0].text)


if __name__ == "__main__":
    unittest.main()
