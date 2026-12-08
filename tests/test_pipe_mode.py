import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests.test_main import main


class PipeModeTest(unittest.TestCase):
    def plan(self, directory, **overrides):
        values = dict(user_data_dir=Path(directory) / "session", generated_session_dir=True,
                      profile_directory=None, profile_mode="isolated", source_user_data_dir=None,
                      source_profile="Default", include_sensitive_profile_data=False)
        values.update(overrides)
        return main.ProfilePlan(**values)

    def test_pipe_prepares_profile_only_on_first_call_and_cleans_it(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = self.plan(directory)
            manager = main.PipeSessionManager(plan, False)
            self.assertFalse(plan.user_data_dir.exists())
            with mock.patch.object(main, "start_chrome_process") as start, mock.patch.object(
                main, "terminate_chrome_profile_processes"
            ) as terminate:
                manager.ensure_started()
                (plan.user_data_dir / "sentinel").write_text("keep during session")
                manager.ensure_started()
                self.assertTrue((plan.user_data_dir / "sentinel").exists())
                manager.cleanup()
                manager.cleanup()
                self.assertFalse(plan.user_data_dir.exists())
                start.assert_not_called()
                terminate.assert_called_once_with(plan.user_data_dir)

    def test_pipe_preserves_kept_and_explicit_profiles(self):
        for generated, keep in ((True, True), (False, False)):
            with self.subTest(generated=generated), tempfile.TemporaryDirectory() as directory:
                plan = self.plan(directory, generated_session_dir=generated)
                manager = main.PipeSessionManager(plan, keep)
                with mock.patch.object(main, "terminate_chrome_profile_processes") as terminate:
                    manager.ensure_started()
                    manager.cleanup()
                    self.assertTrue(plan.user_data_dir.exists())
                    if not generated:
                        terminate.assert_not_called()

    def test_pipe_injects_owned_profile_and_launch_options(self):
        args = main.create_parser().parse_args(["--headless", "--chrome-arg=--disable-gpu"])
        with mock.patch.object(main, "resolve_chrome_path", return_value=Path("chrome.exe")):
            result = main.configure_pipe_command(
                ["npx", "-y", "chrome-devtools-mcp@latest", "--category-pwa"], args,
                self.plan("test", profile_directory="Profile 1"),
            )
        self.assertIn("--headless=true", result)
        self.assertIn("--chrome-arg=--profile-directory=Profile 1", result)
        self.assertIn("--chrome-arg=--disable-gpu", result)
        self.assertFalse(any("browser-url" in arg for arg in result))

    def test_pipe_rejects_conflicting_connection_and_profile_options(self):
        args = main.create_parser().parse_args([])
        for option in ("--browser-url=http://localhost:9222", "--autoConnect", "--ws-endpoint=x",
                       "--userDataDir=other", "--isolated", "--channel=beta"):
            with self.subTest(option=option), self.assertRaisesRegex(ValueError, "conflicts"):
                main.configure_pipe_command(["npx", "chrome-devtools-mcp", option], args, self.plan("test"))

    def test_pipe_rejects_conflicting_json_config(self):
        args = main.create_parser().parse_args([])
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.json"
            config.write_text(json.dumps({"browserUrl": "http://localhost:9222"}))
            with self.assertRaisesRegex(ValueError, "Config option browserUrl"):
                main.configure_pipe_command(["npx", "chrome-devtools-mcp", "--config", str(config)], args, self.plan(directory))

    def test_pipe_checks_auto_discovered_config_and_accepts_powershell_utf8_bom(self):
        args = main.create_parser().parse_args([])
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(
            os.environ, {"PLUGIN_DATA": directory, "CHROME_DEVTOOLS_MCP_NO_CONFIG_DISCOVERY": ""}
        ):
            config = Path(directory) / "cd4a.config.json"
            command = ["npx", "chrome-devtools-mcp@latest"]
            config.write_text(json.dumps({"autoConnect": True}), encoding="utf-8-sig")
            with self.assertRaisesRegex(ValueError, "Config option autoConnect"):
                main.configure_pipe_command(command, args, self.plan(directory))
            config.write_text(json.dumps({"memoryDebugging": True}), encoding="utf-8-sig")
            with mock.patch.object(main, "resolve_chrome_path", side_effect=FileNotFoundError()):
                result = main.configure_pipe_command(command, args, self.plan(directory))
            self.assertIn(f"--user-data-dir={self.plan(directory).user_data_dir}", result)

    def test_pipe_main_does_not_allocate_port_or_start_wrapper_chrome(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(main, "find_free_port") as port, mock.patch.object(
            main, "ChromeSessionManager"
        ) as chrome, mock.patch.object(main, "run_downstream", return_value=0) as run, mock.patch.object(
            main, "resolve_chrome_path", return_value=Path("chrome.exe")
        ), mock.patch.object(main.atexit, "register"), mock.patch.object(main.signal, "signal"):
            self.assertEqual(main.main(["--connection-mode", "pipe", "--session-root", directory,
                                       "--", "npx", "chrome-devtools-mcp@latest", "--category-pwa"]), 0)
            port.assert_not_called()
            chrome.assert_not_called()
            self.assertIsInstance(run.call_args.args[2].__self__, main.PipeSessionManager)
            self.assertFalse(list(Path(directory).iterdir()))
