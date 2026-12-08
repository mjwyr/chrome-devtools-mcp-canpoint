# chrome-devtools-mcp-canpoint

Run Chrome DevTools MCP with a separate browser profile per session, lazy
startup, and an optional pipe connection for PWA tools.

This npm package launches the same-version **chrome-devtools-mcp-wrapper** PyPI
package through `uvx`, following the distribution approach used by canpoint-mcp.
Version 1.4.0 supports official `chrome-devtools-mcp@1.13.0`, including
logpoints and MP4 recording. To enable page-scoped network mocks, add
`--category-network-mocks` after the downstream package name.
Install [uv](https://docs.astral.sh/uv/getting-started/installation/), Node.js
(`^20.19.0 || ^22.12.0 || >=23` for the official MCP), and Chrome first. uv manages
the Python runtime. First use requires access to PyPI and npm.

```powershell
npx -y chrome-devtools-mcp-canpoint@latest -- npx -y chrome-devtools-mcp@latest '--browser-url={browser_url}'
```

Enable PWA installation, launch, OS integration inspection, and uninstall:

```powershell
npx -y chrome-devtools-mcp-canpoint@latest --connection-mode pipe -- npx -y chrome-devtools-mcp@latest --category-pwa
```

In pipe mode the official MCP launches Chrome. Do not pass `--browser-url`,
`--ws-endpoint`, or `--auto-connect`. Wrapper options (including `--headless`,
`--chrome-path`, and profile options) go before `--`.

The default profile is temporary. Uninstall test PWAs before ending the session
to remove OS integration such as shortcuts. Use a dedicated `--user-data-dir`
for persistent applications, not your personal browser profile.

Control the Chrome you already use (Chrome 144+; first enable remote debugging
at `chrome://inspect/#remote-debugging`):

```powershell
npx -y chrome-devtools-mcp-canpoint@latest --connection-mode attach -- npx -y chrome-devtools-mcp@latest
```

The wrapper adds the official `--auto-connect` option and never launches or
closes that browser. The agent can access every profile and logged-in site in
that Chrome instance; use `--user-data-dir` to choose a separate instance.

MCP client configuration:

```json
{
  "mcpServers": {
    "chrome-devtools": {
      "command": "npx",
      "args": ["-y", "chrome-devtools-mcp-canpoint@latest", "--connection-mode", "pipe", "--", "npx", "-y", "chrome-devtools-mcp@latest", "--category-pwa"]
    }
  }
}
```

PyPI and npm versions are pinned together. The npm name differs because
`chrome-devtools-mcp-wrapper` on npm belongs to an unrelated project.

Full documentation: https://github.com/mjwyr/chrome-devtools-mcp-canpoint
