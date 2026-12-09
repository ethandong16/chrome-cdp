# Launch kit for chrome-cdp

Copy-paste material for the first release wave. Adjust tone per platform, keep the
numbers exactly as measured, and link the repo instead of pasting long output.

- Repo: https://github.com/ethandong16/chrome-cdp
- PyPI: https://pypi.org/project/chrome-cdp/
- Install: `uv tool install chrome-cdp` or `pipx install chrome-cdp`
- Demo: `docs/demo.gif`

Facts you can quote (all reproducible from `benchmarks/`):

| Claim | Value | Reproduce with |
| --- | --- | --- |
| Full compressed snapshot vs raw AX JSON | 3,168 vs 237,810 chars (-98.7%) | `python benchmarks/compare.py` |
| Fill diff after `snap -i` | 77 chars (-97.6% vs full snap) | `python benchmarks/compare.py` |
| Dashboard fixture snapshot vs raw HTML | 14.6% | `python benchmarks/local_fixtures.py` |
| Dashboard fixture click diff vs full snap | 1.4% | `python benchmarks/local_fixtures.py` |
| `--slim` MCP schema | 4 tools, 3,335 chars | `python benchmarks/compare.py` |
| `--native` MCP schema | 11 tools, 15,005 chars | `python benchmarks/compare.py` |
| Runtime dependencies | none (Python 3.10+ stdlib) | `pyproject.toml`, CI build job |

---

## Hacker News (Show HN)

**Title**

```
Show HN: chrome-cdp – zero-dependency Chrome automation CLI and MCP server
```

**Body**

```
I wanted an AI agent to drive a real Chrome without installing Node, Playwright, or a
browser driver, and without paying a token tax on every step. So I wrote the WebSocket
and CDP clients myself, on the Python standard library only.

What it does:

- `chrome-cdp start` supervises a headless Chrome on loopback with crash auto-restart,
  an RSS watchdog, and named multi-instance support.
- `chrome-cdp open URL --snap` prints a compressed accessibility tree with stable [eN]
  refs instead of raw HTML. `click e1` prints only what changed.
- `chrome-cdp login` opens a headed window for SSO or 2FA, then returns to headless and
  restores session-only cookies so the login survives the switch.
- `chrome-cdp mcp --native` is a stdio MCP server with 11 tools; `--slim` ships 4 tools in
  3.3k characters of schema. Both run on stdlib.

Measured on a 30-row synthetic dashboard: a full compressed snapshot is 3,168 chars
against 237,810 for raw getFullAXTree JSON, and a fill diff is 77 chars. On a larger
fixture page the snapshot is 14.6% of raw HTML. Every number comes from a script in
benchmarks/, and CI fails if the ratios regress.

Things it deliberately does not do: cross-browser, request interception, closed shadow
root piercing, Windows. It is not an anti-bot tool. A Playwright or Puppeteer script can
still attach to the same browser over CDP while chrome-cdp supervises it.

Install: uv tool install chrome-cdp (or pipx). MIT, Python 3.10+, Linux and macOS.

Happy to answer questions about the CDP client, the snapshot diffing, or the MCP schema.
```

**Prepared FAQ replies**

- *Why not just Playwright?* Playwright is a test framework with its own browser management and a Node runtime. This targets a different shape: one long-lived supervised browser, a tiny CLI surface, and an MCP server. If you already have Playwright, attach to the same browser with `connect_over_cdp`.
- *How is the token number measured?* `benchmarks/compare.py` prints the byte counts for raw getFullAXTree JSON, raw HTML, the compressed snapshot, and action diffs on the same page. `benchmarks/local_fixtures.py` repeats it on four static fixture pages and fails CI if the ratio crosses a threshold.
- *How do the refs stay valid?* Refs are keyed by backend node id and carried across snapshots, so a ref from the previous snapshot still resolves after an action. Filtered snapshots (`-i`, `--selector`) update the ref map without overwriting the full diff baseline.
- *Is this safe?* CDP has no auth, so the default bind is 127.0.0.1 and the state dir is 0700 with 0600 files. The sandbox stays on. Do not point `--profile` at your daily profile; use `login` or `--attach`.
- *Cross-origin iframes?* Out-of-process iframes are attached through flattened sessions and their accessibility trees are stitched under the owning iframe node.
- *Windows?* Not yet. It relies on flock, POSIX process groups, and /proc or ps.

---

## Reddit

Post to r/Python, r/LocalLLaMA, r/ClaudeAI, r/mcp. Read each subreddit's self-promotion
rules first, and post at most one per day.

**r/Python title**

```
chrome-cdp: a Chrome automation CLI and MCP server written on the Python stdlib alone
```

**r/LocalLLaMA / r/mcp title**

```
I built a zero-Node MCP server that gives agents a real Chrome with compressed snapshots
```

**Body (shared, trim per sub)**

```
I got tired of every browser tool for agents pulling in Node and a browser download, and of
full-page dumps burning context. So chrome-cdp talks CDP directly from Python's stdlib: a
hand-written RFC 6455 WebSocket client, a CDP client, and a stdio MCP server.

The part that matters for agents is the payload size. `open --snap` prints a compressed
accessibility tree with [eN] refs; actions print only the diff. On a 30-row dashboard page
that is 3,168 chars versus 237,810 for raw getFullAXTree JSON, and a fill diff is 77 chars.
On a larger fixture page the snapshot is 14.6% of raw HTML. All reproducible from the
benchmarks/ scripts, and CI fails if the ratios regress.

Also useful for agents that need a logged-in session: `chrome-cdp login` opens a headed
window for SSO or 2FA, then returns to headless and restores session-only cookies.

MCP: `chrome-cdp mcp --native` (11 tools) or `--slim` (4 tools, 3.3k chars of schema).
Install: uv tool install chrome-cdp. MIT, Python 3.10+, Linux and macOS.
```

---

## X / Twitter thread

1/ Every browser tool for AI agents needs Node, a browser download, and a big context bill.
   I rewrote the stack on the Python stdlib alone. Meet chrome-cdp.

2/ `chrome-cdp start` supervises headless Chrome on loopback: crash auto-restart, RSS
   watchdog, named instances.

3/ `open --snap` prints a compressed accessibility tree with [eN] refs. `click e1` prints
   only the diff.

4/ On a 30-row dashboard: snapshot 3,168 chars vs 237,810 for raw AX JSON. Fill diff: 77
   chars. Numbers come from `benchmarks/`, and CI fails if they regress.

5/ Logged-in sessions survive the headless switch. `chrome-cdp login` opens a headed window
   for SSO/2FA, then restores session-only cookies after the restart.

6/ MCP server on stdlib: 11 tools native, or 4 tools in 3.3k chars of schema.

7/ `uv tool install chrome-cdp`. MIT, Python 3.10+, Linux and macOS.
   github.com/ethandong16/chrome-cdp

Attach `docs/demo.gif` to the first tweet.

---

## V2EX (分享创造)

**标题**

```
做了一个零 Node 依赖的 Chrome 自动化 CLI + MCP server，给 AI agent 用
```

**正文**

```
起因是想让 agent 操作真实浏览器，但不想为每一步都装 Node、Playwright 和浏览器驱动，
也不想每步都把整页 DOM 塞进上下文。

所以直接用 Python 标准库手写了 RFC 6455 WebSocket 和 CDP 客户端，外面套了一个 CLI 和一个
stdio MCP server。运行期零第三方依赖，Python 3.10+ 即可。

对 agent 最有用的是载荷大小。open --snap 输出压缩后的可访问性树，带稳定的 [eN] ref；
动作只输出 diff。在一个 30 行的 dashboard 页面上，完整快照 3,168 字符，而原始
getFullAXTree JSON 是 237,810 字符；一次 fill 的 diff 是 77 字符。在更大的 fixture 页面上，
快照是原始 HTML 的 14.6%。这些数字都由 benchmarks/ 下的脚本产出，CI 会在比例变差时失败。

另外比较实用的两点：
- chrome-cdp login 会先开一个有头窗口做 SSO / 2FA，然后回到无头模式，并把 session-only
  cookie 恢复回去，登录状态能跨重启。
- MCP 有两种模式：--native 11 个工具，--slim 4 个工具、schema 3.3k 字符。

不做的部分也说清楚：只支持 Chromium，不做请求拦截，不穿透 closed shadow root，不支持
Windows，也不是反爬工具。Playwright 或 Puppeteer 仍然可以通过 CDP 连到同一个浏览器。

安装：uv tool install chrome-cdp（或 pipx）。MIT，Python 3.10+，Linux / macOS。
仓库：github.com/ethandong16/chrome-cdp
```

---

## 掘金 / 技术长文

**标题**

```
用纯 Python 手写 CDP 客户端：把浏览器自动化重新做一遍
```

**提纲**

1. 为什么不用 Playwright：目标场景不同（长期存活的受管浏览器 + 极小的 CLI 面 + MCP），
   以及 attach 共存的思路。
2. 手写 RFC 6455：帧格式、掩码、分片、控制帧校验、超时后为什么必须断开连接而不是复用
   （半帧读取会让整个多路复用流错位）。
3. CDP 多路复用：请求 id、事件缓冲、dialog 中断事件为什么要单独处理。
4. 快照压缩：可访问性树怎么裁，ref 怎么用 backend node id 保持稳定，过滤快照为什么不能
   覆盖 diff 基线。
5. OOPIF：跨进程 iframe 为什么要 Target.attachToTarget(flatten) 再拉 AX 树，以及
   DOM.getFrameOwner 怎么把子树挂回所属 iframe。
6. 令牌经济性：给出 benchmarks 的真实数字和 CI 回归门禁的做法。
7. 踩过的坑：macOS 的 ps 回退、PID 归属校验、state 目录权限、代理绕过。
8. 局限与后续：structuredContent、请求拦截、Windows。

---

## 发布检查清单

- [ ] README 首屏有 badges、demo GIF、Quick start、能力矩阵
- [ ] `docs/demo.gif` 存在且小于 2 MB
- [ ] 仓库 topics 含 ai-agents、mcp-server、browser-automation、agent-tools
- [ ] homepage 指向 PyPI
- [ ] 上传 social preview（Settings → Social preview，1280x640）
- [ ] Discussions 已开启
- [ ] 版本发布后 PyPI 页面显示新的 keywords 与 Documentation 链接
- [ ] 3 个 `good first issue` 已创建
