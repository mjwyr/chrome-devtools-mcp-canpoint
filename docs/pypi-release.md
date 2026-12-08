# PyPI 与 npm 发布

两个渠道使用相同版本：

- PyPI：`chrome-devtools-mcp-wrapper`
- npm：`chrome-devtools-mcp-canpoint`（同名 wrapper 包已被其他作者占用）

npm 启动器参考 canpoint-mcp，通过 `uvx --from chrome-devtools-mcp-wrapper==<版本>`
运行 Python 包。必须先发布 PyPI，再发布 npm。

## 发布准备

同步 `pyproject.toml`、`src/chrome_devtools_mcp_wrapper/__init__.py` 和
`npm/package.json` 的版本。安装开发依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -e . build twine
```

## 验证

```powershell
$env:CHROME_MCP_UPSTREAM_TESTS = '1'
$env:CHROME_MCP_BROWSER_TESTS = '1'
.\.venv\Scripts\python.exe -m unittest discover -v
npm.cmd test --prefix npm
```

浏览器测试会安装、启动并卸载本地测试 PWA，最后清理测试会话。

## 构建及发布

默认仅构建和验证，不上传：

```powershell
.\.venv\Scripts\python.exe scripts/release.py
```

脚本在干净的临时源码目录构建，排除旧 dist、build 和 egg-info，产物存入
`dist/<版本>/`；使用 twine 校验 wheel/sdist，并执行 npm 发布预检。
上传时仅选择本次版本的明确文件，不会误传历史产物。

正式发布（用户授权后）：

```powershell
.\.venv\Scripts\python.exe scripts/release.py --publish
```

单独发布一个渠道：

```powershell
.\.venv\Scripts\python.exe scripts/release.py --publish --platform pypi
.\.venv\Scripts\python.exe scripts/release.py --publish --platform npm
```

PyPI 支持环境变量 `PYPI_TOKEN`、`UV_PUBLISH_TOKEN` 或 twine 自身凭据配置。
npm 使用令牌发布，依次读取环境变量 `NPM_TOKEN`、`NPM_TOKEN_FILE` 指向的文件、
仓库根目录的 `令牌` 文件（已 Git 忽略，取其中 `npm_` 开头的一行）。脚本先用
令牌执行 `npm whoami`，失效时停止；令牌只经环境变量传给 npm，临时 `.npmrc`
位于系统临时目录且只引用 `${NPM_TOKEN}`，发布时显式选择官方可写 registry。
密钥不得写入项目、Git、命令参数或日志。

PyPI/npm 都不能覆盖已有版本。部分渠道发布成功后，应只重试尚未成功的渠道。

## 发布后验证

```powershell
uvx --refresh --index-url https://pypi.org/simple --from chrome-devtools-mcp-wrapper==1.4.0 chrome-devtools-mcp-wrapper --help
npx --yes --registry=https://registry.npmjs.org chrome-devtools-mcp-canpoint@1.4.0 --help
```

如用户配置了第三方 PyPI/npm 镜像，新版本可能需要等待镜像同步。

PWA 调用示例：

```powershell
npx -y chrome-devtools-mcp-canpoint@1.4.0 --connection-mode pipe -- npx -y chrome-devtools-mcp@1.13.0 --category-pwa
```
