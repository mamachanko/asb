"""Rich primitives for the ASB terminal. Geometry uses displayed cells."""

from rich.text import Text

ACCENT = "#c5a1ff"
GOOD = "#9ae79e"
INFO = "#65d8ff"
WARN = "#ffbe75"
DANGER = "#ff918e"
INK = "#e9f4f4"
MUTED = "#9bb6bd"
EDGE = "#49616d"
SELECTION = "#152b33"
SURFACE = "#31434e"


def heading(title: str) -> Text:
    return Text.assemble(
        ("asb", f"bold {ACCENT}"), ("  /  ", MUTED), (title, f"bold {INK}")
    )


def hints(*pairs: tuple[str, str]) -> Text:
    line = Text()
    for key, action in pairs:
        if line:
            line.append("   ")
        line.append(f"[{key}]", f"bold {INFO}")
        line.append(f" {action}", MUTED)
    return line


def button(label: str, focused: bool, color: str = GOOD) -> Text:
    style = f"bold black on {color}" if focused else f"bold {INK} on {SURFACE}"
    return Text(f" {label} ", style)
