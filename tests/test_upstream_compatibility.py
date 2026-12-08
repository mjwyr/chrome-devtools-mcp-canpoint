"""Opt-in tests against the official npm package; discovery must not open Chrome.

PowerShell: $env:CHROME_MCP_UPSTREAM_TESTS='1'; python -m unittest tests.test_upstream_compatibility -v
"""

import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from chrome_devtools_mcp_wrapper import cli


@unittest.skipUnless(os.environ.get("CHROME_MCP_UPSTREAM_TESTS") == "1", "opt-in npm integration")
class UpstreamCompatibilityTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "工具 配置.json"
        self.config.write_text("{}", encoding="utf-8")

    def probe(self, *args):
        return cli.chrome_devtools_mcp_tools_list_metadata(
            cli.ChromeDevToolsMcpMetadataCommand(
                cli.resolve_windows_command_shim("npx"),
                f"chrome-devtools-mcp@{cli.TOOLS_LIST_FALLBACK_VERSION}",
                ("--config", str(self.config), "--browser-url=http://127.0.0.1:1", "--no-usage-statistics", *args),
            ),
            os.environ,
            timeout_seconds=60,
        )

    def test_default_snapshot_exactly_matches_official_package(self):
        self.assertEqual(self.probe(), cli.fallback_tools_list_metadata())

    def test_memory_debugging_exposes_heap_analysis(self):
        names = {tool["name"] for tool in self.probe("--memory-debugging")["tools"]}
        self.assertTrue({"query_heapsnapshot_objects", "get_heapsnapshot_summary", "get_heapsnapshot_edges"} <= names)

    def test_disabled_javascript_and_category_are_respected(self):
        names = {tool["name"] for tool in self.probe(
            "--no-javascript-evaluation", "--category-performance=false"
        )["tools"]}
        self.assertNotIn("evaluate_script", names)
        self.assertNotIn("set_logpoints", names)
        self.assertNotIn("performance_start_trace", names)
        self.assertIn("get_css_styles", names)

    def test_legacy_page_routing_is_respected(self):
        tools = {tool["name"]: tool for tool in self.probe("--no-page-id-routing")["tools"]}
        self.assertNotIn("pageId", tools["get_css_styles"]["inputSchema"].get("required", []))

    def test_json_config_and_cli_override_match_discovery(self):
        self.config.write_text(json.dumps({
            "memoryDebugging": True, "javascriptEvaluation": False, "pageIdRouting": False,
        }), encoding="utf-8")
        tools = {tool["name"]: tool for tool in self.probe("--page-id-routing=true")["tools"]}
        self.assertIn("query_heapsnapshot_objects", set(tools))
        self.assertNotIn("evaluate_script", set(tools))
        self.assertIn("pageId", tools["get_css_styles"]["inputSchema"]["required"])

    def test_slim_configuration_is_respected(self):
        tools = self.probe("--slim")["tools"]
        self.assertEqual(len(tools), 3)
        self.assertNotIn("get_css_styles", {tool["name"] for tool in tools})

    def test_optional_network_mocks_and_webauthn_are_discovered(self):
        optional = {"mock_network", "remove_network_mock", "configure_webauthn"}
        default = {tool["name"] for tool in cli.fallback_tools_list_metadata()["tools"]}
        names = {tool["name"] for tool in self.probe("--category-network-mocks", "--category-webauthn")["tools"]}
        self.assertTrue(optional.isdisjoint(default))
        self.assertTrue(optional <= names)


@unittest.skipUnless(os.environ.get("CHROME_MCP_BROWSER_TESTS") == "1", "opt-in Chrome integration")
class WrapperBrowserCompatibilityTest(unittest.TestCase):
    def test_lazy_discovery_then_css_and_screencast_calls_and_cleanup(self):
        self.exercise_browser()

    def test_pipe_pwa_install_launch_state_uninstall_and_cleanup(self):
        from tests.pwa_fixture import pwa_site
        with pwa_site() as url:
            self.exercise_browser(pipe=True, pwa_url=url)

    def exercise_browser(self, pipe=False, pwa_url=None):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            sessions = Path(directory) / "sessions"
            config = Path(directory) / "config.json"
            config.write_text("{}", encoding="utf-8")
            env = dict(os.environ, **{cli.DEBUG_LOG_ENV: str(Path(directory) / "wrapper.log")})
            env["PYTHONPATH"] = str(root / "src") + os.pathsep + env.get("PYTHONPATH", "")
            with (Path(directory) / "stderr.log").open("w", encoding="utf-8") as stderr:
                process = subprocess.Popen(
                    [sys.executable, str(root / "main.py"), "--headless",
                     "--connection-mode", "pipe" if pipe else "port",
                     "--session-root", str(sessions), "--", "npx", "-y",
                     f"chrome-devtools-mcp@{cli.TOOLS_LIST_FALLBACK_VERSION}",
                     "--category-pwa" if pipe else "--browser-url={browser_url}", "--config", str(config),
                     "--no-usage-statistics"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr, env=env,
                )
                replies = queue.Queue()

                def read_replies():
                    for line in process.stdout:
                        replies.put(json.loads(line))
                    replies.put(None)

                reader = threading.Thread(target=read_replies, daemon=True)
                reader.start()

                def request(request_id, method, params):
                    process.stdin.write(cli.encode_stdio_json({
                        "jsonrpc": "2.0", "id": request_id, "method": method, "params": params,
                    }))
                    process.stdin.flush()
                    while True:
                        response = replies.get(timeout=45)
                        if response is None:
                            diagnostics = (Path(directory) / "stderr.log").read_text(encoding="utf-8")
                            self.fail("Wrapper exited before responding: " + diagnostics[-4000:])
                        if response.get("id") == request_id:
                            self.assertNotIn("error", response)
                            return response["result"]

                def call(request_id, name, arguments):
                    result = request(request_id, "tools/call", {"name": name, "arguments": arguments})
                    self.assertFalse(result.get("isError"), result)
                    return "\n".join(c.get("text", "") for c in result["content"])

                installed = False
                try:
                    request(1, "initialize", {
                        "protocolVersion": cli.MCP_PROTOCOL_VERSION, "capabilities": {},
                        "clientInfo": {"name": "wrapper-integration-test", "version": "1"},
                    })
                    process.stdin.write(cli.encode_stdio_json({
                        "jsonrpc": "2.0", "method": "notifications/initialized",
                    }))
                    process.stdin.flush()
                    tools = request(2, "tools/list", {})["tools"]
                    self.assertIn("get_css_styles", {tool["name"] for tool in tools})
                    if pipe:
                        self.assertTrue({"install_pwa", "launch_pwa", "get_os_app_state", "uninstall_pwa"}
                                        <= {tool["name"] for tool in tools})
                    self.assertFalse(sessions.exists() and any(sessions.iterdir()))
                    page = call(3, "new_page", {"url": "data:text/html," + quote(
                        '<html><title>Wrapper CSS test</title><button style="color:rgb(255,0,0)">Inspect CSS</button></html>'
                    )})
                    page_id = int(re.search(r"(?m)^(\d+):.*data:text/html", page).group(1))
                    snapshot = call(4, "take_snapshot", {"pageId": page_id})
                    uid = re.search(r'uid=(\S+) button "Inspect CSS"', snapshot).group(1)
                    styles = call(5, "get_css_styles", {"pageId": page_id, "uid": uid})
                    self.assertIn("color", styles)
                    if not pipe:
                        video = Path(directory) / "recording.mp4"
                        started = call(10, "screencast_start", {"pageId": page_id, "filePath": str(video)})
                        self.assertIn("recording started", started)
                        call(11, "click", {"pageId": page_id, "uid": uid})
                        stopped = call(12, "screencast_stop", {"pageId": page_id})
                        self.assertIn("stopped and saved", stopped)
                        with video.open("rb") as recording:
                            self.assertEqual(recording.read(8)[4:], b"ftyp")
                    if pwa_url:
                        call(6, "install_pwa", {"manifestId": pwa_url, "installUrlOrBundleUrl": pwa_url, "displayMode": "browser"})
                        installed = True
                        self.assertIn("Badge count", call(7, "get_os_app_state", {"manifestId": pwa_url}))
                        self.assertIn("Launched PWA", call(8, "launch_pwa", {"manifestId": pwa_url}))
                        self.assertIn("Uninstalled PWA", call(9, "uninstall_pwa", {"manifestId": pwa_url}))
                        installed = False
                    process.stdin.close()
                    self.assertEqual(process.wait(timeout=30), 0)
                    self.assertFalse(any(sessions.iterdir()))
                finally:
                    if installed and process.poll() is None:
                        call(99, "uninstall_pwa", {"manifestId": pwa_url})
                    if process.poll() is None:
                        cli.terminate_process(process)
                    if not process.stdin.closed:
                        process.stdin.close()
                    reader.join(timeout=5)
                    process.stdout.close()


if __name__ == "__main__":
    unittest.main()
