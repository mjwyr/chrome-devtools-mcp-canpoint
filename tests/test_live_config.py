"""Exercise watched configuration and offline heap analysis over real MCP stdio."""

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
from chrome_devtools_mcp_wrapper import cli


@unittest.skipUnless(os.environ.get("CHROME_MCP_UPSTREAM_TESTS") == "1", "opt-in npm integration")
class LiveConfigTest(unittest.IsolatedAsyncioTestCase):
    async def test_config_change_updates_tools_and_allows_offline_heap_analysis(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            config = workspace / "config.json"
            config.write_text("{}", encoding="utf-8")
            snapshot = workspace / "fixture.heapsnapshot"
            await asyncio.to_thread(
                subprocess.run,
                ["node", "-e", "require('node:v8').writeHeapSnapshot(process.argv[1])", str(snapshot)],
                cwd=workspace, check=True, timeout=30,
            )
            sessions = workspace / "sessions"
            # A browser launch will fail even on machines with Chrome installed.
            process = await asyncio.create_subprocess_exec(
                sys.executable, str(PROJECT_ROOT / "main.py"),
                "--session-root", str(sessions), "--chrome-path", sys.executable,
                "--devtools-timeout", "2", "--",
                "npx", "-y", f"chrome-devtools-mcp@{cli.TOOLS_LIST_FALLBACK_VERSION}",
                "--browser-url={browser_url}", "--config", str(config), "--watch-config",
                "--filesystem-root", str(workspace), "--no-usage-statistics",
                cwd=workspace, env={**os.environ, "PYTHONPATH": str(PROJECT_ROOT / "src")},
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=1024 * 1024,
            )

            async def send(method, params=None, request_id=None):
                message = {"jsonrpc": "2.0", "method": method}
                if request_id is not None:
                    message["id"] = request_id
                if params is not None:
                    message["params"] = params
                process.stdin.write(cli.encode_stdio_json(message))
                await process.stdin.drain()

            async def receive(key, value):
                while True:
                    line = await asyncio.wait_for(process.stdout.readline(), timeout=60)
                    self.assertTrue(line, "Wrapper closed stdout before the expected MCP message")
                    message = json.loads(line)
                    if message.get(key) == value:
                        self.assertNotIn("error", message)
                        return message

            async def tools(request_id):
                await send("tools/list", {}, request_id)
                reply = await receive("id", request_id)
                return {tool["name"] for tool in reply["result"]["tools"]}

            try:
                await send("initialize", {
                    "protocolVersion": cli.MCP_PROTOCOL_VERSION, "capabilities": {},
                    "clientInfo": {"name": "wrapper-live-config-test", "version": "1"},
                }, 1)
                initialized = await receive("id", 1)
                self.assertTrue(initialized["result"]["capabilities"]["tools"]["listChanged"])
                await send("notifications/initialized")
                self.assertNotIn("get_heapsnapshot_summary", await tools(2))
                self.assertFalse(sessions.exists() and any(sessions.iterdir()))

                config.write_text(json.dumps({"memoryDebugging": True}), encoding="utf-8-sig")
                await receive("method", "notifications/tools/list_changed")
                self.assertIn("get_heapsnapshot_summary", await tools(3))
                await send("tools/call", {
                    "name": "get_heapsnapshot_summary", "arguments": {"filePath": str(snapshot)},
                }, 4)
                reply = (await receive("id", 4))["result"]
                self.assertFalse(reply.get("isError"), reply)
                self.assertTrue(reply["content"][0]["text"])
                self.assertFalse(sessions.exists() and any(sessions.iterdir()))
            finally:
                process.stdin.close()
                try:
                    await asyncio.wait_for(process.wait(), timeout=20)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()
                    raise
            self.assertEqual(process.returncode, 0)
