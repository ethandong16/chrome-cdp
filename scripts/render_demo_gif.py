#!/usr/bin/env python3
"""Render a captured chrome-cdp demo transcript into an animated GIF.

The input is plain terminal text, normally ``docs/demo.log`` written by
``bash scripts/demo.sh > docs/demo.log 2>&1``. The script wraps each line to a
fixed column count, then draws frames with ImageMagick on a dark terminal-style
background. Frames reveal progressively more lines and scroll once the
transcript is taller than the viewport, so the result reads like a terminal
session. The final frame is held for two seconds.

Only the Python standard library is used. ImageMagick must be installed. This
machine has no DejaVu Sans Mono, so the default font is JetBrainsMono-NF-Regular
with a fallback chain behind it. ImageMagick 7 warns that ``convert`` is
deprecated in favor of ``magick``; ``convert`` works here and is used first,
with ``magick`` as a fallback.

    python3 scripts/render_demo_gif.py
    python3 scripts/render_demo_gif.py --input docs/demo.log --output docs/demo.gif
"""

from __future__ import annotations

import argparse
import math
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# Layout constants, in pixels unless noted.
PAD_X = 26
PAD_TOP = 16
PAD_BOTTOM = 20
BAR_HEIGHT = 36
VIEWPORT_LINES = 34
MAX_FRAMES = 56
FRAME_DELAY = 7  # hundredths of a second between reveal frames
HOLD_DELAY = 200  # hundredths of a second on the final frame
MAX_BYTES = 2 * 1024 * 1024

BACKGROUND = "#0f1216"
BAR_COLOR = "#171b21"
TEXT_COLOR = "#d7dce5"
DIM_COLOR = "#7c8798"
DOT_COLORS = ("#e0655f", "#e0b45f", "#5fb87a")

# Fonts are tried in order; the first one ImageMagick knows about is used.
# JetBrainsMono-NF-Regular is the preferred face on this machine; DejaVu Sans
# Mono is listed first only for portability to hosts that ship it.
FONT_CANDIDATES = (
    "JetBrainsMono-NF-Regular",
    "DejaVu-Sans-Mono",
    "Liberation-Mono",
    "Adwaita-Mono",
    "Noto-Sans-Mono-Regular",
    "iA-Writer-Mono-S-Regular",
    "MesloLGL-Nerd-Font-Mono-Regular",
)


def find_imagemagick() -> list[str]:
    """Return the ImageMagick command prefix, preferring ``convert``."""
    for name in ("convert", "magick"):
        binary = shutil.which(name)
        if binary is not None:
            return [binary]
    raise SystemExit("error: neither 'convert' nor 'magick' was found on PATH")


def run_imagemagick(args: list[str]) -> str:
    """Run ImageMagick with ``args`` and return stdout."""
    proc = subprocess.run(
        [*find_imagemagick(), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise SystemExit(f"error: ImageMagick failed\n{proc.stderr.strip()}")
    return proc.stdout


def list_fonts() -> str:
    """Return the raw output of ``-list font``."""
    return run_imagemagick(["-list", "font"])


def pick_font(available: str) -> str:
    """Return the first candidate font that ImageMagick reports."""
    names = {
        line.split("Font:", 1)[1].strip()
        for line in available.splitlines()
        if line.strip().startswith("Font:")
    }
    for candidate in FONT_CANDIDATES:
        if candidate in names:
            return candidate
    raise SystemExit(
        "error: no usable monospace font found; install JetBrains Mono, DejaVu Sans Mono, "
        "or Liberation Mono"
    )


def measure(text: str, font: str, pointsize: int, spacing: int = 0) -> tuple[int, int]:
    """Return the pixel width and height of ``text`` rendered in ``font``."""
    out = run_imagemagick(
        [
            "-font",
            font,
            "-pointsize",
            str(pointsize),
            "-interline-spacing",
            str(spacing),
            "label:" + text,
            "-format",
            "%w %h",
            "info:",
        ]
    ).split()
    return int(out[0]), int(out[1])


def wrap_lines(text: str, cols: int) -> list[str]:
    """Wrap ``text`` to ``cols`` columns, preserving leading indentation."""
    wrapped: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line:
            wrapped.append("")
            continue
        indent = len(line) - len(line.lstrip(" "))
        body = line[indent:]
        width = max(8, cols - indent)
        while len(body) > width:
            cut = body.rfind(" ", 0, width + 1)
            if cut <= 0:
                cut = width
            wrapped.append(" " * indent + body[:cut].rstrip())
            body = body[cut:].lstrip()
            indent = min(indent + 2, cols // 2)
            width = max(8, cols - indent)
        wrapped.append(" " * indent + body)
    while wrapped and not wrapped[-1]:
        wrapped.pop()
    return wrapped


def frame_counts(total: int, max_frames: int) -> list[int]:
    """Return how many lines are visible in each frame."""
    start = min(6, total)
    if total <= start:
        return [total]
    step = max(1, math.ceil((total - start) / max(1, max_frames - 1)))
    counts = list(range(start, total, step))
    counts.append(total)
    return sorted(set(counts))


def draw_frame(
    lines: list[str],
    visible: int,
    *,
    font: str,
    pointsize: int,
    width: int,
    height: int,
    line_height: int,
    text_top: int,
    out_path: Path,
    tmp_dir: Path,
) -> None:
    """Render one frame with the last ``visible`` lines inside the viewport."""
    viewport = max(1, (height - text_top - PAD_BOTTOM) // line_height)
    start = max(0, visible - viewport)
    window = lines[start:visible]
    padded = window + [""] * (viewport - len(window))
    text_file = tmp_dir / "frame.txt"
    text_file.write_text("\n".join(padded) + "\n", encoding="utf-8")

    bar_center = BAR_HEIGHT // 2
    args = [
        "-size",
        f"{width}x{height}",
        f"xc:{BACKGROUND}",
        "-fill",
        BAR_COLOR,
        "-draw",
        f"rectangle 0,0 {width - 1},{BAR_HEIGHT - 1}",
    ]
    for index, color in enumerate(DOT_COLORS):
        center_x = 20 + index * 18
        args += [
            "-fill",
            color,
            "-draw",
            f"circle {center_x},{bar_center} {center_x},{bar_center + 5}",
        ]
    args += [
        "-font",
        font,
        "-pointsize",
        "13",
        "-fill",
        DIM_COLOR,
        "-gravity",
        "northwest",
        "-annotate",
        f"+72+{bar_center - 5}",
        "chrome-cdp demo",
        "-pointsize",
        str(pointsize),
        "-fill",
        TEXT_COLOR,
        "-interline-spacing",
        str(line_height - pointsize),
        "-annotate",
        f"+{PAD_X}+{text_top}",
        "@" + str(text_file),
        "-depth",
        "8",
        str(out_path),
    ]
    run_imagemagick(args)


def build_gif(frames: list[Path], output: Path, colors: int) -> int:
    """Assemble PNG frames into a looping GIF and return its byte size."""
    args: list[str] = []
    for index, frame in enumerate(frames):
        delay = HOLD_DELAY if index == len(frames) - 1 else FRAME_DELAY
        # Every frame is a full-size redraw, so clear the previous frame first.
        # Without this, optimized layers stack on top of each other and the text
        # smears. ``-layers Optimize`` is intentionally avoided for the same
        # reason: it emits partial frames with no dispose method.
        args += ["-delay", str(delay), "-dispose", "previous", str(frame)]
    args += ["-loop", "0", "-colors", str(colors), str(output)]
    run_imagemagick(args)
    return output.stat().st_size


def render(
    input_path: Path,
    output_path: Path,
    width: int,
    cols: int,
) -> tuple[int, int, int, int]:
    """Render the transcript and return (frames, width, height, bytes)."""
    text = input_path.read_text(encoding="utf-8")
    lines = wrap_lines(text.expandtabs(4), cols)
    if not lines:
        raise SystemExit(f"error: {input_path} is empty")

    font = pick_font(list_fonts())
    probe_cols = min(cols, 20)
    probe_width, _ = measure("M" * probe_cols, font, 100)
    advance = probe_width / probe_cols / 100.0
    usable = width - 2 * PAD_X
    pointsize = max(8, min(40, int(usable / (cols * advance))))
    width = round(cols * advance * pointsize) + 2 * PAD_X
    _, two_line_height = measure("Mg\nMg", font, pointsize)
    line_height = max(pointsize + 4, round(two_line_height / 2))
    text_top = BAR_HEIGHT + PAD_TOP
    viewport = min(len(lines), VIEWPORT_LINES)
    height = text_top + viewport * line_height + PAD_BOTTOM

    output_path.parent.mkdir(parents=True, exist_ok=True)
    counts = frame_counts(len(lines), MAX_FRAMES)
    attempts = ((64, counts), (48, counts[::2] or counts), (32, counts[::3] or counts))
    tmp_dir = Path(tempfile.mkdtemp(prefix="chrome-cdp-gif-"))
    try:
        frames: list[Path] = []
        for index, visible in enumerate(counts):
            frame_path = tmp_dir / f"frame-{index:03d}.png"
            draw_frame(
                lines,
                visible,
                font=font,
                pointsize=pointsize,
                width=width,
                height=height,
                line_height=line_height,
                text_top=text_top,
                out_path=frame_path,
                tmp_dir=tmp_dir,
            )
            frames.append(frame_path)

        size = 0
        for colors, selected in attempts:
            chosen = [frames[counts.index(value)] for value in selected]
            size = build_gif(chosen, output_path, colors)
            if size <= MAX_BYTES:
                return len(chosen), width, height, size
        raise SystemExit(f"error: {output_path} is {size} bytes, above the {MAX_BYTES} byte budget")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", default="docs/demo.log", help="captured terminal text")
    parser.add_argument("--output", default="docs/demo.gif", help="GIF to write")
    parser.add_argument("--width", type=int, default=960, help="output width in pixels")
    parser.add_argument("--cols", type=int, default=96, help="wrap width in columns")
    args = parser.parse_args(argv)

    if args.width < 320:
        parser.error("--width must be at least 320")
    if args.cols < 20:
        parser.error("--cols must be at least 20")

    input_path = Path(args.input)
    if not input_path.is_file():
        print(f"error: input file not found: {input_path}", file=sys.stderr)
        print("run: bash scripts/demo.sh > docs/demo.log 2>&1", file=sys.stderr)
        return 2

    frames, width, height, size = render(input_path, Path(args.output), args.width, args.cols)
    print(f"wrote {args.output}: {width}x{height}, {frames} frames, {size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
