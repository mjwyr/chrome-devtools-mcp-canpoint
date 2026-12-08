"""Regenerate the default tool snapshot from the verified official npm release."""

import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from chrome_devtools_mcp_wrapper import cli


def main():
    # Upstream auto-discovers a user config unless given an explicit file.
    with tempfile.TemporaryDirectory() as directory:
        config = Path(directory) / "config.json"
        config.write_text("{}", encoding="utf-8")
        metadata = cli.chrome_devtools_mcp_tools_list_metadata(
            cli.ChromeDevToolsMcpMetadataCommand(
                cli.resolve_windows_command_shim("npx"),
                f"chrome-devtools-mcp@{cli.TOOLS_LIST_FALLBACK_VERSION}",
                ("--config", str(config), "--no-usage-statistics"),
            ),
            os.environ,
            timeout_seconds=120,
        )
    target = ROOT / "src" / "chrome_devtools_mcp_wrapper" / cli.TOOLS_LIST_FALLBACK_RESOURCE
    target.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Updated {len(metadata['tools'])} tools from chrome-devtools-mcp {cli.TOOLS_LIST_FALLBACK_VERSION}")


if __name__ == "__main__":
    main()
