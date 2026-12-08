#!/usr/bin/env node
"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");
const { version } = require("../package.json");

function resolveUvx(env = process.env, platform = process.platform) {
  if (platform !== "win32") return "uvx";
  for (const directory of (env.PATH || env.Path || "").split(path.delimiter)) {
    if (!directory) continue;
    // Use a native executable: no shell interpolation of MCP arguments.
    const candidate = path.join(directory.replace(/^"|"$/g, ""), "uvx.exe");
    if (fs.existsSync(candidate)) return candidate;
  }
  return "uvx.exe";
}

function run(args = process.argv.slice(2)) {
  const child = spawn(resolveUvx(), [
    "--from", `chrome-devtools-mcp-wrapper==${version}`,
    "chrome-devtools-mcp-wrapper", ...args,
  ], { stdio: "inherit", env: process.env, shell: false });
  const forward = signal => {
    if (child.exitCode !== null) return;
    if (process.platform === "win32" && child.pid) {
      // Windows signals terminate only uvx, leaving Python/Chrome behind.
      const killer = spawn("taskkill.exe", ["/pid", String(child.pid), "/t", "/f"], {
        stdio: "ignore", windowsHide: true, shell: false,
      });
      killer.on("error", () => child.kill(signal));
    } else {
      child.kill(signal);
    }
  };
  const onInterrupt = () => forward("SIGINT");
  const onTerminate = () => forward("SIGTERM");
  process.on("SIGINT", onInterrupt);
  process.on("SIGTERM", onTerminate);
  const cleanup = () => {
    process.removeListener("SIGINT", onInterrupt);
    process.removeListener("SIGTERM", onTerminate);
  };
  child.on("error", error => {
    cleanup();
    console.error(error.code === "ENOENT"
      ? "[chrome-devtools-mcp-canpoint] uvx was not found. Install uv first: https://docs.astral.sh/uv/getting-started/installation/"
      : `[chrome-devtools-mcp-canpoint] ${error.message}`);
    process.exitCode = 1;
  });
  child.on("exit", (code, signal) => {
    cleanup();
    process.exitCode = code ?? (signal === "SIGINT" ? 130 : 143);
  });
  return child;
}

module.exports = { run, resolveUvx };
if (require.main === module) run();
