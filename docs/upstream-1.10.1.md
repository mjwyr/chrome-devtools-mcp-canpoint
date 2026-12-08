# 官方 Chrome DevTools MCP 1.10.1 升级说明

核实日期：2026-10-15。GitHub 最新稳定发布和 npm `latest` 均为 **1.10.1**，
发布日期为 2026-09-23。本包装器版本升级为 **1.1.0**。

本项目负责浏览器会话启动、隔离和 MCP 转发；实际工具由官方 npm 包执行。
正常情况下会读取所配置官方版本的工具定义，因此无需在 Python 中重复实现官方工具。

## 官方近期变化

| 版本 | 主要变化 |
| --- | --- |
| 1.10.1 | 修复 Rollup 打包时 Node export conditions 的解析问题。 |
| 1.10.0 | 新增 `get_css_styles`，查询匹配、继承、内联及伪元素等 CSS 规则和层叠信息；支持 JSON 配置文件；迁移到 MCP SDK v2；改进大体积 trace 解析，修复性能分析内存泄漏、控制台记录保留和输入动作触发弹窗的问题。 |
| 1.9.0 | 增加 JavaScript 执行开关、source maps 开关、可配置文件访问根目录和录屏帧率选项；修复页面识别、网络请求显示和仿真参数校验。 |
| 1.8.0 | 页面级工具默认要求 `pageId`；上传支持多个文件；控制台列表支持堆栈；增加堆对象查询和 PWA 自动化工具。 |

## 本次包装器变化

- 从 1.10.1 实际生成全部 30 个默认工具定义，更新备用清单的描述、参数和 annotations。
- 默认包含 `get_css_styles`，需要先用 `take_snapshot` 获取元素 `uid`，并传入 `pageId`。
  CSS 规则默认每页 10 条，通过 `pageIdx` 翻页。
- 保留动态发现：`--memory-debugging`、分类开关、`--slim`、页面路由和 JSON 配置
  都交给官方解析器处理。
- 探测失败时，自定义工具配置和其他固定版本改为请求下游真实清单，避免误报默认工具；
  此时可能提前启动 Chrome。默认配置仍可使用内置备用清单。
- 修复下游 JSON 参数中的花括号被当作 Python 格式占位符的问题；使用 UTF-8 读取探测结果。
- 统一包版本和 MCP 握手报告的版本；增加工具清单更新脚本及官方包集成测试。

## 新功能配置示例

标准调用保持不变，`@latest` 跟随官方 npm 最新版；可替换为 `@1.10.1` 固定版本：

```powershell
uvx chrome-devtools-mcp-wrapper -- npx -y chrome-devtools-mcp@latest --browser-url={browser_url}
```

额外堆内存分析工具（查询对象、引用边、保留路径、重复字符串、比较快照等）：

```powershell
uvx chrome-devtools-mcp-wrapper -- npx -y chrome-devtools-mcp@latest --browser-url={browser_url} --memory-debugging
```

官方实际的堆对象查询工具名为 `query_heapsnapshot_objects`。

使用官方 JSON 配置（例如在本地创建 `chrome-mcp.config.json`）：

```json
{
  "memoryDebugging": true,
  "sourceMaps": false,
  "screenshotFormat": "jpeg",
  "screenshotMaxWidth": 1280,
  "filesystemRoot": ["C:/work/output"]
}
```

```powershell
uvx chrome-devtools-mcp-wrapper -- npx -y chrome-devtools-mcp@latest --browser-url={browser_url} --config=chrome-mcp.config.json
```

命令行显式参数覆盖 JSON 配置。也可以直接传递 `--no-javascript-evaluation`、
`--no-source-maps`、`--filesystem-root=C:/work/output` 或
`--experimental-screencast --experimental-screencast-fps=10`。
录屏需要 PATH 中有 ffmpeg，或提供 `--experimental-ffmpeg-path`。

## 适用范围和限制

- Node.js 版本要求：`^20.19.0 || ^22.12.0 || >=23`。
- 页面级工具默认要求 `pageId`，从 `list_pages` 获取。需要旧式选中页面行为时，
  传入 `--no-page-id-routing`；动态发现也会同步调整参数定义。
- PWA 工具在 1.10.1 中仅支持 pipe 连接。包装器 **1.2.0** 已增加
  `--connection-mode pipe`，下游传 `--category-pwa`，不再传 `--browser-url`。
  默认 port 模式仍不支持 PWA 工具。详见 README 的 PWA 章节。
- 扩展工具的官方文档注明：通过 `browserUrl` 连接需要 Chrome 149+。
  实验性 WebMCP 工具需要 Chrome 150+ 及 `--enable-features=WebMCP`。
  Chrome 启动参数应放在包装器侧，例如 `--chrome-arg=--enable-features=WebMCP`，
  官方工具开关放在下游侧，例如 `--category-experimental-webmcp`。
- 官方 `--headless`、`--chrome-arg` 等启动选项仅在官方自己启动 Chrome 时有效。
  使用本包装器时，将 `--headless` 或 `--chrome-arg` 放在分隔符 `--` 之前。
- 内置快照对应默认功能集。实验性工具需要显式开启，并依赖官方版本及浏览器能力。
- 修改仓库不会自动替换正在运行的 MCP。使用项目虚拟环境安装当前版本后，重启使用它的
  MCP 客户端；使用 PyPI/uvx 的客户端需在新版本发布并安装后重启。

## 开发验证

```powershell
.\.venv\Scripts\python.exe -m unittest discover -v
$env:CHROME_MCP_UPSTREAM_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest tests.test_upstream_compatibility -v
Remove-Item Env:CHROME_MCP_UPSTREAM_TESTS
```

官方包集成测试需要 Node/npm 和 npm 包缓存或网络；通过不可用浏览器地址验证工具发现
不需要连接 Chrome，覆盖默认完整清单、内存工具、关闭 JavaScript/分类、页面路由、
中文配置路径、CLI 覆盖配置和 slim 模式。

真实浏览器集成测试需要本机 Chrome，使用独立临时会话并在结束后清理：

```powershell
$env:CHROME_MCP_BROWSER_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest tests.test_upstream_compatibility.WrapperBrowserCompatibilityTest -v
Remove-Item Env:CHROME_MCP_BROWSER_TESTS
```

该测试通过 MCP 协议验证延迟启动、页面创建、文本快照、`get_css_styles` 调用和会话清理。

更新以后版本的备用清单时，先核实发布记录并修改 `TOOLS_LIST_FALLBACK_VERSION`，再执行：

```powershell
.\.venv\Scripts\python.exe scripts/update_tools_snapshot.py
```

## 来源

- [官方发布记录](https://github.com/ChromeDevTools/chrome-devtools-mcp/releases)
- [1.10.1 发布](https://github.com/ChromeDevTools/chrome-devtools-mcp/releases/tag/chrome-devtools-mcp-v1.10.1)
- [1.10.1 官方配置说明](https://github.com/ChromeDevTools/chrome-devtools-mcp/blob/chrome-devtools-mcp-v1.10.1/docs/configuration.md)
- npm 核实命令：`npm view chrome-devtools-mcp dist-tags version engines --json`
