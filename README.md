# chrome-cdp

一个受管的本机 headless Chrome。启动后开放 CDP 端口，Playwright、Puppeteer 和 MCP 客户端都能连到同一个浏览器。

```bash
chrome-cdp start
chrome-cdp status
```

`start` 在后台启动 Chrome，记录 pid 和日志；重复执行会复用已有实例。`stop` 结束整个进程组，不会留下孤儿子进程。

## 安装

```bash
cd ~/Projects/chrome-cdp
uv tool install --editable .
```

`chrome-cdp` 会装到 `~/.local/bin`，这个目录已在 PATH 里。开发时用 `uv run chrome-cdp ...` 即可，不必重装。

运行需要本机有 Chrome 或 Chromium；`mcp` 子命令还需要 Node 和 `npx`。

## 命令

```bash
chrome-cdp start              # 后台启动，默认 127.0.0.1:9222
chrome-cdp start --console    # 前台运行，Ctrl-C 停止
chrome-cdp status             # pid、Chrome 版本、profile、日志位置
chrome-cdp url                # 只输出 CDP 地址，方便脚本拼接
chrome-cdp stop               # 停止 Chrome 和它的子进程
chrome-cdp mcp                # 在 stdio 上提供 chrome-devtools-mcp
```

| 参数 | 说明 |
| --- | --- |
| `--port N` | 监听端口。`0` 表示自动选一个空闲端口 |
| `--bind ADDR` | 监听地址，默认 `127.0.0.1` |
| `--headed` | 显示浏览器窗口，方便观察 |
| `--profile DIR` | 复用已有的 Chrome 用户目录 |
| `--chrome PATH` | 指定浏览器二进制 |
| `--console` | 前台运行，`start` 专用 |

## 环境变量

每个参数都有对应的环境变量：`CHROME_CDP_PORT`、`CHROME_CDP_BIND`、`CHROME_CDP_PROFILE`、`CHROME_CDP_CHROME`、`CHROME_CDP_ARGS`（追加给 Chrome 的参数）、`CHROME_CDP_HOME`（状态目录）。

## 接入客户端

Python 里最短的一段：

```python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
    page = browser.contexts[0].new_page()
    page.goto("https://example.com")
    print(page.title())
```

Node、Puppeteer、MCP 和多实例的写法见 [docs/integration.md](docs/integration.md)。

## 作为 MCP 服务

`chrome-cdp mcp` 先确认浏览器在跑（没有就启动），再把 stdio 交给 `chrome-devtools-mcp`。不发送使用统计，也不请求 CrUX 数据。

它已经注册到 magpie 的 Library，名称 `chrome-cdp`，只在本机生效：

```bash
magpie library mcp show chrome-cdp
```

magpie 会把它写进已安装 agent 的配置，目前覆盖 12 个 agent；Qwen Code 和 Muse Code 没有加入。

## 安全

CDP 没有鉴权。能访问端口的人可以控制浏览器，读取 profile 里的 cookie。默认只监听 `127.0.0.1`；需要远程使用时走 SSH 隧道，不要把端口直接暴露到公网。

## 状态文件

`~/.local/state/chrome-cdp/` 下有 `state.json`、`chrome.log` 和 `chrome-profile/`。删除这个目录等于重置。

## 开发

```bash
uv sync
uv run --with pytest pytest -q tests
uv run scripts/smoke_test.py
```

## 来历

最初的说明来自一段 `byoklive/byok-browser-core` 的安装命令，那个仓库在 GitHub 上不存在。项目按同样的目标重写：托管一个 headless Chrome，开放 CDP 端口。
