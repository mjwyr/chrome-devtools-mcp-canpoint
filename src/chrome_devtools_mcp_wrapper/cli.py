from __future__ import annotations

import argparse
import json
import atexit
import ctypes
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tempfile
import uuid
import urllib.error
import urllib.request
from importlib import resources
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from . import __version__


DEFAULT_CHROME_PATHS = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    Path("/usr/bin/google-chrome"),
    Path("/usr/bin/google-chrome-stable"),
    Path("/usr/bin/chromium"),
    Path("/usr/bin/chromium-browser"),
)
DEFAULT_SESSION_ROOT_NAME = ".chrome-mcp-sessions"
PROFILE_MODES = ("isolated", "inherit", "copy")
WINDOW_MODES = ("quiet", "visible", "headless")
LAUNCH_MODES = ("lazy", "eager")
CONNECTION_MODES = ("port", "pipe", "attach")
# Official option names normalized by normalize_official_option().
ATTACH_ENDPOINT_OPTIONS = frozenset({"browserurl", "wsendpoint", "autoconnect"})
ATTACH_BLOCKED_OPTIONS = frozenset({"isolated", "executablepath", "categorypwa"})
OFFICIAL_SHORT_OPTIONS = {"-u": "browserurl", "-w": "wsendpoint", "-e": "executablepath"}
WRAPPER_PLACEHOLDERS = ("{browser_url}", "{devtools_url}", "{port}", "{user_data_dir}")
MCP_LAZY_TRIGGER_METHODS = frozenset({"tools/call", "resources/read", "prompts/get"})
BROWSERLESS_HEAP_TOOLS = frozenset({
    "analyze_heapsnapshot_contexts", "close_heapsnapshot", "compare_heapsnapshots",
    "get_heapsnapshot_class_nodes", "get_heapsnapshot_details", "get_heapsnapshot_dominators",
    "get_heapsnapshot_duplicate_strings", "get_heapsnapshot_edges", "get_heapsnapshot_object_details",
    "get_heapsnapshot_retainers", "get_heapsnapshot_retaining_paths", "get_heapsnapshot_summary",
    "query_heapsnapshot_objects",
})
CHROME_DEVTOOLS_MCP_PACKAGE_NAME = "chrome-devtools-mcp"
TOOLS_LIST_METADATA_TIMEOUT_SECONDS = 15.0
MCP_PROTOCOL_VERSION = "2025-06-18"
PACKAGE_VERSION = __version__
TOOLS_LIST_FALLBACK_VERSION = "1.13.0"
DEBUG_LOG_ENV = "CHROME_DEVTOOLS_MCP_WRAPPER_LOG"
TOOLS_LIST_FALLBACK_RESOURCE = "_tools_list_fallback.json"
MCP_EMPTY_LIST_RESULTS = {
    "resources/list": {"resources": []},
    "resources/templates/list": {"resourceTemplates": []},
    "prompts/list": {"prompts": []},
}
DEFAULT_SOURCE_PROFILE = "Default"
ALWAYS_EXCLUDED_PROFILE_NAMES = frozenset(
    {
        "BrowserMetrics",
        "Crashpad",
        "CrashpadMetrics-active.pma",
        "GrShaderCache",
        "GPUCache",
        "ShaderCache",
        "Safe Browsing",
        "segmentation_platform",
        "SingletonCookie",
        "SingletonLock",
        "SingletonSocket",
        "lockfile",
    }
)
SENSITIVE_PROFILE_NAMES = frozenset(
    {
        "Cookies",
        "Login Data",
        "Login Data For Account",
        "Network",
        "Sessions",
        "Web Data",
    }
)


@dataclass(frozen=True)
class ChromeSessionConfig:
    chrome_path: Path
    port: int
    user_data_dir: Path
    profile_directory: str | None
    headless: bool
    extra_args: tuple[str, ...]
    window_mode: str = "visible"


@dataclass(frozen=True)
class ProfileSelection:
    user_data_dir: Path
    generated_session_dir: bool
    profile_directory: str | None


@dataclass(frozen=True)
class ProfilePlan:
    user_data_dir: Path
    generated_session_dir: bool
    profile_directory: str | None
    profile_mode: str
    source_user_data_dir: Path | None
    source_profile: str
    include_sensitive_profile_data: bool


@dataclass(frozen=True)
class ChromeDevToolsMcpMetadataCommand:
    npx_command: str
    package_spec: str
    server_args: tuple[str, ...]
    npx_args: tuple[str, ...] = ()

    def supports_since(self, major: int, minor: int, *, assume_unknown: bool = False) -> bool:
        _, _, version = self.package_spec.partition("@")
        if version in {"", "latest"}:
            return True
        parts = version.lstrip("^~").removeprefix("v").split(".")
        if len(parts) < 2 or not all(part.isdigit() for part in parts[:2]):
            return assume_unknown
        if (int(parts[0]), int(parts[1])) >= (major, minor):
            return True
        # A caret range with an older lower bound can install a newer minor.
        return assume_unknown and version.startswith("^")


def upstream_config_path(command: ChromeDevToolsMcpMetadataCommand, env: Mapping[str, str]) -> Path | None:
    args = iter(command.server_args)
    for arg in args:
        option, separator, value = arg.partition("=")
        if option == "--config":
            config_path = value if separator else next(args, "")
            if config_path and (separator or not config_path.startswith("-")):
                return Path(config_path)
    if env.get("CHROME_DEVTOOLS_MCP_NO_CONFIG_DISCOVERY") or not command.supports_since(1, 11, assume_unknown=True):
        return None

    # Mirror the official ConfigLocator precedence. A config may enable its
    # own watcher, so discovery for a configured server must use that session.
    candidates = []
    if env.get("PLUGIN_DATA"):
        candidates.append(Path(env["PLUGIN_DATA"]) / "cd4a.config.json")
    if sys.platform == "win32" and env.get("LOCALAPPDATA"):
        global_dir = Path(env["LOCALAPPDATA"]) / "Google"
    elif sys.platform != "win32" and Path(env.get("XDG_CONFIG_HOME", "")).is_absolute():
        global_dir = Path(env["XDG_CONFIG_HOME"])
    else:
        home_dir = env.get("USERPROFILE" if sys.platform == "win32" else "HOME")
        global_dir = (Path(home_dir) if home_dir else Path.home()) / ".config"
    candidates.append(global_dir / "cd4a" / "config.json")
    return next((path for path in candidates if path.is_file()), None)


def find_free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def devtools_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def build_chrome_args(config: ChromeSessionConfig) -> list[str]:
    args = [
        str(config.chrome_path),
        f"--remote-debugging-port={config.port}",
        f"--user-data-dir={config.user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-sync",
    ]
    if config.profile_directory:
        args.append(f"--profile-directory={config.profile_directory}")
    if config.headless or config.window_mode == "headless":
        args.append("--headless=new")
    elif config.window_mode == "quiet":
        args.append("--start-minimized")
    args.extend(config.extra_args)
    return args


def build_chrome_startupinfo(window_mode: str):
    if os.name != "nt" or window_mode != "quiet":
        return None
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 7
    return startupinfo


def downstream_env(base_env: Mapping[str, str], port: int, user_data_dir: Path) -> dict[str, str]:
    env = dict(base_env)
    url = devtools_url(port)
    env.update(
        {
            "CHROME_DEVTOOLS_URL": url,
            "CHROME_REMOTE_DEBUGGING_PORT": str(port),
            "CHROME_USER_DATA_DIR": str(user_data_dir),
            "BROWSER_URL": url,
        }
    )
    return env


def expand_downstream_command(
    command: Sequence[str], port: int, user_data_dir: Path
) -> list[str]:
    replacements = {
        "browser_url": devtools_url(port),
        "devtools_url": devtools_url(port),
        "port": str(port),
        "user_data_dir": str(user_data_dir),
    }
    # Only expand our placeholders: downstream options can contain literal JSON
    # (for example --ws-headers) whose braces must reach the official CLI intact.
    expanded = []
    for arg in command:
        for name, value in replacements.items():
            arg = arg.replace("{" + name + "}", value)
        expanded.append(arg)
    return expanded


def is_npx_executable(value: str) -> bool:
    return Path(value).name.lower() in {"npx", "npx.cmd", "npx.exe", "npx.ps1"}


def is_chrome_devtools_mcp_package_spec(value: str) -> bool:
    return value == CHROME_DEVTOOLS_MCP_PACKAGE_NAME or value.startswith(
        f"{CHROME_DEVTOOLS_MCP_PACKAGE_NAME}@"
    )


def resolve_windows_command_shim(executable: str) -> str:
    if os.name != "nt":
        return executable
    if any(separator in executable for separator in ("/", "\\")) or Path(executable).suffix:
        return executable

    pathext = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";")
    preferred_extensions = (".exe", ".cmd", ".bat", ".com")
    extensions = sorted(
        {extension.lower() for extension in pathext if extension},
        key=lambda extension: preferred_extensions.index(extension)
        if extension in preferred_extensions
        else len(preferred_extensions),
    )
    for extension in extensions:
        candidate = shutil.which(f"{executable}{extension}")
        if candidate:
            return candidate

    return executable


def find_chrome_devtools_mcp_metadata_command(
    command: Sequence[str],
) -> ChromeDevToolsMcpMetadataCommand | None:
    for index, value in enumerate(command):
        if not is_npx_executable(value):
            continue
        for package_index in range(index + 1, len(command)):
            package_spec = command[package_index]
            if is_chrome_devtools_mcp_package_spec(package_spec):
                return ChromeDevToolsMcpMetadataCommand(
                    npx_command=resolve_windows_command_shim(value),
                    package_spec=package_spec,
                    server_args=tuple(command[package_index + 1 :]),
                    npx_args=tuple(command[index + 1 : package_index]),
                )
    return None


def chrome_devtools_mcp_tools_list_metadata(
    metadata_command: ChromeDevToolsMcpMetadataCommand,
    env: Mapping[str, str],
    timeout_seconds: float = TOOLS_LIST_METADATA_TIMEOUT_SECONDS,
) -> dict:
    """Ask the installed server over MCP, using only its public stdio interface."""
    npx_args = list(metadata_command.npx_args)
    if not any(arg in {"-y", "--yes", "--no-yes"} for arg in npx_args):
        npx_args.insert(0, "-y")
    command = [
        metadata_command.npx_command, *npx_args, metadata_command.package_spec,
        *metadata_command.server_args,
    ]
    probe_env = {
        **env, "CHROME_DEVTOOLS_MCP_NO_UPDATE_CHECKS": "1",
        "CHROME_DEVTOOLS_MCP_NO_USAGE_STATISTICS": "1",
    }
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
        env=probe_env, start_new_session=os.name != "nt",
    ) as process:
        assert process.stdin is not None and process.stdout is not None

        def stop_probe():
            if os.name == "nt":
                terminate_process(process)
            else:
                # npx starts Node as a child. Both can hold the stdio pipes open.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        def send(message):
            process.stdin.write(encode_stdio_json({"jsonrpc": "2.0", **message}))
            process.stdin.flush()

        def request(request_id, method, params):
            send({"id": request_id, "method": method, "params": params})
            for line in process.stdout:
                reply = json.loads(line)
                if not isinstance(reply, dict):
                    raise ValueError("Invalid JSON-RPC metadata response")
                if reply.get("id") == request_id and "method" not in reply:
                    if "error" in reply:
                        raise RuntimeError(f"{method}: {reply['error']}")
                    return reply["result"]
            end = errors.seek(0, os.SEEK_END)
            errors.seek(max(0, end - 2048))
            detail = errors.read().decode("utf-8", errors="replace").strip()
            raise RuntimeError(detail or f"Metadata probe closed before replying to {method}")

        timer = threading.Timer(timeout_seconds, stop_probe)
        timer.start()
        try:
            request(1, "initialize", {
                "protocolVersion": MCP_PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "chrome-devtools-mcp-wrapper", "version": PACKAGE_VERSION},
            })
            send({"method": "notifications/initialized"})
            result = request(2, "tools/list", {})
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise ValueError("metadata probe did not return a tools list")
            return result
        finally:
            timer.cancel()
            timer.join()
            try:
                process.stdin.close()
                process.wait(timeout=1)
            except (OSError, subprocess.TimeoutExpired):
                stop_probe()


def fallback_tools_list_metadata() -> dict:
    resource = resources.files(__package__).joinpath(TOOLS_LIST_FALLBACK_RESOURCE)
    return json.loads(resource.read_text(encoding="utf-8"))


def can_use_bundled_tools_list(
    metadata_command: ChromeDevToolsMcpMetadataCommand, env: Mapping[str, str] = os.environ
) -> bool:
    """Use the default snapshot only for known versions and schema-neutral flags."""
    if metadata_command.package_spec not in {
        CHROME_DEVTOOLS_MCP_PACKAGE_NAME,
        f"{CHROME_DEVTOOLS_MCP_PACKAGE_NAME}@latest",
        f"{CHROME_DEVTOOLS_MCP_PACKAGE_NAME}@{TOOLS_LIST_FALLBACK_VERSION}",
    } or upstream_config_path(metadata_command, env) is not None:
        return False
    # Be conservative about new options: --config, categories, memory debugging,
    # page routing, slim, etc. must be resolved by the actual downstream server.
    # Connection selectors (attach mode) do not change the tool schema.
    value_options = {
        "--browser-url", "--browserUrl", "-u", "--log-file", "--logFile",
        "--user-data-dir", "--userDataDir", "--channel",
    }
    boolean_options = {
        "--usage-statistics", "--usageStatistics",
        "--no-usage-statistics", "--no-usageStatistics",
        "--performance-crux", "--performanceCrux",
        "--no-performance-crux", "--no-performanceCrux",
        "--auto-connect", "--autoConnect",
    }
    args = iter(metadata_command.server_args)
    for arg in args:
        option, separator, _ = arg.partition("=")
        if option in value_options:
            if not separator and next(args, None) is None:
                return False
        elif option not in boolean_options:
            return False
    return True


def make_tools_list_metadata_provider(command: Sequence[str], env: Mapping[str, str], log_target=None):
    cached_result: dict | None = None
    metadata_command = find_chrome_devtools_mcp_metadata_command(command)

    def provider() -> dict:
        nonlocal cached_result
        if cached_result is not None:
            return cached_result
        # Probe the actual downstream chrome-devtools-mcp package so the schema
        # always matches the installed version (for example 1.8.0 made pageId
        # required on page-scoped tools). Fall back to the bundled snapshot
        # when the downstream is not an npx chrome-devtools-mcp command or the
        # probe cannot run.
        if metadata_command is not None:
            try:
                cached_result = chrome_devtools_mcp_tools_list_metadata(metadata_command, env)
                if log_target is not None:
                    print("tools/list resolved from live chrome-devtools-mcp probe", file=log_target)
                return cached_result
            except Exception as exc:
                if not can_use_bundled_tools_list(metadata_command, env):
                    # Let the bridge request tools/list from the real server.
                    # A default snapshot would silently ignore configured tools.
                    raise RuntimeError("tools/list requires the configured downstream server") from exc
                if log_target is not None:
                    print(f"tools/list probe failed, using bundled snapshot: {exc}", file=log_target)
        cached_result = fallback_tools_list_metadata()
        return cached_result

    return provider


def encode_stdio_json(message: Mapping[str, object]) -> bytes:
    payload = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return payload + b"\n"


def read_stdio_message(source) -> tuple[bytes, bytes] | None:
    first_line = source.readline()
    if first_line == b"":
        return None

    name, separator, value = first_line.partition(b":")
    if separator and name.lower() == b"content-length":
        header_chunks = [first_line]
        content_length = int(value.strip())

        while True:
            line = source.readline()
            if line == b"":
                raise EOFError("Incomplete MCP stdio header.")
            header_chunks.append(line)
            if line in (b"\r\n", b"\n"):
                break
            name, separator, value = line.partition(b":")
            if separator and name.lower() == b"content-length":
                content_length = int(value.strip())

        payload = source.read(content_length)
        if len(payload) != content_length:
            raise EOFError("Incomplete MCP stdio payload.")
        return b"".join(header_chunks), payload

    stripped = first_line.strip()
    if not stripped:
        return read_stdio_message(source)
    return b"", stripped + b"\n"


def decode_json_rpc_payload(payload: bytes) -> dict | None:
    try:
        message = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(message, dict):
        return message
    return None


def json_rpc_startup_error(request_id: object, exc: Exception) -> bytes:
    return encode_stdio_json(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {
                "code": -32000,
                "message": f"Chrome startup failed: {exc}",
            },
        }
    )


def json_rpc_result_response(request_id: object, result: Mapping[str, object]) -> bytes:
    return encode_stdio_json({"jsonrpc": "2.0", "id": request_id, "result": dict(result)})


def json_rpc_initialize_response(request_id: object) -> bytes:
    return json_rpc_result_response(
        request_id,
        {
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {
                "tools": {"listChanged": True},
                "logging": {},
            },
            "serverInfo": {
                "name": "chrome-devtools-mcp-wrapper",
                "version": PACKAGE_VERSION,
            },
        },
    )


def resolve_session_root(value: str | None) -> Path:
    if value:
        return Path(value).resolve()
    return (Path.cwd() / DEFAULT_SESSION_ROOT_NAME).resolve()


def default_chrome_user_data_dir() -> Path:
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / "Google" / "Chrome" / "User Data"
        return Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "User Data"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Google" / "Chrome"
    return Path.home() / ".config" / "google-chrome"


def resolve_source_user_data_dir_path(value: str | None) -> Path:
    source_user_data_dir = Path(value).expanduser() if value else default_chrome_user_data_dir()
    return source_user_data_dir.resolve()


def resolve_source_user_data_dir(value: str | None) -> Path:
    source_user_data_dir = resolve_source_user_data_dir_path(value)
    if not source_user_data_dir.exists():
        raise FileNotFoundError(
            f"Chrome user data directory not found: {source_user_data_dir}"
        )
    if not source_user_data_dir.is_dir():
        raise NotADirectoryError(
            f"Chrome user data path is not a directory: {source_user_data_dir}"
        )
    return source_user_data_dir


def resolve_source_profile_dir(source_user_data_dir: Path, profile_name: str) -> Path:
    source_profile_dir = (source_user_data_dir / profile_name).resolve()
    if not source_profile_dir.exists():
        raise FileNotFoundError(f"Chrome profile not found: {source_profile_dir}")
    if not source_profile_dir.is_dir():
        raise NotADirectoryError(f"Chrome profile path is not a directory: {source_profile_dir}")
    return source_profile_dir


def should_copy_profile_path(path: Path, include_sensitive: bool) -> bool:
    if any(part in ALWAYS_EXCLUDED_PROFILE_NAMES for part in path.parts):
        return False
    if not include_sensitive and any(part in SENSITIVE_PROFILE_NAMES for part in path.parts):
        return False
    return True


def profile_copy_ignore(include_sensitive: bool):
    def ignore(directory: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        base = Path(directory)
        for name in names:
            if not should_copy_profile_path(base / name, include_sensitive):
                ignored.add(name)
        return ignored

    return ignore


def copy_chrome_profile(
    source_user_data_dir: Path,
    target_user_data_dir: Path,
    source_profile: str,
    include_sensitive: bool,
) -> None:
    source_profile_dir = resolve_source_profile_dir(source_user_data_dir, source_profile)
    target_profile_dir = target_user_data_dir / source_profile
    target_user_data_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        source_profile_dir,
        target_profile_dir,
        ignore=profile_copy_ignore(include_sensitive),
        dirs_exist_ok=True,
    )


def copy_chrome_local_state(
    source_user_data_dir: Path, target_user_data_dir: Path, include_sensitive: bool
) -> None:
    local_state = source_user_data_dir / "Local State"
    if include_sensitive and local_state.exists() and local_state.is_file():
        target_user_data_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local_state, target_user_data_dir / "Local State")


def plan_user_data_dir(
    user_data_dir: str | None,
    profile_mode: str,
    session_root: str | None,
    source_user_data_dir: str | None,
    source_profile: str,
    include_sensitive_profile_data: bool,
) -> ProfilePlan:
    if user_data_dir:
        return ProfilePlan(
            Path(user_data_dir).expanduser().resolve(),
            False,
            None,
            "explicit",
            None,
            source_profile,
            include_sensitive_profile_data,
        )

    if profile_mode == "isolated":
        return ProfilePlan(
            resolve_session_root(session_root) / uuid.uuid4().hex,
            True,
            None,
            "isolated",
            None,
            source_profile,
            include_sensitive_profile_data,
        )

    if profile_mode in {"inherit", "copy"}:
        source_root = resolve_source_user_data_dir_path(source_user_data_dir)
        if profile_mode == "inherit":
            return ProfilePlan(
                source_root,
                False,
                source_profile,
                "inherit",
                source_root,
                source_profile,
                include_sensitive_profile_data,
            )
        return ProfilePlan(
            resolve_session_root(session_root) / uuid.uuid4().hex,
            True,
            source_profile,
            "copy",
            source_root,
            source_profile,
            include_sensitive_profile_data,
        )

    raise ValueError(f"Unknown profile mode: {profile_mode}")


def materialize_profile(plan: ProfilePlan) -> ProfileSelection:
    if plan.profile_mode in {"explicit", "isolated"}:
        plan.user_data_dir.mkdir(parents=True, exist_ok=True)
        return ProfileSelection(
            plan.user_data_dir,
            plan.generated_session_dir,
            plan.profile_directory,
        )

    if plan.profile_mode == "inherit":
        source_root = resolve_source_user_data_dir(str(plan.source_user_data_dir))
        resolve_source_profile_dir(source_root, plan.source_profile)
        return ProfileSelection(source_root, False, plan.source_profile)

    if plan.profile_mode == "copy":
        source_root = resolve_source_user_data_dir(str(plan.source_user_data_dir))
        copy_chrome_profile(
            source_root,
            plan.user_data_dir,
            plan.source_profile,
            plan.include_sensitive_profile_data,
        )
        copy_chrome_local_state(
            source_root,
            plan.user_data_dir,
            plan.include_sensitive_profile_data,
        )
        return ProfileSelection(plan.user_data_dir, True, plan.source_profile)

    raise ValueError(f"Unknown profile mode: {plan.profile_mode}")


def select_user_data_dir(
    user_data_dir: str | None,
    profile_mode: str,
    session_root: str | None,
    source_user_data_dir: str | None,
    source_profile: str,
    include_sensitive_profile_data: bool,
) -> ProfileSelection:
    return materialize_profile(
        plan_user_data_dir(
            user_data_dir,
            profile_mode,
            session_root,
            source_user_data_dir,
            source_profile,
            include_sensitive_profile_data,
        )
    )


def resolve_chrome_path(value: str | None) -> Path:
    candidates: list[Path] = []
    if value:
        candidates.append(Path(value))
    if os.environ.get("CHROME_PATH"):
        candidates.append(Path(os.environ["CHROME_PATH"]))
    candidates.extend(DEFAULT_CHROME_PATHS)

    for candidate in candidates:
        if candidate.exists():
            return candidate

    raise FileNotFoundError(
        "Chrome executable not found. Pass --chrome-path or set CHROME_PATH."
    )


def wait_for_devtools(port: int, timeout_seconds: float) -> None:
    deadline = time.monotonic() + timeout_seconds
    endpoint = f"{devtools_url(port)}/json/version"
    last_error: Exception | None = None

    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(endpoint, timeout=1) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = exc
        time.sleep(0.1)

    message = f"Timed out waiting for Chrome DevTools at {endpoint}"
    if last_error:
        message = f"{message}: {last_error}"
    raise TimeoutError(message)


def devtools_endpoint_ready(port: int, timeout_seconds: float = 1.0) -> bool:
    endpoint = f"{devtools_url(port)}/json/version"
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(endpoint, timeout=0.5) as response:
                if response.status == 200:
                    return True
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(0.1)
    return False


def bridge_stream(source, target) -> None:
    source_fd = source.fileno()
    target_fd = target.fileno()
    try:
        while True:
            chunk = os.read(source_fd, 64 * 1024)
            if not chunk:
                break
            os.write(target_fd, chunk)
    finally:
        try:
            target.close()
        except OSError:
            pass


class DebugLogger:
    def __init__(self, path: Path | None = None):
        if path is None:
            path_value = os.environ.get(DEBUG_LOG_ENV)
            path = Path(path_value) if path_value else Path(tempfile.gettempdir()) / "chrome-devtools-mcp-wrapper.log"
        self.path = path
        self._lock = threading.Lock()

    def write(self, message: str) -> None:
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._lock, self.path.open("a", encoding="utf-8") as log:
                log.write(f"{timestamp} {message.rstrip()}\n")
        except OSError:
            pass

    def flush(self) -> None:
        return


def bridge_mcp_server_stream(source, target, suppressed_response_ids, suppressed_lock) -> None:
    try:
        while True:
            message = read_stdio_message(source)
            if message is None:
                break
            headers, payload = message
            json_rpc_message = decode_json_rpc_payload(payload)
            response_id = json_rpc_message.get("id") if json_rpc_message is not None else None
            if (
                response_id is not None
                and json_rpc_message is not None
                and "method" not in json_rpc_message
            ):
                with suppressed_lock:
                    if response_id in suppressed_response_ids:
                        suppressed_response_ids.remove(response_id)
                        continue
            target.write(headers)
            target.write(payload)
            target.flush()
    finally:
        try:
            target.close()
        except OSError:
            pass


JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class WindowsProcessJob:
    def __init__(self) -> None:
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._handle = self._kernel32.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = self._kernel32.SetInformationJobObject(
            self._handle,
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def add_process(self, process: subprocess.Popen[bytes]) -> None:
        ok = self._kernel32.AssignProcessToJobObject(self._handle, int(process._handle))
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = 0


def create_process_job():
    if os.name != "nt":
        return None
    try:
        return WindowsProcessJob()
    except OSError:
        return None


def add_process_to_job(process_job, process: subprocess.Popen[bytes]) -> None:
    if process_job is None:
        return
    try:
        process_job.add_process(process)
    except OSError:
        process_job.close()


def start_chrome_process(config: ChromeSessionConfig) -> tuple[subprocess.Popen[bytes], object | None]:
    process_job = create_process_job()
    try:
        chrome = subprocess.Popen(
            build_chrome_args(config),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            startupinfo=build_chrome_startupinfo(config.window_mode),
        )
    except Exception:
        if process_job is not None:
            process_job.close()
        raise
    add_process_to_job(process_job, chrome)
    return chrome, process_job


class ChromeSessionManager:
    def __init__(
        self,
        chrome_path_value: str | None,
        port: int,
        profile_plan: ProfilePlan,
        keep_profile: bool,
        devtools_timeout: float,
        headless: bool,
        window_mode: str,
        extra_args: Sequence[str],
    ) -> None:
        self._chrome_path_value = chrome_path_value
        self._port = port
        self._profile_plan = profile_plan
        self._keep_profile = keep_profile
        self._devtools_timeout = devtools_timeout
        self._headless = headless
        self._window_mode = "headless" if headless else window_mode
        self._extra_args = tuple(extra_args)
        self._lock = threading.Lock()
        self._chrome: subprocess.Popen[bytes] | None = None
        self._chrome_process_job = None
        self._started = False
        self._profile_materialized = False

    def ensure_started(self) -> None:
        with self._lock:
            if self._started:
                if self._chrome is not None and self._chrome.poll() is None:
                    return
                # The launcher process we spawned may have exited because
                # Chrome relaunched itself (notably de-elevation when this
                # wrapper runs elevated). The relaunched browser process keeps
                # serving the DevTools endpoint under a different pid, so treat
                # the session as alive as long as the endpoint still responds.
                if devtools_endpoint_ready(self._port):
                    return
                raise RuntimeError("Chrome exited before the MCP request could be handled.")

            profile_selection = materialize_profile(self._profile_plan)
            self._profile_materialized = True
            chrome_path = resolve_chrome_path(self._chrome_path_value)
            config = ChromeSessionConfig(
                chrome_path=chrome_path,
                port=self._port,
                user_data_dir=profile_selection.user_data_dir,
                profile_directory=profile_selection.profile_directory,
                headless=self._headless,
                extra_args=self._extra_args,
                window_mode=self._window_mode,
            )
            chrome, chrome_process_job = start_chrome_process(config)
            self._chrome = chrome
            self._chrome_process_job = chrome_process_job
            try:
                wait_for_devtools(self._port, self._devtools_timeout)
            except Exception:
                terminate_process(chrome)
                if chrome_process_job is not None:
                    chrome_process_job.close()
                self._chrome = None
                self._chrome_process_job = None
                if profile_selection.generated_session_dir and not self._keep_profile:
                    remove_directory_with_retries(profile_selection.user_data_dir)
                self._profile_materialized = False
                raise
            self._started = True

    def cleanup(self) -> None:
        with self._lock:
            chrome = self._chrome
            chrome_process_job = self._chrome_process_job
            profile_materialized = self._profile_materialized
            self._chrome = None
            self._chrome_process_job = None
            self._started = False
            self._profile_materialized = False

        if chrome is not None:
            terminate_process(chrome)
            if chrome_process_job is not None:
                chrome_process_job.close()
            terminate_chrome_profile_processes(self._profile_plan.user_data_dir)
        if profile_materialized and self._profile_plan.generated_session_dir and not self._keep_profile:
            remove_directory_with_retries(self._profile_plan.user_data_dir)


class PipeSessionManager:
    """Prepare the profile; the official MCP owns Chrome and its CDP pipe."""

    def __init__(self, profile_plan: ProfilePlan, keep_profile: bool) -> None:
        self._profile_plan = profile_plan
        self._keep_profile = keep_profile
        self._materialized = False

    def ensure_started(self) -> None:
        if not self._materialized:
            materialize_profile(self._profile_plan)
            self._materialized = True

    def cleanup(self) -> None:
        if not self._materialized:
            return
        self._materialized = False
        if self._profile_plan.generated_session_dir:
            terminate_chrome_profile_processes(self._profile_plan.user_data_dir)
            if not self._keep_profile:
                remove_directory_with_retries(self._profile_plan.user_data_dir)


class AttachSessionManager:
    """Use a Chrome the user already runs. Never launch, close, or clean it up."""

    def ensure_started(self) -> None:
        pass

    def cleanup(self) -> None:
        pass


def normalize_official_option(option: str) -> str:
    return OFFICIAL_SHORT_OPTIONS.get(option) or option.lstrip("-").replace("-", "").lower()


def configure_attach_command(command: Sequence[str], args) -> list[str]:
    """Point the official MCP at an already running Chrome via --auto-connect."""
    launch_only = [
        option for option, used in (
            ("--profile-mode", args.profile_mode != "isolated"),
            ("--source-user-data-dir", bool(args.source_user_data_dir)),
            ("--source-profile", args.source_profile != DEFAULT_SOURCE_PROFILE),
            ("--include-sensitive-profile-data", args.include_sensitive_profile_data),
            ("--keep-profile", args.keep_profile),
            ("--headless", args.headless or args.window_mode == "headless"),
            ("--chrome-arg", bool(args.chrome_arg)),
        ) if used
    ]
    if launch_only:
        raise ValueError(
            f"{', '.join(launch_only)} cannot be used with attach mode because the wrapper does not launch Chrome. "
            "All profiles of one Chrome instance share its debugging connection; "
            "use --user-data-dir to choose between separate Chrome instances."
        )
    for arg in command:
        for placeholder in WRAPPER_PLACEHOLDERS:
            if placeholder in arg:
                raise ValueError(f"{placeholder} is not available in attach mode; the wrapper owns no Chrome endpoint")

    metadata = find_chrome_devtools_mcp_metadata_command(command)
    if metadata is None:
        raise ValueError("attach mode requires an npx chrome-devtools-mcp command after --")
    cli_options = {
        normalize_official_option(arg.partition("=")[0]) for arg in metadata.server_args if arg.startswith("-")
    }
    options = set(cli_options)
    config_path = upstream_config_path(metadata, os.environ)
    if config_path is not None:
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if not isinstance(config, dict):
            raise ValueError("Official MCP config must be a JSON object")
        # Only enabled settings matter: autoConnect=false is overridden by the CLI flag.
        options.update(normalize_official_option(key) for key, value in config.items() if value)

    blocked = sorted(options & ATTACH_BLOCKED_OPTIONS)
    if blocked:
        raise ValueError(f"{blocked[0]} conflicts with attach mode; it only applies when the official MCP launches Chrome")
    result = list(command)
    if not options & ATTACH_ENDPOINT_OPTIONS:
        result.append("--auto-connect")
    if args.user_data_dir:
        if options & {"browserurl", "wsendpoint"}:
            raise ValueError("--user-data-dir selects an auto-connect target; do not combine it with --browser-url or --ws-endpoint")
        if "userdatadir" in cli_options:
            raise ValueError("Pass --user-data-dir either before -- or to the official MCP, not both")
        user_data_dir = Path(args.user_data_dir).expanduser().resolve()
        if not user_data_dir.is_dir():
            raise ValueError(f"Chrome user data directory does not exist: {user_data_dir}")
        result.append(f"--user-data-dir={user_data_dir}")
    return result


def configure_pipe_command(command: Sequence[str], args, profile_plan: ProfilePlan) -> list[str]:
    metadata = find_chrome_devtools_mcp_metadata_command(command)
    if metadata is None:
        raise ValueError("pipe mode requires an npx chrome-devtools-mcp command after --")
    if args.profile_mode == "inherit":
        raise ValueError("pipe mode requires an isolated or copied profile; use --profile-mode copy")
    # These options would bypass the session profile or the required CDP pipe.
    blocked = {"browserurl", "wsendpoint", "autoconnect", "userdatadir", "isolated", "executablepath", "channel"}
    for arg in metadata.server_args:
        if not arg.startswith("-"):
            continue
        option = arg.partition("=")[0]
        normalized = option.lstrip("-").replace("-", "").lower()
        if normalized in blocked or option in {"-u", "-w", "-e"}:
            raise ValueError(f"{option} conflicts with pipe mode; set browser/profile options before --")
    config_path = upstream_config_path(metadata, os.environ)
    if config_path is not None:
        config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        if not isinstance(config, dict):
            raise ValueError("Official MCP config must be a JSON object")
        for key in config:
            if key.replace("-", "").lower() in blocked or key in {"u", "w", "e"}:
                raise ValueError(f"Config option {key} conflicts with pipe mode")
    result = list(command)
    try:
        executable = resolve_chrome_path(args.chrome_path)
    except FileNotFoundError:
        # Official discovery and offline heap tools can run without Chrome.
        # Puppeteer checks the executable when a browser-backed tool needs it.
        executable = args.chrome_path or os.environ.get("CHROME_PATH")
    if executable:
        result.append(f"--executable-path={executable}")
    result.extend([
        f"--user-data-dir={profile_plan.user_data_dir}",
        f"--headless={'true' if args.headless or args.window_mode == 'headless' else 'false'}",
    ])
    chrome_args = list(args.chrome_arg)
    if profile_plan.profile_directory:
        chrome_args.append(f"--profile-directory={profile_plan.profile_directory}")
    if args.window_mode == "quiet" and not args.headless:
        chrome_args.append("--start-minimized")
    result.extend(f"--chrome-arg={value}" for value in chrome_args)
    return result


def terminate_process(process: subprocess.Popen[bytes], timeout_seconds: float = 5) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        try:
            process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=timeout_seconds)
        return
    process.terminate()
    try:
        process.wait(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout_seconds)


def terminate_chrome_profile_processes(user_data_dir: Path) -> None:
    if os.name != "nt":
        return
    powershell_path = (
        Path(os.environ.get("SystemRoot", r"C:\Windows"))
        / "System32"
        / "WindowsPowerShell"
        / "v1.0"
        / "powershell.exe"
    )
    if not powershell_path.exists():
        return
    profile_marker = str(user_data_dir)
    command = (
        "Get-CimInstance Win32_Process -Filter \"name = 'chrome.exe'\" | "
        "Where-Object { $_.CommandLine -like ('*' + $env:CHROME_MCP_PROFILE_MARKER + '*') } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    env = dict(os.environ)
    env["CHROME_MCP_PROFILE_MARKER"] = profile_marker
    subprocess.run(
        [str(powershell_path), "-NoProfile", "-Command", command],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=env,
        check=False,
    )


def remove_directory_with_retries(path: Path, attempts: int = 20, delay_seconds: float = 0.25) -> None:
    for attempt in range(attempts):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        if attempt < attempts - 1:
            time.sleep(delay_seconds)


def bridge_mcp_client_stream(
    source,
    target,
    ensure_chrome,
    error_target,
    log_target,
    tools_list_metadata_provider=None,
    suppressed_response_ids=None,
    suppressed_lock=None,
    live_config=False,
    browserless_tools=frozenset(),
) -> None:
    try:
        initialize_message: tuple[bytes, bytes] | None = None
        initialized_message: tuple[bytes, bytes] | None = None
        downstream_initialized = False

        while True:
            message = read_stdio_message(source)
            if message is None:
                break
            headers, payload = message
            json_rpc_message = decode_json_rpc_payload(payload)
            method = json_rpc_message.get("method") if json_rpc_message is not None else None
            print(f"client method: {method}", file=log_target)

            if method == "initialize" and not live_config and "id" in json_rpc_message:
                initialize_message = (headers, payload)
                if suppressed_response_ids is not None and suppressed_lock is not None:
                    with suppressed_lock:
                        suppressed_response_ids.add(json_rpc_message.get("id"))
                error_target.write(json_rpc_initialize_response(json_rpc_message.get("id")))
                error_target.flush()
                print("answered initialize locally", file=log_target)
                continue

            if method == "notifications/initialized" and not live_config:
                initialized_message = (headers, payload)
                if not downstream_initialized:
                    print("stored initialized notification", file=log_target)
                    continue

            if method in MCP_EMPTY_LIST_RESULTS and json_rpc_message is not None:
                if "id" in json_rpc_message:
                    error_target.write(
                        json_rpc_result_response(
                            json_rpc_message.get("id"),
                            MCP_EMPTY_LIST_RESULTS[method],
                        )
                    )
                    error_target.flush()
                    print(f"answered {method} locally", file=log_target)
                continue

            if (method == "tools/list" and not live_config and not downstream_initialized
                    and tools_list_metadata_provider is not None and "id" in json_rpc_message):
                try:
                    metadata = tools_list_metadata_provider()
                except Exception as exc:
                    print(f"Failed to synthesize chrome-devtools-mcp tools/list metadata: {exc}", file=log_target)
                else:
                    error_target.write(json_rpc_result_response(json_rpc_message.get("id"), metadata))
                    error_target.flush()
                    print("answered tools/list from synthesized metadata", file=log_target)
                    continue

            params = json_rpc_message.get("params") if json_rpc_message else None
            name = params.get("name") if method == "tools/call" and isinstance(params, dict) else None
            browserless = isinstance(name, str) and name in browserless_tools
            if method in MCP_LAZY_TRIGGER_METHODS and not browserless:
                try:
                    ensure_chrome()
                except Exception as exc:
                    if "id" in json_rpc_message:
                        error_target.write(json_rpc_startup_error(json_rpc_message.get("id"), exc))
                        error_target.flush()
                    else:
                        print(f"Chrome startup failed: {exc}", file=log_target)
                    continue
            if not downstream_initialized:
                for startup_message in (initialize_message, initialized_message):
                    if startup_message is not None:
                        target.write(startup_message[0])
                        target.write(startup_message[1])
                downstream_initialized = True
            target.write(headers)
            target.write(payload)
            target.flush()
            print(f"forwarded method downstream: {method}", file=log_target)
    finally:
        try:
            target.close()
        except OSError:
            pass


def resolve_downstream_command(command: Sequence[str]) -> list[str]:
    resolved = list(command)
    if not resolved:
        return resolved

    resolved[0] = resolve_windows_command_shim(resolved[0])
    return resolved


class LazyDownstreamTarget:
    def __init__(
        self,
        command: Sequence[str],
        env: Mapping[str, str],
        stdout_target,
        suppressed_response_ids,
        suppressed_lock,
        log_target,
    ):
        self.command = list(command)
        self.env = dict(env)
        self.stdout_target = stdout_target
        self.suppressed_response_ids = suppressed_response_ids
        self.suppressed_lock = suppressed_lock
        self.log_target = log_target
        self.process: subprocess.Popen[bytes] | None = None
        self.stdout_thread: threading.Thread | None = None
        self.process_job = None
        self._lock = threading.Lock()

    def ensure_started(self) -> subprocess.Popen[bytes]:
        with self._lock:
            if self.process is not None:
                return self.process
            print(f"starting downstream: {self.command!r}", file=self.log_target)
            self.process = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=self.env,
            )
            self.process_job = create_process_job()
            add_process_to_job(self.process_job, self.process)
            if self.process.stdout is None:
                raise RuntimeError("Downstream stdout pipe was not created.")
            self.stdout_thread = threading.Thread(
                target=bridge_mcp_server_stream,
                args=(
                    self.process.stdout,
                    self.stdout_target,
                    self.suppressed_response_ids,
                    self.suppressed_lock,
                ),
                daemon=True,
            )
            self.stdout_thread.start()
            print(f"downstream started pid={self.process.pid}", file=self.log_target)
            return self.process

    def write(self, data: bytes) -> int:
        process = self.ensure_started()
        if process.stdin is None:
            raise RuntimeError("Downstream stdin pipe was not created.")
        return process.stdin.write(data)

    def flush(self) -> None:
        process = self.ensure_started()
        if process.stdin is None:
            raise RuntimeError("Downstream stdin pipe was not created.")
        process.stdin.flush()

    def close(self) -> None:
        if self.process is None or self.process.stdin is None:
            return
        try:
            self.process.stdin.close()
        except OSError:
            pass

    def wait(self) -> int:
        if self.process is None:
            return 0
        return self.process.wait()

    def poll(self) -> int | None:
        if self.process is None:
            return 0
        return self.process.poll()

    def terminate(self) -> None:
        if self.process is not None and self.process.poll() is None:
            terminate_process(self.process)
        if self.process_job is not None:
            self.process_job.close()
            self.process_job = None

    def join_stdout(self, timeout: float | None = None) -> None:
        if self.stdout_thread is not None:
            self.stdout_thread.join(timeout=timeout)


def run_downstream(command: Sequence[str], env: Mapping[str, str], ensure_chrome=None) -> int:
    resolved_command = resolve_downstream_command(command)
    log_target = DebugLogger()
    print(f"run_downstream ensure_chrome={ensure_chrome is not None}", file=log_target)

    if ensure_chrome is not None:
        metadata_command = find_chrome_devtools_mcp_metadata_command(resolved_command)
        live_config = metadata_command is not None and upstream_config_path(metadata_command, env) is not None
        browserless_tools = (
            BROWSERLESS_HEAP_TOOLS if metadata_command and metadata_command.supports_since(1, 12) else frozenset()
        )
        suppressed_response_ids = set()
        suppressed_lock = threading.Lock()
        downstream_target = LazyDownstreamTarget(
            resolved_command,
            env,
            sys.stdout.buffer,
            suppressed_response_ids,
            suppressed_lock,
            log_target,
        )
        stdin_thread = threading.Thread(
            target=bridge_mcp_client_stream,
            args=(
                sys.stdin.buffer,
                downstream_target,
                ensure_chrome,
                sys.stdout.buffer,
                log_target,
                make_tools_list_metadata_provider(resolved_command, env, log_target),
                suppressed_response_ids,
                suppressed_lock,
                live_config,
                browserless_tools,
            ),
            daemon=True,
        )
        stdin_thread.start()
        try:
            stdin_thread.join()
            return downstream_target.wait()
        except KeyboardInterrupt:
            downstream_target.terminate()
            return 130
        finally:
            downstream_target.terminate()
            downstream_target.join_stdout(timeout=1)

    downstream = subprocess.Popen(
        resolved_command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=None,
        env=dict(env),
    )
    process_job = create_process_job()
    add_process_to_job(process_job, downstream)

    suppressed_response_ids = set()
    suppressed_lock = threading.Lock()

    if ensure_chrome is None:
        stdin_thread = threading.Thread(
            target=bridge_stream,
            args=(sys.stdin.buffer, downstream.stdin),
            daemon=True,
        )
    else:
        stdin_thread = threading.Thread(
            target=bridge_mcp_client_stream,
            args=(
                sys.stdin.buffer,
                downstream.stdin,
                ensure_chrome,
                sys.stdout.buffer,
                sys.stderr,
                make_tools_list_metadata_provider(resolved_command, env, log_target),
                suppressed_response_ids,
                suppressed_lock,
            ),
            daemon=True,
        )
    if ensure_chrome is None:
        stdout_thread = threading.Thread(
            target=bridge_stream,
            args=(downstream.stdout, sys.stdout.buffer),
            daemon=True,
        )
    else:
        stdout_thread = threading.Thread(
            target=bridge_mcp_server_stream,
            args=(downstream.stdout, sys.stdout.buffer, suppressed_response_ids, suppressed_lock),
            daemon=True,
        )

    def stop_downstream_when_input_closes() -> None:
        stdin_thread.join()
        if downstream.poll() is None:
            time.sleep(0.5)
        if downstream.poll() is None:
            terminate_process(downstream)

    stdin_thread.start()
    stdout_thread.start()
    input_watcher = threading.Thread(target=stop_downstream_when_input_closes, daemon=True)
    input_watcher.start()

    try:
        return downstream.wait()
    except KeyboardInterrupt:
        terminate_process(downstream)
        return 130
    finally:
        if process_job is not None:
            process_job.close()
        stdout_thread.join(timeout=1)


def create_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a downstream Chrome DevTools MCP command with a session-local Chrome endpoint."
    )
    parser.add_argument(
        "--connection-mode", choices=CONNECTION_MODES, default="port",
        help="port: wrapper launches Chrome; pipe: official MCP launches Chrome (required for PWA); "
        "attach: connect to a Chrome you already run (Chrome 144+, enable chrome://inspect/#remote-debugging).",
    )
    parser.add_argument(
        "--chrome-path",
        help="Path to chrome.exe. Defaults to CHROME_PATH or common Windows install paths.",
    )
    parser.add_argument(
        "--user-data-dir",
        help="Exact profile directory to use. Overrides --profile-mode and --session-root. "
        "In attach mode, the user data directory of the running Chrome to connect to.",
    )
    parser.add_argument(
        "--profile-mode",
        choices=PROFILE_MODES,
        default="isolated",
        help="Chrome profile mode: isolated (default), inherit, or copy.",
    )
    parser.add_argument(
        "--source-user-data-dir",
        help="Chrome user data directory to inherit or copy. Defaults to the detected local Chrome profile root.",
    )
    parser.add_argument(
        "--source-profile",
        default=DEFAULT_SOURCE_PROFILE,
        help="Chrome profile directory name to copy or validate. Defaults to Default.",
    )
    parser.add_argument(
        "--include-sensitive-profile-data",
        action="store_true",
        help="Copy cookies, sessions, and saved-login databases in copy mode. Ignored unless --profile-mode copy is used.",
    )
    parser.add_argument(
        "--session-root",
        default=None,
        help="Directory for generated session profiles. Defaults to .chrome-mcp-sessions in the current working directory.",
    )
    parser.add_argument(
        "--keep-profile",
        action="store_true",
        help="Do not delete the session profile after the downstream command exits.",
    )
    parser.add_argument(
        "--launch-mode",
        choices=LAUNCH_MODES,
        default="lazy",
        help="When to start Chrome: lazy (default) starts on first browser-backed MCP request; eager preserves startup-time launch behavior.",
    )
    parser.add_argument(
        "--window-mode",
        choices=WINDOW_MODES,
        default="quiet",
        help="Chrome window mode: quiet (default), visible, or headless.",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Backward-compatible alias for --window-mode headless.",
    )
    parser.add_argument(
        "--devtools-timeout",
        type=float,
        default=15.0,
        help="Seconds to wait for Chrome DevTools to become ready.",
    )
    parser.add_argument(
        "--chrome-arg",
        action="append",
        default=[],
        help="Extra argument passed to Chrome. Repeat for multiple values.",
    )
    parser.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Downstream MCP command. Prefix it with --, for example: -- npx chrome-devtools-mcp",
    )
    return parser


def normalize_command(command: Sequence[str]) -> list[str]:
    normalized = list(command)
    if normalized and normalized[0] == "--":
        normalized = normalized[1:]
    if not normalized:
        raise ValueError("Missing downstream MCP command after --.")
    return normalized


def main(argv: Sequence[str] | None = None) -> int:
    parser = create_parser()
    args = parser.parse_args(argv)

    try:
        command = normalize_command(args.command)
        port = find_free_port() if args.connection_mode == "port" else 0
        profile_plan = None
        if args.connection_mode == "attach":
            command = configure_attach_command(command, args)
        else:
            profile_plan = plan_user_data_dir(
                args.user_data_dir,
                args.profile_mode,
                args.session_root,
                args.source_user_data_dir,
                args.source_profile,
                args.include_sensitive_profile_data,
            )
        if args.connection_mode == "pipe":
            command = configure_pipe_command(command, args, profile_plan)
    except (FileNotFoundError, NotADirectoryError, ValueError) as exc:
        parser.error(str(exc))

    window_mode = "headless" if args.headless else args.window_mode
    if args.connection_mode == "attach":
        chrome_session = AttachSessionManager()
    elif args.connection_mode == "pipe":
        chrome_session = PipeSessionManager(profile_plan, args.keep_profile)
    else:
        chrome_session = ChromeSessionManager(
            chrome_path_value=args.chrome_path,
            port=port,
            profile_plan=profile_plan,
            keep_profile=args.keep_profile,
            devtools_timeout=args.devtools_timeout,
            headless=args.headless,
            window_mode=window_mode,
            extra_args=tuple(args.chrome_arg),
        )

    def cleanup() -> None:
        chrome_session.cleanup()

    atexit.register(cleanup)

    previous_sigterm = signal.getsignal(signal.SIGTERM)

    def handle_sigterm(signum, frame) -> None:
        cleanup()
        if callable(previous_sigterm):
            previous_sigterm(signum, frame)
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, handle_sigterm)

    try:
        if args.launch_mode == "eager":
            chrome_session.ensure_started()
        env = downstream_env(os.environ, port, profile_plan.user_data_dir) if args.connection_mode == "port" else dict(os.environ)
        # Attach mode has no wrapper-owned endpoint; its placeholders were rejected above.
        expanded_command = command if profile_plan is None else expand_downstream_command(
            command, port, profile_plan.user_data_dir)
        ensure_chrome = chrome_session.ensure_started if args.launch_mode == "lazy" else None
        return run_downstream(expanded_command, env, ensure_chrome)
    except (FileNotFoundError, NotADirectoryError, ValueError, TimeoutError) as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        return 130
    finally:
        cleanup()

if __name__ == "__main__":
    raise SystemExit(main())

