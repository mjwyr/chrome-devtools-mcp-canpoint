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
NPM_REGISTRY = "https://registry.npmjs.org/"
# Git-ignored local file; other lines (for example a label) are ignored.
NPM_TOKEN_FILE = ROOT / "令牌"
NPM_TOKEN_PATTERN = re.compile(r"npm_[A-Za-z0-9]{20,}")


def run(command, **kwargs):
    env = dict(kwargs.pop("env", os.environ))
    env["PYTHONIOENCODING"] = "utf-8"
    kwargs["env"] = env
    subprocess.run(command, check=True, **kwargs)


def read_npm_token():
    """Return (token, source): NPM_TOKEN, then NPM_TOKEN_FILE, then the local token file."""
    token = os.environ.get("NPM_TOKEN", "").strip()
    if token:
        return token, "NPM_TOKEN"
    path = Path(os.environ.get("NPM_TOKEN_FILE") or NPM_TOKEN_FILE)
    if not path.is_file():
        raise SystemExit(f"npm token not found: set NPM_TOKEN or create {path}")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if NPM_TOKEN_PATTERN.fullmatch(line.strip()):
            return line.strip(), str(path)
    raise SystemExit(f"{path} contains no npm token line (npm_...)")


def publish_npm(npm):
    token, source = read_npm_token()
    # The temporary user config only references the variable, so the token is
    # never written to disk or passed as a command argument.
    with tempfile.TemporaryDirectory(prefix="npm-auth-") as directory:
        userconfig = Path(directory) / ".npmrc"
        userconfig.write_text("//registry.npmjs.org/:_authToken=${NPM_TOKEN}\n", encoding="utf-8")
        env = {**os.environ, "NPM_TOKEN": token, "NPM_CONFIG_USERCONFIG": str(userconfig)}
        whoami = subprocess.run([npm, "whoami", "--registry", NPM_REGISTRY], env=env,
                                capture_output=True, text=True, encoding="utf-8", errors="replace")
        if whoami.returncode != 0:
            raise SystemExit(f"npm rejected the token from {source} (whoami failed); create a new token")
        print(f"npm user: {whoami.stdout.strip()} (token from {source})")
        run([npm, "publish", "--access", "public", "--registry", NPM_REGISTRY], cwd=ROOT / "npm", env=env)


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
        if args.publish:
            publish_npm(npm)
        else:
            run([npm, "publish", "--access", "public", "--registry", NPM_REGISTRY, "--dry-run"], cwd=ROOT / "npm")


if __name__ == "__main__":
    main()
