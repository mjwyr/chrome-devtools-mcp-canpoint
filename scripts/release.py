"""Build clean artifacts and optionally publish matching PyPI and npm versions."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def run(command, **kwargs):
    env = dict(kwargs.pop("env", os.environ))
    env["PYTHONIOENCODING"] = "utf-8"
    kwargs["env"] = env
    subprocess.run(command, check=True, **kwargs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", action="store_true", help="Upload after building and validating")
    parser.add_argument("--platform", choices=("all", "pypi", "npm"), default="all")
    args = parser.parse_args()
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"), re.M)[1]
    package = json.loads((ROOT / "npm/package.json").read_text(encoding="utf-8"))
    if version != package["version"]:
        raise SystemExit("PyPI and npm versions must match before releasing")
    sys.path.insert(0, str(ROOT / "src"))
    from chrome_devtools_mcp_wrapper import __version__
    if version != __version__:
        raise SystemExit("Python runtime version does not match pyproject.toml")
    output = ROOT / "dist" / version
    output.mkdir(parents=True, exist_ok=True)
    if args.platform in ("all", "pypi"):
        # A fresh source tree excludes stale dist/build/egg-info without touching
        # previous releases. Only exact artifacts of this version are uploaded.
        with tempfile.TemporaryDirectory(prefix="chrome-mcp-release-") as directory:
            stage = Path(directory)
            for name in ("pyproject.toml", "README.md", "LICENSE", "MANIFEST.in", "AGENTS.md"):
                shutil.copy2(ROOT / name, stage / name)
            for name in ("src", "docs", "scripts", "tests", "npm"):
                shutil.copytree(ROOT / name, stage / name, ignore=shutil.ignore_patterns(
                    "*.egg-info", "__pycache__", "*.pyc", "node_modules", "*.tgz", ".npmrc"))
            run([sys.executable, "-m", "build", "--no-isolation", "--outdir", str(output), str(stage)])
        artifacts = [output / f"chrome_devtools_mcp_wrapper-{version}-py3-none-any.whl",
                     output / f"chrome_devtools_mcp_wrapper-{version}.tar.gz"]
        run([sys.executable, "-m", "twine", "check", *map(str, artifacts)])
        if args.publish:
            env = dict(os.environ)
            token = env.get("PYPI_TOKEN") or env.get("UV_PUBLISH_TOKEN")
            if token:
                env.update(TWINE_USERNAME="__token__", TWINE_PASSWORD=token)
            run([sys.executable, "-m", "twine", "upload", "--non-interactive", "--disable-progress-bar", *map(str, artifacts)], env=env)
    if args.platform in ("all", "npm"):
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not npm:
            raise SystemExit("npm is required")
        command = [npm, "publish", "--access", "public", "--registry", "https://registry.npmjs.org/"]
        if not args.publish:
            command.append("--dry-run")
        run(command, cwd=ROOT / "npm")


if __name__ == "__main__":
    main()
