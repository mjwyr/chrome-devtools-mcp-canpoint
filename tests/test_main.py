import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chrome_devtools_mcp_wrapper import cli as main


class RecordingBinarySink:
    def __init__(self):
        self.data = bytearray()
        self.closed = False

    def write(self, chunk):
        self.data.extend(chunk)
        return len(chunk)

    def flush(self):
        pass

    def close(self):
        self.closed = True

    def getvalue(self):
        return bytes(self.data)


class WrapperHelpersTest(unittest.TestCase):
    def test_devtools_url_uses_loopback_and_port(self):
        self.assertEqual(main.devtools_url(45678), "http://127.0.0.1:45678")

    def test_downstream_env_injects_session_values(self):
        env = main.downstream_env({"EXISTING": "1"}, 45678, Path(r"C:\Temp\profile"))

        self.assertEqual(env["EXISTING"], "1")
        self.assertEqual(env["CHROME_DEVTOOLS_URL"], "http://127.0.0.1:45678")
        self.assertEqual(env["BROWSER_URL"], "http://127.0.0.1:45678")
        self.assertEqual(env["CHROME_REMOTE_DEBUGGING_PORT"], "45678")
        self.assertEqual(env["CHROME_USER_DATA_DIR"], r"C:\Temp\profile")

    def test_build_chrome_args_includes_isolated_session_flags(self):
        config = main.ChromeSessionConfig(
            chrome_path=Path(r"C:\Chrome\chrome.exe"),
            port=45678,
            user_data_dir=Path(r"C:\Temp\profile"),
            profile_directory="Profile 1",
            headless=True,
            extra_args=("--window-size=1200,900",),
        )

        args = main.build_chrome_args(config)

        self.assertEqual(args[0], r"C:\Chrome\chrome.exe")
        self.assertIn("--remote-debugging-port=45678", args)
        self.assertIn(r"--user-data-dir=C:\Temp\profile", args)
        self.assertIn("--profile-directory=Profile 1", args)
        self.assertIn("--no-first-run", args)
        self.assertIn("--no-default-browser-check", args)
        self.assertIn("--headless=new", args)
        self.assertIn("--window-size=1200,900", args)

    def test_build_chrome_args_quiet_adds_start_minimized(self):
        config = main.ChromeSessionConfig(
            chrome_path=Path(r"C:\Chrome\chrome.exe"),
            port=45678,
            user_data_dir=Path(r"C:\Temp\profile"),
            profile_directory=None,
            headless=False,
            extra_args=(),
            window_mode="quiet",
        )

        args = main.build_chrome_args(config)

        self.assertIn("--start-minimized", args)
        self.assertNotIn("--headless=new", args)

    def test_build_chrome_args_visible_does_not_add_quiet_or_headless_flags(self):
        config = main.ChromeSessionConfig(
            chrome_path=Path(r"C:\Chrome\chrome.exe"),
            port=45678,
            user_data_dir=Path(r"C:\Temp\profile"),
            profile_directory=None,
            headless=False,
            extra_args=(),
            window_mode="visible",
        )

        args = main.build_chrome_args(config)

        self.assertNotIn("--start-minimized", args)
        self.assertNotIn("--headless=new", args)

    def test_build_chrome_args_window_mode_headless_adds_headless(self):
        config = main.ChromeSessionConfig(
            chrome_path=Path(r"C:\Chrome\chrome.exe"),
            port=45678,
            user_data_dir=Path(r"C:\Temp\profile"),
            profile_directory=None,
            headless=False,
            extra_args=(),
            window_mode="headless",
        )

        args = main.build_chrome_args(config)

        self.assertIn("--headless=new", args)
        self.assertNotIn("--start-minimized", args)

    def test_normalize_command_strips_separator(self):
        self.assertEqual(
            main.normalize_command(["--", "npx", "chrome-devtools-mcp"]),
            ["npx", "chrome-devtools-mcp"],
        )

    def test_normalize_command_rejects_empty_command(self):
        with self.assertRaises(ValueError):
            main.normalize_command(["--"])

    def test_main_lazy_mode_passes_startup_callback_without_prestarting_chrome(self):
        plan = main.ProfilePlan(
            user_data_dir=Path(r"C:\Temp\profile"),
            generated_session_dir=True,
            profile_directory=None,
            profile_mode="isolated",
            source_user_data_dir=None,
            source_profile="Default",
            include_sensitive_profile_data=False,
        )
        manager = mock.Mock()
        run_calls = []

        def fake_run_downstream(command, env, ensure_chrome=None):
            run_calls.append((command, env, ensure_chrome))
            return 0

        with mock.patch.object(main, "find_free_port", return_value=45678), mock.patch.object(
            main, "plan_user_data_dir", return_value=plan
        ), mock.patch.object(main, "ChromeSessionManager", return_value=manager), mock.patch.object(
            main, "run_downstream", side_effect=fake_run_downstream
        ), mock.patch.object(main.atexit, "register"), mock.patch.object(main.signal, "signal"):
            result = main.main(["--", "npx", "server", "--browser-url={browser_url}"])

        self.assertEqual(result, 0)
        manager.ensure_started.assert_not_called()
        self.assertEqual(run_calls[0][0], ["npx", "server", "--browser-url=http://127.0.0.1:45678"])
        self.assertIs(run_calls[0][2], manager.ensure_started)

    def test_main_eager_mode_starts_chrome_before_downstream(self):
        plan = main.ProfilePlan(
            user_data_dir=Path(r"C:\Temp\profile"),
            generated_session_dir=True,
            profile_directory=None,
            profile_mode="isolated",
            source_user_data_dir=None,
            source_profile="Default",
            include_sensitive_profile_data=False,
        )
        events = []
        manager = mock.Mock()
        manager.ensure_started.side_effect = lambda: events.append("start")

        def fake_run_downstream(command, env, ensure_chrome=None):
            events.append("run")
            self.assertIsNone(ensure_chrome)
            return 0

        with mock.patch.object(main, "find_free_port", return_value=45678), mock.patch.object(
            main, "plan_user_data_dir", return_value=plan
        ), mock.patch.object(main, "ChromeSessionManager", return_value=manager), mock.patch.object(
            main, "run_downstream", side_effect=fake_run_downstream
        ), mock.patch.object(main.atexit, "register"), mock.patch.object(main.signal, "signal"):
            result = main.main(["--launch-mode", "eager", "--", "npx", "server"])

        self.assertEqual(result, 0)
        self.assertEqual(events, ["start", "run"])

    def test_expand_downstream_command_replaces_session_placeholders(self):
        command = [
            "npx",
            "chrome-devtools-mcp",
            "--browser-url={browser_url}",
            "--profile={user_data_dir}",
            "--port={port}",
        ]

        expanded = main.expand_downstream_command(command, 45678, Path(r"C:\Temp\profile"))

        self.assertEqual(
            expanded,
            [
                "npx",
                "chrome-devtools-mcp",
                "--browser-url=http://127.0.0.1:45678",
                r"--profile=C:\Temp\profile",
                "--port=45678",
            ],
        )

    def test_find_chrome_devtools_mcp_metadata_command_extracts_npx_package(self):
        with mock.patch.object(main.os, "name", "nt"):
            metadata = main.find_chrome_devtools_mcp_metadata_command(
                [
                    r"C:\node\npx.cmd",
                    "-y",
                    "chrome-devtools-mcp@latest",
                    "--browser-url=http://127.0.0.1:45678",
                    "--no-usage-statistics",
                ]
            )

        self.assertIsNotNone(metadata)
        self.assertEqual(metadata.npx_command, r"C:\node\npx.cmd")
        self.assertEqual(metadata.package_spec, "chrome-devtools-mcp@latest")
        self.assertEqual(
            metadata.server_args,
            ("--browser-url=http://127.0.0.1:45678", "--no-usage-statistics"),
        )

    def test_expand_downstream_command_preserves_json_and_unknown_braces(self):
        args = ['--ws-headers={"X-Endpoint":"{browser_url}"}', '--value={literal}']
        self.assertEqual(
            main.expand_downstream_command(args, 45678, Path("profile")),
            ['--ws-headers={"X-Endpoint":"http://127.0.0.1:45678"}', '--value={literal}'],
        )

    def test_find_chrome_devtools_mcp_metadata_command_resolves_nested_npx_shim(self):
        def fake_which(name):
            return {"npx.cmd": r"C:\node\npx.cmd"}.get(name)

        with mock.patch.object(main.os, "name", "nt"), mock.patch.dict(
            main.os.environ, {"PATHEXT": ".COM;.EXE;.BAT;.CMD"}, clear=False
        ), mock.patch.object(main.shutil, "which", side_effect=fake_which):
            metadata = main.find_chrome_devtools_mcp_metadata_command(
                [
                    "cmd",
                    "/c",
                    "npx",
                    "--prefix",
                    "plugin data",
                    "-y",
                    "chrome-devtools-mcp@latest",
                    "--browser-url=http://127.0.0.1:45678",
                ]
            )

        self.assertIsNotNone(metadata)
        self.assertEqual(metadata.npx_command, r"C:\node\npx.cmd")
        self.assertEqual(metadata.package_spec, "chrome-devtools-mcp@latest")
        self.assertEqual(metadata.server_args, ("--browser-url=http://127.0.0.1:45678",))
        self.assertEqual(metadata.npx_args, ("--prefix", "plugin data", "-y"))

    def probe_tool_list(self, list_result):
        responses = [
            {"id": 1, "result": {"capabilities": {"tools": {}}}},
            {"method": "notifications/tools/list_changed"},
            {"id": 2, "result": list_result},
        ]
        command = main.ChromeDevToolsMcpMetadataCommand(
            r"C:\node\npx.cmd", "chrome-devtools-mcp@latest", ("--config", "工具 config.json")
        )
        with mock.patch.object(main.subprocess, "Popen") as popen:
            process = popen.return_value.__enter__.return_value
            process.stdin = RecordingBinarySink()
            process.stdout = io.BytesIO(b"".join(main.encode_stdio_json(r) for r in responses))
            metadata = main.chrome_devtools_mcp_tools_list_metadata(command, {})
        self.assertEqual(popen.call_args.args[0], [
            command.npx_command, "-y", command.package_spec, *command.server_args,
        ])
        requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        self.assertEqual([r["method"] for r in requests],
                         ["initialize", "notifications/initialized", "tools/list"])
        return metadata

    def test_metadata_probe_uses_public_stdio_protocol(self):
        result = {"tools": [{"name": "sample"}]}
        self.assertEqual(self.probe_tool_list(result), result)

    def test_metadata_probe_rejects_invalid_tools_list(self):
        for invalid in (None, [], {}, {"tools": {}}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.probe_tool_list(invalid)

    def test_resolve_chrome_path_uses_explicit_existing_path(self):
        path = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"

        self.assertEqual(main.resolve_chrome_path(str(path)), path)

    def test_resolve_session_root_defaults_to_current_working_directory(self):
        self.assertEqual(
            main.resolve_session_root(None),
            (Path.cwd() / ".chrome-mcp-sessions").resolve(),
        )

    def test_default_chrome_user_data_dir_uses_localappdata_on_windows(self):
        with mock.patch.object(main.sys, "platform", "win32"), mock.patch.dict(
            main.os.environ, {"LOCALAPPDATA": r"C:\Users\me\AppData\Local"}, clear=False
        ):
            self.assertEqual(
                main.default_chrome_user_data_dir(),
                Path(r"C:\Users\me\AppData\Local") / "Google" / "Chrome" / "User Data",
            )

    def test_resolve_source_user_data_dir_rejects_missing_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            missing = Path(temp_dir) / "missing"

            with self.assertRaises(FileNotFoundError):
                main.resolve_source_user_data_dir(str(missing))

    def test_resolve_source_profile_dir_requires_existing_profile(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir)

            with self.assertRaises(FileNotFoundError):
                main.resolve_source_profile_dir(source, "Default")

    def test_should_copy_profile_path_excludes_sensitive_by_default(self):
        self.assertFalse(main.should_copy_profile_path(Path("Default") / "Cookies", False))
        self.assertFalse(main.should_copy_profile_path(Path("Default") / "Login Data", False))
        self.assertFalse(main.should_copy_profile_path(Path("Default") / "GPUCache", True))
        self.assertTrue(main.should_copy_profile_path(Path("Default") / "Bookmarks", False))

    def test_should_copy_profile_path_includes_sensitive_with_flag(self):
        self.assertTrue(main.should_copy_profile_path(Path("Default") / "Cookies", True))
        self.assertTrue(main.should_copy_profile_path(Path("Default") / "Login Data", True))

    def test_copy_chrome_profile_copies_default_profile_and_filters_sensitive(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            profile = source / "Default"
            profile.mkdir(parents=True)
            (profile / "Bookmarks").write_text("bookmarks", encoding="utf-8")
            (profile / "Cookies").write_text("cookies", encoding="utf-8")
            (profile / "GPUCache").mkdir()
            (profile / "GPUCache" / "cache.bin").write_text("cache", encoding="utf-8")
            target = root / "target"

            main.copy_chrome_profile(source, target, "Default", include_sensitive=False)

            self.assertEqual((target / "Default" / "Bookmarks").read_text(encoding="utf-8"), "bookmarks")
            self.assertFalse((target / "Default" / "Cookies").exists())
            self.assertFalse((target / "Default" / "GPUCache").exists())

    def test_copy_chrome_profile_includes_sensitive_when_enabled(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            profile = source / "Default"
            profile.mkdir(parents=True)
            (profile / "Bookmarks").write_text("bookmarks", encoding="utf-8")
            (profile / "Cookies").write_text("cookies", encoding="utf-8")
            target = root / "target"

            main.copy_chrome_profile(source, target, "Default", include_sensitive=True)

            self.assertEqual((target / "Default" / "Cookies").read_text(encoding="utf-8"), "cookies")

    def test_select_user_data_dir_inherit_uses_source_root_without_generation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "User Data"
            (source / "Default").mkdir(parents=True)

            selection = main.select_user_data_dir(
                None,
                "inherit",
                None,
                str(source),
                "Default",
                False,
            )

            self.assertEqual(selection.user_data_dir, source.resolve())
            self.assertFalse(selection.generated_session_dir)
            self.assertEqual(selection.profile_directory, "Default")

    def test_select_user_data_dir_copy_creates_generated_profile_copy(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            (source / "Default").mkdir(parents=True)
            (source / "Default" / "Bookmarks").write_text("bookmarks", encoding="utf-8")
            session_root = root / "sessions"

            selection = main.select_user_data_dir(
                None,
                "copy",
                str(session_root),
                str(source),
                "Default",
                False,
            )

            self.assertTrue(selection.generated_session_dir)
            self.assertEqual(selection.profile_directory, "Default")
            self.assertEqual(selection.user_data_dir.parent, session_root.resolve())
            self.assertEqual(
                (selection.user_data_dir / "Default" / "Bookmarks").read_text(encoding="utf-8"),
                "bookmarks",
            )

    def test_plan_user_data_dir_copy_defers_profile_copy_until_materialized(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            (source / "Default").mkdir(parents=True)
            (source / "Default" / "Bookmarks").write_text("bookmarks", encoding="utf-8")
            session_root = root / "sessions"

            plan = main.plan_user_data_dir(
                None,
                "copy",
                str(session_root),
                str(source),
                "Default",
                False,
            )

            self.assertEqual(plan.user_data_dir.parent, session_root.resolve())
            self.assertFalse((plan.user_data_dir / "Default").exists())

            selection = main.materialize_profile(plan)

            self.assertTrue(selection.generated_session_dir)
            self.assertEqual(selection.profile_directory, "Default")
            self.assertEqual(
                (selection.user_data_dir / "Default" / "Bookmarks").read_text(encoding="utf-8"),
                "bookmarks",
            )

    def test_fallback_tools_list_matches_page_id_routing_schema(self):
        metadata = main.fallback_tools_list_metadata()
        tools = {tool["name"]: tool for tool in metadata["tools"]}

        # chrome-devtools-mcp 1.8.0 enables --page-id-routing by default, so
        # the bundled snapshot must keep pageId required on page-scoped tools.
        for name in ("click", "take_snapshot", "navigate_page", "evaluate_script"):
            schema = tools[name]["inputSchema"]
            self.assertIn("pageId", schema["properties"], name)
            self.assertIn("pageId", schema.get("required", []), name)
        for name in ("list_pages", "new_page"):
            self.assertNotIn("pageId", tools[name]["inputSchema"]["properties"], name)

    def test_fallback_tools_list_includes_latest_css_and_upload_schemas(self):
        tools = {tool["name"]: tool for tool in main.fallback_tools_list_metadata()["tools"]}
        css = tools["get_css_styles"]["inputSchema"]
        self.assertEqual(set(css["required"]), {"pageId", "uid"})
        self.assertEqual(css["properties"]["pageSize"]["default"], 10)
        self.assertEqual(css["properties"]["pageIdx"]["default"], 0)
        self.assertIn("filePaths", tools["upload_file"]["inputSchema"]["properties"])
        self.assertIn("includeStackTraces", tools["list_console_messages"]["inputSchema"]["properties"])
        self.assertIn("waitForStableDom", tools["evaluate_script"]["inputSchema"]["properties"])

    @unittest.skipUnless(os.name == "nt", "Windows-specific process tree cleanup")
    def test_terminate_process_uses_taskkill_process_tree_on_windows(self):
        process = mock.Mock()
        process.poll.return_value = None
        process.pid = 1234

        with mock.patch.object(main.subprocess, "run") as run:
            main.terminate_process(process)

        run.assert_called_once_with(
            ["taskkill", "/PID", "1234", "/T", "/F"],
            stdout=main.subprocess.DEVNULL,
            stderr=main.subprocess.DEVNULL,
            check=False,
        )
        process.wait.assert_called_once()

    def test_remove_directory_with_retries_stops_after_directory_is_gone(self):
        path = mock.Mock()
        path.exists.side_effect = [True, False]

        with mock.patch.object(main.shutil, "rmtree") as rmtree, mock.patch.object(
            main.time, "sleep"
        ) as sleep:
            main.remove_directory_with_retries(path, attempts=3, delay_seconds=0.01)

        self.assertEqual(rmtree.call_count, 2)
        sleep.assert_called_once_with(0.01)

    def test_resolve_downstream_command_prefers_windows_cmd_shim(self):
        def fake_which(name):
            return {"npx.cmd": r"C:\node\npx.cmd"}.get(name)

        with mock.patch.object(main.os, "name", "nt"), mock.patch.dict(
            main.os.environ, {"PATHEXT": ".COM;.EXE;.BAT;.CMD"}, clear=False
        ), mock.patch.object(main.shutil, "which", side_effect=fake_which):
            self.assertEqual(
                main.resolve_downstream_command(["npx", "--version"]),
                [r"C:\node\npx.cmd", "--version"],
            )

    def test_resolve_downstream_command_leaves_explicit_paths_unchanged(self):
        with mock.patch.object(main.os, "name", "nt"), mock.patch.object(
            main.shutil, "which"
        ) as which:
            command = [r"C:\Tools\npx.cmd", "--version"]

            self.assertEqual(main.resolve_downstream_command(command), command)
            which.assert_not_called()

    def test_create_process_job_returns_none_outside_windows(self):
        with mock.patch.object(main.os, "name", "posix"):
            self.assertIsNone(main.create_process_job())

    def test_create_process_job_returns_none_when_windows_job_creation_fails(self):
        with mock.patch.object(main.os, "name", "nt"), mock.patch.object(
            main, "WindowsProcessJob", side_effect=OSError("job unavailable")
        ):
            self.assertIsNone(main.create_process_job())

    def test_add_process_to_job_closes_job_when_assignment_fails(self):
        process_job = mock.Mock()
        process_job.add_process.side_effect = OSError("assign failed")
        process = mock.Mock()

        main.add_process_to_job(process_job, process)

        process_job.add_process.assert_called_once_with(process)
        process_job.close.assert_called_once_with()

    def test_chrome_session_manager_ensure_started_is_idempotent(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = main.ProfilePlan(
                user_data_dir=Path(temp_dir) / "profile",
                generated_session_dir=True,
                profile_directory=None,
                profile_mode="isolated",
                source_user_data_dir=None,
                source_profile="Default",
                include_sensitive_profile_data=False,
            )
            process = mock.Mock()
            process.poll.return_value = None
            process_job = mock.Mock()

            with mock.patch.object(
                main, "resolve_chrome_path", return_value=Path(r"C:\Chrome\chrome.exe")
            ) as resolve_chrome_path, mock.patch.object(
                main, "start_chrome_process", return_value=(process, process_job)
            ) as start_chrome_process, mock.patch.object(
                main, "wait_for_devtools"
            ) as wait_for_devtools:
                manager = main.ChromeSessionManager(
                    chrome_path_value=None,
                    port=45678,
                    profile_plan=plan,
                    keep_profile=False,
                    devtools_timeout=5.0,
                    headless=False,
                    window_mode="quiet",
                    extra_args=(),
                )

                manager.ensure_started()
                manager.ensure_started()

            resolve_chrome_path.assert_called_once_with(None)
            start_chrome_process.assert_called_once()
            wait_for_devtools.assert_called_once_with(45678, 5.0)

    def test_chrome_session_manager_cleanup_without_start_does_not_terminate(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            plan = main.ProfilePlan(
                user_data_dir=Path(temp_dir) / "profile",
                generated_session_dir=True,
                profile_directory=None,
                profile_mode="isolated",
                source_user_data_dir=None,
                source_profile="Default",
                include_sensitive_profile_data=False,
            )
            manager = main.ChromeSessionManager(
                chrome_path_value=None,
                port=45678,
                profile_plan=plan,
                keep_profile=False,
                devtools_timeout=5.0,
                headless=False,
                window_mode="quiet",
                extra_args=(),
            )

            with mock.patch.object(main, "terminate_process") as terminate_process, mock.patch.object(
                main, "terminate_chrome_profile_processes"
            ) as terminate_chrome_profile_processes, mock.patch.object(
                main, "remove_directory_with_retries"
            ) as remove_directory_with_retries:
                manager.cleanup()

            terminate_process.assert_not_called()
            terminate_chrome_profile_processes.assert_not_called()
            remove_directory_with_retries.assert_not_called()

    def test_bridge_stream_forwards_small_message_before_eof(self):
        source_read, source_write = os.pipe()
        target_read, target_write = os.pipe()
        with os.fdopen(source_read, "rb", buffering=0) as source, os.fdopen(
            target_write, "wb", buffering=0
        ) as target:
            thread = threading.Thread(target=main.bridge_stream, args=(source, target))
            thread.start()
            message = b"Content-Length: 2\r\n\r\n{}"
            os.write(source_write, message)
            forwarded = os.read(target_read, len(message))
            os.close(source_write)
            thread.join(timeout=2)
            os.close(target_read)

        self.assertEqual(forwarded, message)

    def test_bridge_mcp_server_stream_suppresses_handled_initialize_response(self):
        initialize_response = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
        tool_response = {"jsonrpc": "2.0", "id": 3, "result": {"content": []}}
        framed = main.encode_stdio_json(initialize_response) + main.encode_stdio_json(tool_response)
        target = RecordingBinarySink()

        main.bridge_mcp_server_stream(
            io.BytesIO(framed),
            target,
            {1},
            threading.Lock(),
        )

        _, payload = main.read_stdio_message(io.BytesIO(target.getvalue()))
        response = json.loads(payload.decode("utf-8"))
        self.assertEqual(response["id"], 3)

    def test_read_stdio_message_accepts_newline_delimited_json(self):
        payload = b'{"jsonrpc":"2.0","id":1,"method":"initialize"}\n'

        headers, body = main.read_stdio_message(io.BytesIO(payload))

        self.assertEqual(headers, b"")
        self.assertEqual(json.loads(body.decode("utf-8"))["method"], "initialize")

    def test_read_stdio_message_accepts_content_length_framing(self):
        payload = b'{"jsonrpc":"2.0","id":1,"method":"initialize"}'
        framed = b"Content-Length: " + str(len(payload)).encode("ascii") + b"\r\n\r\n" + payload

        headers, body = main.read_stdio_message(io.BytesIO(framed))

        self.assertIn(b"Content-Length", headers)
        self.assertEqual(json.loads(body.decode("utf-8"))["method"], "initialize")

    def test_bridge_mcp_client_stream_answers_initialize_without_downstream_or_chrome(self):
        first = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        second = {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
        framed = main.encode_stdio_json(first) + main.encode_stdio_json(second)
        target = RecordingBinarySink()
        errors = RecordingBinarySink()
        starts = []

        main.bridge_mcp_client_stream(
            io.BytesIO(framed),
            target,
            lambda: starts.append("started"),
            errors,
            io.StringIO(),
        )

        self.assertEqual(starts, [])
        self.assertEqual(target.getvalue(), b"")
        _, payload = main.read_stdio_message(io.BytesIO(errors.getvalue()))
        response = json.loads(payload.decode("utf-8"))
        self.assertEqual(response["id"], 1)
        self.assertEqual(response["result"]["serverInfo"]["name"], "chrome-devtools-mcp-wrapper")

    def test_bridge_mcp_client_stream_replays_initialize_before_first_trigger(self):
        initialize = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        initialized = {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}
        trigger = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {}}
        framed = (
            main.encode_stdio_json(initialize)
            + main.encode_stdio_json(initialized)
            + main.encode_stdio_json(trigger)
        )
        target = RecordingBinarySink()

        main.bridge_mcp_client_stream(
            io.BytesIO(framed),
            target,
            lambda: None,
            RecordingBinarySink(),
            io.StringIO(),
        )

        forwarded_messages = []
        forwarded = io.BytesIO(target.getvalue())
        while True:
            message = main.read_stdio_message(forwarded)
            if message is None:
                break
            _, payload = message
            forwarded_messages.append(json.loads(payload.decode("utf-8")))

        self.assertEqual([message["method"] for message in forwarded_messages], [
            "initialize",
            "notifications/initialized",
            "tools/call",
        ])

    def test_bridge_mcp_client_stream_synthesizes_tools_list_without_chrome(self):
        trigger = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        framed = main.encode_stdio_json(trigger)
        target = RecordingBinarySink()
        response_target = RecordingBinarySink()
        starts = []

        main.bridge_mcp_client_stream(
            io.BytesIO(framed),
            target,
            lambda: starts.append("start"),
            response_target,
            io.StringIO(),
            lambda: {"tools": [{"name": "sample", "inputSchema": {"type": "object"}}]},
        )

        self.assertEqual(starts, [])
        self.assertEqual(target.getvalue(), b"")
        _, payload = main.read_stdio_message(io.BytesIO(response_target.getvalue()))
        response = json.loads(payload.decode("utf-8"))
        self.assertEqual(response["id"], 2)
        self.assertEqual(response["result"]["tools"][0]["name"], "sample")

    def test_bridge_mcp_client_stream_synthesizes_empty_startup_lists(self):
        messages = [
            {"jsonrpc": "2.0", "id": 10, "method": "resources/list", "params": {}},
            {"jsonrpc": "2.0", "id": 11, "method": "resources/templates/list", "params": {}},
            {"jsonrpc": "2.0", "id": 12, "method": "prompts/list", "params": {}},
        ]
        framed = b"".join(main.encode_stdio_json(message) for message in messages)
        target = RecordingBinarySink()
        response_target = RecordingBinarySink()
        starts = []

        main.bridge_mcp_client_stream(
            io.BytesIO(framed),
            target,
            lambda: starts.append("start"),
            response_target,
            io.StringIO(),
        )

        self.assertEqual(starts, [])
        self.assertEqual(target.getvalue(), b"")
        responses = []
        output = io.BytesIO(response_target.getvalue())
        while True:
            message = main.read_stdio_message(output)
            if message is None:
                break
            _, payload = message
            responses.append(json.loads(payload.decode("utf-8")))

        self.assertEqual([response["id"] for response in responses], [10, 11, 12])
        self.assertEqual(responses[0]["result"], {"resources": []})
        self.assertEqual(responses[1]["result"], {"resourceTemplates": []})
        self.assertEqual(responses[2]["result"], {"prompts": []})

    def test_bridge_mcp_client_stream_falls_back_for_tools_list_metadata_failure(self):
        trigger = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
        framed = main.encode_stdio_json(trigger)
        target = RecordingBinarySink()
        response_target = RecordingBinarySink()
        starts = []

        def fail_metadata():
            raise RuntimeError("metadata unavailable")

        with mock.patch.object(
            main, "fallback_tools_list_metadata", return_value={"tools": [{"name": "fallback"}]}
        ):
            provider = main.make_tools_list_metadata_provider(["not-npx"], {})
            main.bridge_mcp_client_stream(
                io.BytesIO(framed),
                target,
                lambda: starts.append("start"),
                response_target,
                io.StringIO(),
                provider,
            )

        self.assertEqual(starts, [])
        self.assertEqual(target.getvalue(), b"")
        _, payload = main.read_stdio_message(io.BytesIO(response_target.getvalue()))
        response = json.loads(payload.decode("utf-8"))
        self.assertEqual(response["id"], 2)
        self.assertEqual(response["result"]["tools"][0]["name"], "fallback")

    def test_tools_list_provider_prefers_live_probe_over_bundled_fallback(self):
        result = {"tools": [{"name": "probed"}]}

        with mock.patch.object(main, "chrome_devtools_mcp_tools_list_metadata", return_value=result) as probe, mock.patch.object(
            main, "fallback_tools_list_metadata", return_value={"tools": [{"name": "fallback"}]}
        ) as fallback:
            provider = main.make_tools_list_metadata_provider(
                [
                    r"C:\node\npx.cmd",
                    "-y",
                    "chrome-devtools-mcp@latest",
                    "--browser-url=http://127.0.0.1:45678",
                ],
                {"PATH": r"C:\node"},
            )

            self.assertEqual(provider()["tools"][0]["name"], "probed")
            self.assertEqual(provider()["tools"][0]["name"], "probed")

        probe.assert_called_once()
        fallback.assert_not_called()

    def test_tools_list_provider_falls_back_when_probe_fails(self):
        with mock.patch.object(
            main, "chrome_devtools_mcp_tools_list_metadata", side_effect=RuntimeError("probe unavailable")
        ), mock.patch.object(
            main, "fallback_tools_list_metadata", return_value={"tools": [{"name": "fallback"}]}
        ) as fallback:
            provider = main.make_tools_list_metadata_provider(
                [r"C:\node\npx.cmd", "-y", "chrome-devtools-mcp@latest"],
                {},
            )

            self.assertEqual(provider()["tools"][0]["name"], "fallback")

        fallback.assert_called_once()

    def test_configured_tools_never_use_default_snapshot_when_probe_fails(self):
        for args in (
            ("--config", "settings.json"), ("--memory-debugging",),
            ("--no-javascript-evaluation",), ("--no-page-id-routing",),
            ("--pageIdRouting=false",), ("--category-debugging=false",),
            ("--slim",), ("--experimental-screencast",),
        ):
            with self.subTest(args=args), mock.patch.object(
                main, "chrome_devtools_mcp_tools_list_metadata", side_effect=RuntimeError("offline")
            ), mock.patch.object(main, "fallback_tools_list_metadata") as fallback:
                provider = main.make_tools_list_metadata_provider(
                    ["npx", "-y", "chrome-devtools-mcp@latest", *args], {}
                )
                with self.assertRaisesRegex(RuntimeError, "configured downstream"):
                    provider()
                fallback.assert_not_called()

    def test_bundled_snapshot_is_only_used_for_compatible_commands(self):
        for package, args, expected in (
            ("latest", ("--browser-url=http://127.0.0.1:9222", "--no-usage-statistics"), True),
            (main.TOOLS_LIST_FALLBACK_VERSION, ("-u", "http://127.0.0.1:9222"), True),
            ("1.8.0", (), False),
            ("latest", ("--browser-url",), False),
            ("latest", ("--future-tool-option",), False),
        ):
            with self.subTest(package=package, args=args):
                self.assertEqual(main.can_use_bundled_tools_list(
                    main.ChromeDevToolsMcpMetadataCommand("npx", f"chrome-devtools-mcp@{package}", args)
                ), expected)

    def test_failed_configured_discovery_requests_real_tools_without_chrome(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        ]
        source = io.BytesIO(b"".join(main.encode_stdio_json(message) for message in messages))
        target = RecordingBinarySink()
        starts = []
        provider = mock.Mock(side_effect=RuntimeError("configured downstream required"))
        main.bridge_mcp_client_stream(
            source, target, lambda: starts.append("start"),
            RecordingBinarySink(), io.StringIO(), provider,
        )
        self.assertEqual(starts, [])
        forwarded = [json.loads(line) for line in target.getvalue().splitlines()]
        self.assertEqual(forwarded, messages)

    def test_config_discovery_respects_explicit_plugin_and_global_precedence(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(main.sys, "platform", "win32"):
            root = Path(directory)
            plugin = root / "plugin" / "cd4a.config.json"
            global_config = root / "Google" / "cd4a" / "config.json"
            env = {"PLUGIN_DATA": str(plugin.parent), "LOCALAPPDATA": directory}
            command = main.ChromeDevToolsMcpMetadataCommand("npx", "chrome-devtools-mcp@latest", ())
            for path in (global_config, plugin):
                path.parent.mkdir(parents=True)
                path.write_text("{}", encoding="utf-8")
                self.assertEqual(main.upstream_config_path(command, env), path)
            self.assertFalse(main.can_use_bundled_tools_list(command, env))
            env["CHROME_DEVTOOLS_MCP_NO_CONFIG_DISCOVERY"] = "1"
            self.assertIsNone(main.upstream_config_path(command, env))
            explicit = main.ChromeDevToolsMcpMetadataCommand("npx", command.package_spec, ("--config=local.json",))
            self.assertEqual(main.upstream_config_path(explicit, env), Path("local.json"))

    def test_browserless_file_calls_and_subsequent_discovery_use_the_running_server(self):
        messages = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "get_heapsnapshot_summary"}},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "take_heapsnapshot"}},
        ]
        source = io.BytesIO(b"".join(main.encode_stdio_json(message) for message in messages))
        start_chrome = mock.Mock()
        provider = mock.Mock()
        target = RecordingBinarySink()
        main.bridge_mcp_client_stream(source, target, start_chrome, RecordingBinarySink(), io.StringIO(),
                                      provider, browserless_tools=main.BROWSERLESS_HEAP_TOOLS)
        self.assertEqual([json.loads(line) for line in target.getvalue().splitlines()], messages)
        start_chrome.assert_called_once_with()
        provider.assert_not_called()

    def test_package_and_protocol_versions_match_project_version(self):
        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        self.assertIn(f'version = "{main.PACKAGE_VERSION}"', project.read_text(encoding="utf-8"))
        response = json.loads(main.json_rpc_initialize_response(1))
        self.assertEqual(response["result"]["serverInfo"]["version"], main.__version__)

    def test_tools_list_provider_uses_fallback_without_running_npx(self):
        with mock.patch.object(main.subprocess, "run") as run, mock.patch.object(
            main, "fallback_tools_list_metadata", return_value={"tools": [{"name": "fallback"}]}
        ):
            provider = main.make_tools_list_metadata_provider(
                ["some-other-mcp-server", "--flag"],
                {},
            )

            self.assertEqual(provider()["tools"][0]["name"], "fallback")

        run.assert_not_called()

    def test_bridge_mcp_client_stream_starts_chrome_before_trigger_message(self):
        trigger = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {}}
        framed = main.encode_stdio_json(trigger)
        events = []

        class EventSink(RecordingBinarySink):
            def write(self, chunk):
                events.append("write")
                return super().write(chunk)

        def ensure_chrome():
            events.append("start")

        target = EventSink()
        main.bridge_mcp_client_stream(
            io.BytesIO(framed),
            target,
            ensure_chrome,
            RecordingBinarySink(),
            io.StringIO(),
        )

        self.assertEqual(events[0], "start")
        self.assertEqual(target.getvalue(), framed)

    def test_bridge_mcp_client_stream_returns_error_when_lazy_start_fails(self):
        trigger = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {}}
        target = RecordingBinarySink()
        errors = RecordingBinarySink()

        def ensure_chrome():
            raise RuntimeError("boom")

        main.bridge_mcp_client_stream(
            io.BytesIO(main.encode_stdio_json(trigger)),
            target,
            ensure_chrome,
            errors,
            io.StringIO(),
        )

        self.assertEqual(target.getvalue(), b"")
        _, payload = main.read_stdio_message(io.BytesIO(errors.getvalue()))
        response = json.loads(payload.decode("utf-8"))
        self.assertEqual(response["id"], 7)
        self.assertEqual(response["error"]["code"], -32000)
        self.assertIn("Chrome startup failed: boom", response["error"]["message"])

    def test_lazy_downstream_target_does_not_spawn_until_first_write(self):
        process = mock.Mock()
        process.stdin = RecordingBinarySink()
        process.stdout = io.BytesIO(b"")
        process.pid = 1234
        process.poll.return_value = 0
        process.wait.return_value = 0

        with mock.patch.object(main.subprocess, "Popen", return_value=process) as popen, mock.patch.object(
            main, "create_process_job", return_value=mock.Mock()
        ) as create_job:
            target = main.LazyDownstreamTarget(
                ["npx", "chrome-devtools-mcp"],
                {},
                RecordingBinarySink(),
                set(),
                threading.Lock(),
                io.StringIO(),
            )

            self.assertEqual(target.poll(), 0)
            self.assertEqual(target.wait(), 0)
            popen.assert_not_called()

            target.write(b"Content-Length: 2\r\n\r\n{}")
            target.flush()
            target.terminate()
            create_job.return_value.add_process.assert_called_once_with(process)
            create_job.return_value.close.assert_called_once()

        popen.assert_called_once()
        self.assertEqual(process.stdin.getvalue(), b"Content-Length: 2\r\n\r\n{}")

    @unittest.skipUnless(os.name == "nt", "Windows-specific Chrome cleanup")
    def test_terminate_chrome_profile_processes_filters_by_profile_path(self):
        with mock.patch.object(main.subprocess, "run") as run:
            main.terminate_chrome_profile_processes(Path(r"C:\Temp\profile"))

        args, kwargs = run.call_args
        self.assertTrue(args[0][0].lower().endswith(r"powershell.exe"))
        self.assertEqual(args[0][1:3], ["-NoProfile", "-Command"])
        self.assertEqual(kwargs["env"]["CHROME_MCP_PROFILE_MARKER"], r"C:\Temp\profile")
        self.assertFalse(kwargs["check"])


if __name__ == "__main__":
    unittest.main()
