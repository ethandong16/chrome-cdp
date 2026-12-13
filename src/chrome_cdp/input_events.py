"""Coordinate, key-chord, and mouse button parsing helpers for CDP input."""

from __future__ import annotations

from . import targets

BUTTON_MASKS = {"left": 1, "right": 2, "middle": 4}

# Canonical lowercase key name -> (key, code, windowsVirtualKeyCode, text)
_SPECIAL_KEYS: dict[str, tuple[str, str, int, str]] = {
    "enter": ("Enter", "Enter", 13, "\r"),
    "return": ("Enter", "Enter", 13, "\r"),
    "tab": ("Tab", "Tab", 9, ""),
    "escape": ("Escape", "Escape", 27, ""),
    "esc": ("Escape", "Escape", 27, ""),
    "backspace": ("Backspace", "Backspace", 8, ""),
    "delete": ("Delete", "Delete", 46, ""),
    "del": ("Delete", "Delete", 46, ""),
    "insert": ("Insert", "Insert", 45, ""),
    "space": (" ", "Space", 32, " "),
    " ": (" ", "Space", 32, " "),
    "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
    "up": ("ArrowUp", "ArrowUp", 38, ""),
    "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
    "down": ("ArrowDown", "ArrowDown", 40, ""),
    "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
    "left": ("ArrowLeft", "ArrowLeft", 37, ""),
    "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
    "right": ("ArrowRight", "ArrowRight", 39, ""),
    "home": ("Home", "Home", 36, ""),
    "end": ("End", "End", 35, ""),
    "pageup": ("PageUp", "PageUp", 33, ""),
    "pagedown": ("PageDown", "PageDown", 34, ""),
    "capslock": ("CapsLock", "CapsLock", 20, ""),
    "contextmenu": ("ContextMenu", "ContextMenu", 93, ""),
}
for _fn in range(1, 13):
    _SPECIAL_KEYS[f"f{_fn}"] = (f"F{_fn}", f"F{_fn}", 111 + _fn, "")

_MODIFIER_BITS = {
    "alt": 1,
    "option": 1,
    "control": 2,
    "ctrl": 2,
    "meta": 4,
    "cmd": 4,
    "command": 4,
    "super": 4,
    "shift": 8,
}


class BrowserError(targets.TargetError):
    """Raised when a high-level browser action fails."""


def parse_xy(spec: str) -> tuple[float, float]:
    """Parse an ``X,Y`` or ``XxY`` coordinate string."""
    parts = [p.strip() for p in spec.replace("x", ",").replace("X", ",").split(",")]
    if len(parts) != 2:
        raise BrowserError(f"invalid coordinates {spec!r}: expected X,Y (e.g. 420,310)")
    try:
        return float(parts[0]), float(parts[1])
    except ValueError as exc:
        raise BrowserError(f"invalid coordinates {spec!r}: expected numbers") from exc


def parse_key_chord(spec: str) -> tuple[str, str, int, str, int]:
    """Parse a key chord like ``Control+Shift+a`` or ``Enter`` into CDP key fields."""
    raw = spec.strip()
    if not raw:
        raise BrowserError("key specification cannot be empty")
    tokens = [raw] if raw == "+" else [t.strip() for t in raw.split("+") if t.strip()]
    if not tokens:
        raise BrowserError(f"invalid key chord {spec!r}")

    modifiers = 0
    for mod in tokens[:-1]:
        bit = _MODIFIER_BITS.get(mod.lower())
        if bit is None:
            raise BrowserError(f"unknown key modifier {mod!r} in {spec!r}")
        modifiers |= bit

    main = tokens[-1]
    special = _SPECIAL_KEYS.get(main.lower())
    if special is not None:
        key, code, vk, text = special
        if modifiers & (1 | 2 | 4):
            text = ""
        return key, code, vk, text, modifiers

    if len(main) == 1:
        upper = main.upper()
        if "A" <= upper <= "Z":
            vk = ord(upper)
            code = f"Key{upper}"
        elif "0" <= main <= "9":
            vk = ord(main)
            code = f"Digit{main}"
        else:
            vk = ord(main)
            code = ""
        if modifiers & (1 | 2 | 4):
            text = ""
        elif "A" <= upper <= "Z" and modifiers & 8:
            text = upper
        else:
            text = main
        return main, code, vk, text, modifiers

    return main, main, 0, "", modifiers
