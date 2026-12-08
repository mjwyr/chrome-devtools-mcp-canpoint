# Chrome DevTools MCP 1.13.0 适配说明

包装器 1.3.0 适配官方 1.13.0。核实于 2026-11-19。官方在 2026-11-11 发布此版本，npm 的 `latest` 指向同一版本。[官方发布记录](https://github.com/ChromeDevTools/chrome-devtools-mcp/releases/tag/chrome-devtools-mcp-v1.13.0)

## 从 1.10.1 升级后可以使用的功能

| 功能 | 使用方式 |
| --- | --- |
| 日志点 | 默认启用。通过 `set_logpoints` 为指定页面的源码行设置日志点，用 `list_console_messages` 读取结果。传入空的 `logpoints` 数组可清除该页日志点。`--no-javascript-evaluation` 会同时关闭日志点和 `evaluate_script`。 |
| MP4 录屏 | 默认启用。`screencast_start` 和 `screencast_stop` 接受 `pageId`，原生录制无需安装 ffmpeg。 |
| 页面级网络模拟 | 在下游启用 `--category-network-mocks`，使用 `mock_network` 设置响应，用 `remove_network_mock` 移除规则。 |
| 等待可见文字 | `wait_for` 支持 `visible: true`，可用于等待标签页上实际显示的文字。 |
| 离线堆快照分析 | 下游启用 `--memory-debugging` 后，`get_heapsnapshot_summary` 等工具可读取已有的堆快照，默认延迟启动模式下无需启动 Chrome。 |
| 配置热重载 | 传入 `--config <文件> --watch-config`。可热更新的设置改变工具清单时，客户端会收到 `notifications/tools/list_changed`，随后重新获取清单。网络模拟分类开关需要重启下游服务。 |

1.11 引入原生 MP4 录制，1.12 增加可见文字匹配、离线堆快照分析和配置热重载。[1.11 发布记录](https://github.com/ChromeDevTools/chrome-devtools-mcp/releases/tag/chrome-devtools-mcp-v1.11.0) · [1.12 发布记录](https://github.com/ChromeDevTools/chrome-devtools-mcp/releases/tag/chrome-devtools-mcp-v1.12.0) · [1.13 配置参考](https://github.com/ChromeDevTools/chrome-devtools-mcp/blob/chrome-devtools-mcp-v1.13.0/docs/configuration.md)

## 在本仓库运行

使用项目虚拟环境的入口可直接运行本地版本。下面的命令固定官方版本，并开启网络模拟。

```powershell
.\.venv\Scripts\chrome-devtools-mcp-wrapper.exe -- npx -y chrome-devtools-mcp@1.13.0 '--browser-url={browser_url}' --category-network-mocks
```

包装器通过官方 MCP 的 stdio 握手和 `tools/list` 获取真实工具定义。内置备用清单从空配置生成，包含 33 个默认工具。使用 JSON 配置时，由同一个下游进程提供清单和配置变更通知。使用本地虚拟环境的 MCP 客户端重启服务后即可载入新版本。
