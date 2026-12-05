# 接入 chrome-cdp

## 准备

客户端默认连 `http://127.0.0.1:9222`。先确认服务在运行：

```bash
chrome-cdp start
chrome-cdp status
```

`chrome-cdp mcp` 会自动启动浏览器；其它客户端需要自己保证服务已启动。

## Playwright（Python，同步）

```python
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222")
    context = browser.contexts[0]
    page = context.new_page()
    page.goto("https://example.com")
    print(page.title())
    page.close()
```

`connect_over_cdp` 复用已有浏览器。`browser.contexts[0]` 是默认 context；并发任务应各自调用 `browser.new_context()`，这样 cookie 和 localStorage 互不影响。

## Playwright（Python，异步）

```python
import asyncio
from playwright.async_api import async_playwright


async def main():
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        page = await browser.contexts[0].new_page()
        await page.goto("https://example.com")
        print(await page.title())
        await page.close()


asyncio.run(main())
```

## Playwright（Node）

```js
const { chromium } = require("playwright");

(async () => {
  const browser = await chromium.connectOverCDP("http://127.0.0.1:9222");
  const context = browser.contexts()[0];
  const page = context.pages()[0] ?? (await context.newPage());
  await page.goto("https://example.com");
  console.log(await page.title());
})();
```

## Puppeteer

```js
const puppeteer = require("puppeteer-core");

(async () => {
  const browser = await puppeteer.connect({ browserURL: "http://127.0.0.1:9222" });
  const page = await browser.newPage();
  await page.goto("https://example.com");
  console.log(await page.title());
  await browser.disconnect();
})();
```

`puppeteer-core` 只负责连接，不会另外下载浏览器。

## MCP

magpie 的 Library 里已经有一条 `chrome-cdp`，命令是 `chrome-cdp mcp`，标记为仅本机（`--local`），不会随 WebDAV、S3 或 GitHub 同步到其他电脑。

```bash
magpie library mcp show chrome-cdp
magpie library mcp agents chrome-cdp claude,codex
magpie library mcp off chrome-cdp
magpie library mcp on chrome-cdp
```

其它 MCP 客户端的配置：

```json
{
  "mcpServers": {
    "chrome-cdp": {
      "command": "chrome-cdp",
      "args": ["mcp"]
    }
  }
}
```

如果客户端更愿意直接调用官方的 `chrome-devtools-mcp`：

```json
{
  "mcpServers": {
    "chrome-devtools": {
      "command": "npx",
      "args": [
        "-y", "chrome-devtools-mcp@latest",
        "--browserUrl", "http://127.0.0.1:9222"
      ]
    }
  }
}
```

两种方式的区别：`chrome-cdp mcp` 会启动缺失的浏览器，并传入 `--no-usage-statistics` 和 `--no-performance-crux`。

## 远程访问

推荐 SSH 隧道，服务保持只绑定本机：

```bash
ssh -N -L 9222:127.0.0.1:9222 user@host
```

本地客户端照常连 `http://127.0.0.1:9222`。只有在有防火墙和认证代理时才使用 `--bind 0.0.0.0`。

## 作为 systemd 用户服务

`~/.config/systemd/user/chrome-cdp.service`：

```ini
[Unit]
Description=chrome-cdp headless Chrome
After=graphical-session.target

[Service]
Type=simple
ExecStart=%h/.local/bin/chrome-cdp start --console
ExecStop=%h/.local/bin/chrome-cdp stop
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now chrome-cdp
```

`journalctl --user -u chrome-cdp -f` 看启动器的输出；Chrome 自己的输出仍在 `~/.local/state/chrome-cdp/chrome.log`。

## 多实例

用不同的状态目录和端口隔离：

```bash
CHROME_CDP_HOME=~/.local/state/chrome-cdp-b chrome-cdp start --port 9223
```

每个 `CHROME_CDP_HOME` 有独立的 `state.json`、日志和 Chrome profile。

## 排错

端口被占用：先 `chrome-cdp status`，再 `chrome-cdp stop`；也可以用 `ss -ltnp | grep 9222` 看是谁占着。

Chrome 起不来：`start` 会打印日志末尾几行，完整日志在 `~/.local/state/chrome-cdp/chrome.log`。

`Multiple targets are not supported in headless mode`：手写 Chrome 参数时用了空格分隔。Chrome 只认 `--switch=value` 这种形式。

profile 被占用：同一个 `--user-data-dir` 同时只能开一个 Chrome。换一个 profile，或先关掉占用它的实例。

MCP 起不来：确认 `command -v npx` 有输出；直接运行 `chrome-cdp mcp`，原因会写在 stderr。

沙箱报错：默认开启 Chrome 沙箱。确实需要时再临时加 `CHROME_CDP_ARGS=--no-sandbox`，这会降低隔离。
