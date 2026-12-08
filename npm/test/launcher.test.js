"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const cp = require("node:child_process");

test("launcher pins PyPI version, preserves JSON arguments, and forwards exit status", t => {
  const child = new EventEmitter();
  child.exitCode = null;
  child.pid = 12345;
  child.kill = t.mock.fn();
  const spawn = t.mock.method(cp, "spawn", () => child);
  delete require.cache[require.resolve("../bin/cli.js")];
  const { run } = require("../bin/cli.js");
  const args = ["--connection-mode", "pipe", "--", "npx", "-y", "chrome-devtools-mcp@latest", '--example={"x":"a b"}'];
  const result = run(args);
  assert.equal(result, child);
  const call = spawn.mock.calls[0].arguments;
  assert.deepEqual(call[1], ["--from", `chrome-devtools-mcp-wrapper==${require("../package.json").version}`, "chrome-devtools-mcp-wrapper", ...args]);
  assert.equal(call[2].stdio, "inherit");
  assert.equal(call[2].shell, false);
  process.emit("SIGTERM");
  if (process.platform === "win32") {
    assert.deepEqual(spawn.mock.calls[1].arguments.slice(0, 2), ["taskkill.exe", ["/pid", "12345", "/t", "/f"]]);
  } else {
    assert.equal(child.kill.mock.calls[0].arguments[0], "SIGTERM");
  }
  child.emit("exit", 7, null);
  assert.equal(process.exitCode, 7);
  process.exitCode = 0;
});

test("missing uvx reports instructions on stderr", t => {
  const child = new EventEmitter();
  t.mock.method(cp, "spawn", () => child);
  const error = t.mock.method(console, "error", () => {});
  delete require.cache[require.resolve("../bin/cli.js")];
  require("../bin/cli.js").run([]);
  child.emit("error", Object.assign(new Error("missing"), { code: "ENOENT" }));
  assert.match(error.mock.calls[0].arguments[0], /Install uv/);
  assert.equal(process.exitCode, 1);
  process.exitCode = 0;
});
