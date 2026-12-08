import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests.test_main import main


COMMAND = ["npx", "-y", "chrome-devtools-mcp@latest", "--no-usage-statistics"]


class AttachModeTest(unittest.TestCase):
    def configure(self, wrapper_args=(), command=COMMAND):
        args = main.create_parser().parse_args(list(wrapper_args))
        with mock.patch.dict(os.environ, {"CHROME_DEVTOOLS_MCP_NO_CONFIG_DISCOVERY": "1"}):
            return main.configure_attach_command(command, args)

    def test_attach_injects_auto_connect_once(self):
        self.assertEqual(self.configure(), [*COMMAND, "--auto-connect"])
        for option in ("--auto-connect", "--autoConnect", "--browser-url=http://127.0.0.1:9222",
                       "-u", "--ws-endpoint=ws://127.0.0.1:1/devtools/browser/x", "-w"):
            with self.subTest(option=option):
                command = [*COMMAND, option]
                self.assertEqual(self.configure(command=command), command)

    def test_attach_selects_running_instance_by_user_data_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.configure(["--user-data-dir", directory])
        self.assertEqual(result[-2:], ["--auto-connect", f"--user-data-dir={Path(directory).resolve()}"])

    def test_attach_rejects_invalid_user_data_dir_combinations(self):
        with tempfile.TemporaryDirectory() as directory:
            cases = (
                ([str(Path(directory) / "missing")], COMMAND, "does not exist"),
                ([directory], [*COMMAND, "--browser-url=http://127.0.0.1:9222"], "do not combine"),
                ([directory], [*COMMAND, f"--userDataDir={directory}"], "not both"),
            )
            for user_data_dir, command, message in cases:
                with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                    self.configure(["--user-data-dir", *user_data_dir], command)
            # Without the wrapper option, the official MCP may select the instance itself.
            command = [*COMMAND, "--channel=beta", f"--user-data-dir={directory}"]
            self.assertEqual(self.configure(command=command), [*command, "--auto-connect"])

    def test_attach_rejects_launch_only_wrapper_options(self):
        for option in (["--profile-mode", "copy"], ["--headless"], ["--window-mode", "headless"],
                       ["--chrome-arg=--disable-gpu"], ["--keep-profile"], ["--source-profile", "Profile 1"],
                       ["--include-sensitive-profile-data"], ["--source-user-data-dir", "x"]):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "does not launch Chrome"):
                self.configure(option)

    def test_attach_rejects_wrapper_placeholders_and_launch_only_official_options(self):
        with self.assertRaisesRegex(ValueError, "browser_url"):
            self.configure(command=[*COMMAND, "--browser-url={browser_url}"])
        for option in ("--isolated", "--executable-path=chrome.exe", "-e", "--category-pwa"):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "conflicts with attach mode"):
                self.configure(command=[*COMMAND, option])
        with self.assertRaisesRegex(ValueError, "npx chrome-devtools-mcp"):
            self.configure(command=["node", "server.js"])

    def test_attach_reads_official_json_config(self):
        args = main.create_parser().parse_args([])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            command = [*COMMAND, "--config", str(config)]
            for settings, expected in (({"autoConnect": True}, command), ({"autoConnect": False}, [*command, "--auto-connect"])):
                with self.subTest(settings=settings):
                    config.write_text(json.dumps(settings), encoding="utf-8-sig")
                    self.assertEqual(main.configure_attach_command(command, args), expected)
            config.write_text(json.dumps({"isolated": True}))
            with self.assertRaisesRegex(ValueError, "isolated conflicts"):
                main.configure_attach_command(command, args)

    def test_attach_session_never_touches_chrome(self):
        manager = main.AttachSessionManager()
        with mock.patch.object(main, "start_chrome_process") as start, mock.patch.object(
            main, "terminate_chrome_profile_processes"
        ) as terminate, mock.patch.object(main, "remove_directory_with_retries") as remove:
            manager.ensure_started()
            manager.cleanup()
        start.assert_not_called()
        terminate.assert_not_called()
        remove.assert_not_called()

    def test_attach_main_allocates_no_port_or_profile(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(main, "find_free_port") as port, mock.patch.object(
            main, "ChromeSessionManager"
        ) as chrome, mock.patch.object(main, "run_downstream", return_value=0) as run, mock.patch.object(
            main.atexit, "register"
        ), mock.patch.object(main.signal, "signal"), mock.patch.dict(
            os.environ, {"CHROME_DEVTOOLS_MCP_NO_CONFIG_DISCOVERY": "1", "CHROME_DEVTOOLS_URL": ""}
        ):
            self.assertEqual(main.main(["--connection-mode", "attach", "--session-root", directory, "--", *COMMAND]), 0)
            port.assert_not_called()
            chrome.assert_not_called()
            command, env, ensure = run.call_args.args
            self.assertEqual(command, [*COMMAND, "--auto-connect"])
            self.assertEqual(env.get("CHROME_DEVTOOLS_URL"), "")
            self.assertIsInstance(ensure.__self__, main.AttachSessionManager)
            self.assertFalse(list(Path(directory).iterdir()))

    def test_bundled_tools_list_accepts_attach_selectors(self):
        metadata = main.find_chrome_devtools_mcp_metadata_command(
            [*COMMAND, "--auto-connect", "--channel=beta", "--user-data-dir=C:/Chrome"]
        )
        with mock.patch.dict(os.environ, {"CHROME_DEVTOOLS_MCP_NO_CONFIG_DISCOVERY": "1"}):
            self.assertTrue(main.can_use_bundled_tools_list(metadata))


if __name__ == "__main__":
    unittest.main()
