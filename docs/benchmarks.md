# Benchmarks

Use these scripts to reproduce payload size and latency measurements on your own machine. The results below come from one Linux machine; browser versions and hardware affect the numbers.

## Synthetic dashboard (`benchmarks/compare.py`)

This benchmark serves an operations dashboard over loopback. It uses 30 rows by default. The CLI timings include Python startup and imports. The four commands and the single pipeline both open the page, fill the search field, click Filter, and read the result. The script checks that both workflows return the expected text.

Run the script with Google Chrome, Chromium, Brave, or Microsoft Edge installed:

```bash
uv run python benchmarks/compare.py
uv run python benchmarks/compare.py --rows 1000 --warmup 1 --rounds 5 --json
```

By default, `--rounds` runs one measured round. Use `--warmup` to discard initial rounds before computing the median.

The snapshot timings start after the browser connection opens and include rendering the text and updating the reference cache. The script times a full snapshot, a snapshot of the form, and a snapshot of its submit button separately. These measurements use different starting cache states. Compare the same operation across versions.

The following results came from the 30-row dashboard on Chrome 158.0.8127.107.

| Payload | Characters | Compared with raw AX | Compared with full snapshot |
| --- | ---: | ---: | ---: |
| CDP `getFullAXTree` JSON | 237,814 | Baseline | — |
| Raw HTML | 12,177 | -94.9% | — |
| `snap` (full compressed) | 3,168 | -98.7% | Baseline |
| `snap -i` (interactive only) | 1,370 | -99.4% | -56.8% |
| `fill` diff (right after `snap -i`) | 77 | -100.0% | -97.6% |
| `click` diff (form submit) | 142 | -99.9% | -95.5% |

- Cold start (`--port 0`): `177.5 ms`; warm `open`: `92.0 ms`.
- Four sequential CLI calls compared with one `run` pipeline: `566.8 ms` compared with `366.4 ms`.

The script also measures the current tool definitions, including annotations, with Python’s default `json.dumps` formatting. The 12 tools in `--native` use 27,782 characters. The four tools in `--slim` use 4,891. These counts exclude the JSON-RPC envelope.

This synthetic page runs over loopback and has a small, predictable DOM. When most of a page’s accessibility tree changes at once, `chrome-cdp` returns a full snapshot instead of a short diff.

## Local fixtures (`benchmarks/local_fixtures.py`)

The fixture pages in `benchmarks/fixtures/` are self-contained HTML files with inline CSS and JavaScript and no external network requests. The script serves them over loopback, starts an isolated Chrome instance in a temporary `CHROME_CDP_HOME`, and measures payload sizes for each fixture. It clears the reference cache before each fixture so reference IDs and output sizes don’t depend on earlier navigations.

```bash
uv run python benchmarks/local_fixtures.py
uv run python benchmarks/local_fixtures.py --check
```

- `--rounds` (three by default) repeats the measurements and reports the median.
- `--json PATH` writes the aggregated results to a JSON file.
- `--check` exits with a nonzero status if the dashboard snapshot-to-raw ratio exceeds `0.25` or the dashboard click diff exceeds 10% of the full snapshot. Only the dashboard uses those thresholds because a single text change makes up a much larger share of the smaller shadow, frame, and canvas fixtures.

The table reports medians from three rounds on Chrome 158.0.8127.107 on December 9, 2026. Raw HTML is measured in bytes, and CLI output is measured in characters. The `diff/full` ratio uses the full snapshot after the click.

| Fixture | Raw HTML (bytes) | `open --snap --stats` | Snapshot/raw | `snap -i --stats` | `text --markdown` | Click diff | Diff/full |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dashboard | 53,888 | 7,820 | 14.5% | 2,032 | 4,269 | 108 | 1.4% |
| shadow | 3,173 | 611 | 19.3% | 311 | 287 | 78 | 14.1% |
| frames | 1,338 | 764 | 57.1% | 474 | 259 | 111 | 15.6% |
| canvas | 5,803 | 642 | 11.1% | 378 | 143 | 120 | 32.9% |

## Public websites (`benchmarks/real_sites.py`)

This benchmark requires network access and a running dedicated instance. Start the instance before running the script:

```bash
uv run chrome-cdp start bench-pub --port 0 --viewport 1280x800
uv run python benchmarks/real_sites.py --instance bench-pub --rounds 3
```

The script exits with status 2 if `bench-pub` isn’t running and clears the instance’s snapshot cache between rounds. `--json` prints JSON results after the progress messages. Use `--out PATH` to write a standalone JSON file.

The table reports medians from three rounds on Chrome 158 (`1280x800`) on December 7, 2026. Live websites change over time.

| Site | Pass | Raw AX JSON | HTML | `snap` (compared with AX) | `snap -i` | Action diff | `snap` p50 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Hacker News (page 1 to 2) | 3/3 | 636,248 | 32,903 | 11,143 (-98.2%) | 5,879 | 11,068 (fallback) | 29 ms |
| Playwright TodoMVC (Unicode) | 3/3 | 15,046 | 963 | 317 (-97.9%) | 181 | 139 | 6 ms |
| SauceDemo (sign-in, sort, cart) | 3/3 | 96,788 | 18,563 | 2,327 (-97.6%) | 1,186 | 134 | 11 ms |
| MDN `IntersectionObserver` | 3/3 | 1,335,623 | 73,060 | 31,717 (-97.6%) | 17,813 | 248 (search) | 62 ms |
| GitHub `astral-sh/ruff` Issues | 3/3 | 708,504 | 327,017 | 14,337 (-98.0%) | 7,871 | 3,487 | 55 ms |
| Excalidraw Canvas + MDN Shadow | 3/3 | 92,359 | 61,604 | 1,902 (-97.9%) | 1,307 | 467 | 9 ms |

`benchmarks/real_sites.py` also includes a seventh scenario that checks canvas detection and `shot --som` inside the ECharts editor’s blank-`src` iframe.
