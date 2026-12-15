# Benchmarks

These measurements come from one Linux machine. Browser versions and hardware can affect the results.

## Synthetic dashboard (`benchmarks/compare.py`, 30 rows)

Run `uv run python benchmarks/compare.py` with Chrome, Chromium, Brave, or Edge installed. `--rounds` defaults to one measured round. `--warmup` sets how many rounds to discard before computing the median.

Latency includes Python startup and module imports for each CLI call.

The 30-row dashboard ran on Chrome 158.0.8127.107.

| Payload | Chars | vs raw AX | vs full snap |
| --- | ---: | ---: | ---: |
| CDP `getFullAXTree` JSON | 237,814 | baseline | - |
| Raw HTML | 12,177 | -94.9% | - |
| `snap` (full compressed) | 3,168 | -98.7% | baseline |
| `snap -i` (interactive only) | 1,370 | -99.4% | -56.8% |
| `fill` diff (right after `snap -i`) | 77 | -100.0% | -97.6% |
| `click` diff (form submit) | 142 | -99.9% | -95.5% |

- Cold start (`--port 0`): `177.5 ms`; warm `open`: `92.0 ms`
- 4 sequential CLI calls vs single `run` pipeline: `566.8 ms` vs `366.4 ms`
- MCP schema size: `--native` 12 tools (`26,400` chars), `--slim` 4 tools (`4,594` chars)

This synthetic page runs over loopback and has a small, predictable DOM. Pages where most of the tree changes at once trigger a full-snapshot fallback instead of a short diff.

## Local fixtures (`benchmarks/local_fixtures.py`, larger pages)

The fixture pages under `benchmarks/fixtures/` are self-contained HTML with inline CSS and JavaScript and no external requests. The script serves them over loopback, starts an isolated Chrome instance in a temporary `CHROME_CDP_HOME`, and measures payload sizes per fixture. It clears the ref cache before every fixture so ref ids and output sizes do not depend on earlier navigations.

```bash
uv run python benchmarks/local_fixtures.py
uv run python benchmarks/local_fixtures.py --check
```

`--rounds` (default 3) repeats the measurements and reports the median. `--json PATH` writes the aggregated result. `--check` exits nonzero when the dashboard snapshot-to-raw ratio exceeds `0.25` or the dashboard click diff exceeds 10 percent of the full snapshot. It uses those two dashboard thresholds because a single text change is a much larger fraction of the smaller shadow, frame, and canvas pages.

The table gives medians from three rounds on Chrome 158.0.8127.107 on 2026-12-09. Raw HTML is in bytes. CLI output is in characters. The `diff/full` ratio uses the full snapshot after the click.

| Fixture | Raw HTML | `open --snap --stats` | snap/raw | `snap -i --stats` | `text --markdown` | click diff | diff/full |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dashboard | 53,888 | 7,820 | 14.5% | 2,032 | 4,269 | 108 | 1.4% |
| shadow | 3,173 | 611 | 19.3% | 311 | 287 | 78 | 14.1% |
| frames | 1,338 | 764 | 57.1% | 474 | 259 | 111 | 15.6% |
| canvas | 5,803 | 642 | 11.1% | 378 | 143 | 120 | 32.9% |

## Public websites (`benchmarks/real_sites.py`)

Start the dedicated instance before running the script:

```bash
uv run chrome-cdp start bench-pub --port 0 --viewport 1280x800
uv run python benchmarks/real_sites.py --instance bench-pub --rounds 3
```

The script needs network access and a running instance. It exits with status 2 if `bench-pub` is unavailable and clears the instance snapshot cache between rounds. `--json` prints results after the progress messages. Use `--out PATH` for a standalone JSON file.

The results are medians from three rounds on Chrome 158 (`1280x800`) on 2026-12-07. Live sites change over time.

| Site | Pass | Raw AX JSON | HTML | `snap` (vs AX) | `snap -i` | Action diff | `snap` p50 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Hacker News (page 1 to 2) | 3/3 | 636,248 | 32,903 | 11,143 (-98.2%) | 5,879 | 11,068 (fallback) | 29 ms |
| Playwright TodoMVC (Unicode) | 3/3 | 15,046 | 963 | 317 (-97.9%) | 181 | 139 | 6 ms |
| SauceDemo (login, sort, cart) | 3/3 | 96,788 | 18,563 | 2,327 (-97.6%) | 1,186 | 134 | 11 ms |
| MDN `IntersectionObserver` | 3/3 | 1,335,623 | 73,060 | 31,717 (-97.6%) | 17,813 | 248 (search) | 62 ms |
| GitHub `astral-sh/ruff` Issues | 3/3 | 708,504 | 327,017 | 14,337 (-98.0%) | 7,871 | 3,487 | 55 ms |
| Excalidraw Canvas + MDN Shadow | 3/3 | 92,359 | 61,604 | 1,902 (-97.9%) | 1,307 | 467 | 9 ms |

`benchmarks/real_sites.py` also includes a 7th scenario checking canvas and `shot --som` detection inside the ECharts editor's blank-`src` iframe.
