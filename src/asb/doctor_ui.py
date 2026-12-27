"""Scrollback and interactive review for live and saved diagnoses."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from rich.console import Console
from rich.text import Text

from asb.doctor_report import ASSESSMENTS
from asb.terminal_ui import (
    Click,
    TypedText,
    bracketed_paste,
    draw_frame,
    inline_height,
    interactive_screen,
    output_size,
    read_frame_event,
    supports_interactive_screen,
)
from asb.theme import ACCENT, GOOD, INFO, INK, MUTED, SELECTION, WARN, heading, hints

STYLES = {
    "Update": WARN,
    "Review": INFO,
    "Context": MUTED,
    "Gap": WARN,
    "Policy": INFO,
    "Verify": WARN,
    "Overlap": MUTED,
    "Effective": GOOD,
    "Pass": GOOD,
    "Skip": MUTED,
}
ORDER = {"fail": 0, "unknown": 1, "advice": 2, "pass": 3, "na": 4}


def lines(value, width, style=INK):
    return list(Text(value, style).wrap(Console(), width, overflow="fold"))


def context(report, saved):
    date = (
        datetime.fromisoformat(report["checked_at"])
        .astimezone()
        .strftime("%d %b %Y %H:%M %Z")
    )
    return "  ·  ".join(
        [
            report["machine"],
            report["backend"].capitalize(),
            report["location"],
            ("Saved " if saved else "") + date,
        ]
    )


def ordered(report):
    return sorted(
        report["checks"],
        key=lambda r: (
            ORDER[r["status"]],
            r["assessment"] != "Update",
            r["topic"] == "Readiness",
        ),
    )


def headline(report):
    counts = report["counts"]
    return Text.assemble(
        (report["outcome"], f"bold {WARN if report['exit_code'] else GOOD}"),
        (
            f"  ·  {counts.get('pass', 0)} passed · {counts.get('advice', 0)} advisory"
            f"  ·  {counts.get('unknown', 0)} unverified",
            INK,
        ),
    )


def detail(row, width):
    block = lines(row["title"], width, f"bold {INK}")
    source = f"CIS {row['cis']}" if row.get("cis") else row["topic"]
    block += lines(f"{source}   ·   {row['rule']}", width, MUTED)
    if row.get("upstream"):
        block += lines(
            f"Upstream {row['upstream']}   ·   ASB {row['status']}", width, INFO
        )
    block += [Text(), Text("Observed", f"bold {ACCENT}")]
    block += lines(row["evidence"], width)
    if row["action"]:
        block += [Text(), Text("Next step", f"bold {ACCENT}")]
        block += lines(row["action"], width)
    return block


def summary(console, report, saved, details):
    console.print(heading("Machine doctor"))
    console.print(Text(context(report, saved), MUTED))
    console.print(headline(report))
    rows = ordered(report)
    runtime = next(
        (r for r in rows if r["rule"] == "runtime" and "versions" in r), None
    )
    shown = set()
    for row in rows:
        if row["status"] not in ("fail", "unknown"):
            continue
        key = row["action"] if row["status"] == "unknown" else row["rule"]
        if row["assessment"] == "Update":
            key = row["title"]
        if key in shown:
            continue
        shown.add(key)
        prefix = "!  " if row["status"] == "fail" else "?  "
        console.print(Text(prefix + row["title"], f"bold {WARN}"))
        if row["status"] == "fail":
            console.print(Text("   " + row["evidence"], INK))
        if runtime and "Node.js" in row["title"]:
            console.print(Text("   " + runtime["evidence"], INK))
        console.print(Text("   " + row["action"], INK))
    facts = []
    verified = {row["rule"]: row for row in rows if row["status"] == "pass"}
    if "apt.security" in verified and "apt.routine" in verified:
        facts.append("Ubuntu packages current")
    if "firewall" in verified:
        facts.append("SSH ingress only")
    if "docker.ports" in verified:
        facts.append("No published ports")
    if facts:
        console.print(Text("✓  " + "  ·  ".join(facts), GOOD))
    if "updates" in verified:
        console.print(Text("   OpenClaw · " + verified["updates"]["evidence"], INK))
    advice = [r for r in rows if r["status"] == "advice" and "cis" not in r]
    if advice:
        console.print(heading("Recommendations"))
    for row in advice:
        console.print(
            Text.assemble(
                ("  " + row["title"], f"bold {INFO}"), (" · " + row["evidence"], INK)
            )
        )
        if row["action"]:
            console.print(Text("    " + row["action"], INK))
    if report.get("benchmark"):
        counts = Counter(r["upstream"] for r in rows if "cis" in r)
        console.print(heading("Hardening review"))
        console.print(
            Text(
                f"{counts['fail']} failed rules  ·  {counts['pass']} passed"
                f"  ·  {counts['notapplicable']} inapplicable",
                INK,
            )
        )
        labels = Counter(
            r["assessment"] for r in rows if "cis" in r and r["upstream"] == "fail"
        )
        for label, n in labels.items():
            console.print(
                Text.assemble(
                    (f"  {n:>3}  {label:<10}", STYLES[label]), (ASSESSMENTS[label], INK)
                )
            )
    if details:
        for row in rows:
            console.print()
            console.print(Text(row["assessment"], STYLES[row["assessment"]]))
            for line in detail(row, min(console.width, 91)):
                console.print(line)
            console.print(Text(row["source"], MUTED))
    else:
        console.print(
            Text(
                "Use --last --review to explore or --last --details for evidence.", INFO
            )
        )


def review_items(report):
    """Combine the native audit and lint notices about the same runtime patch."""
    rows = ordered(report)
    runtime = next(
        (r for r in rows if r["rule"] == "runtime" and "versions" in r), None
    )
    items = []
    patch = None
    for row in rows:
        if row["topic"] == "OpenClaw" and row["assessment"] == "Update":
            if patch is not None:
                patch["rule"] += ", " + row["rule"]
                patch["upstream"] += ", " + row["upstream"]
                continue
            patch = row.copy()
            if runtime:
                patch["evidence"] += " " + runtime["evidence"]
            row = patch
        items.append(row)
    return items


@dataclass
class View:
    report: dict
    saved: bool = True

    def __post_init__(self):
        self.items = review_items(self.report)
        groups = {}
        for row in self.items:
            groups.setdefault(row["topic"], []).append(row)
        self.topics = [
            dict(
                title=title,
                rows=rows,
                why=rows[0]["title"] + " · " + rows[0]["evidence"],
                action=rows[0]["action"],
            )
            for title, rows in groups.items()
        ]
        self.filters = [
            "All",
            *[
                label
                for label in ASSESSMENTS
                if any(r["assessment"] == label for r in self.items)
            ],
        ]

    topic: int | None = None
    opened: bool = False
    filter_index: int = 0
    query: str = ""
    pos: int = 0
    top: int = 0
    offset: int = 0
    previous: tuple = (0, 0, 0, "")

    @property
    def category(self):
        return self.filters[self.filter_index]

    def rows(self):
        if self.topic is None and not self.filter_index and not self.query:
            return self.topics
        source = self.items if self.topic is None else self.topics[self.topic]["rows"]
        words = self.query.casefold().split()

        def matches(text):
            return all(word in text.casefold() for word in words)

        result = [
            row
            for row in source
            if (not self.filter_index or row["assessment"] == self.category)
            and matches(" ".join(map(str, row.values())))
        ]
        if words:
            result.sort(key=lambda row: not matches(row["title"] + " " + row["rule"]))
        return result

    def reset(self):
        self.pos = self.top = self.offset = 0

    def change(self, event, hit, limit):
        rows = self.rows()
        if event == "cancel" or event == "left":
            if self.opened:
                self.opened = False
                self.offset = 0
            elif self.query:
                self.query = ""
                self.reset()
            elif self.filter_index:
                self.filter_index = 0
                self.reset()
            elif self.topic is not None:
                self.topic = None
                self.pos, self.top, self.filter_index, self.query = self.previous
            else:
                return False
        elif event in ("up", "down"):
            delta = 1 if event == "down" else -1
            if self.opened:
                self.offset = max(0, min(self.offset + delta, limit))
            elif rows:
                self.pos = max(0, min(self.pos + delta, len(rows) - 1))
        elif self.opened:
            if event in ("next", "previous") and rows:
                self.pos = (self.pos + (1 if event == "next" else -1)) % len(rows)
                self.offset = 0
        elif event in ("next", "previous"):
            self.filter_index = (
                self.filter_index + (1 if event == "next" else -1)
            ) % len(self.filters)
            self.reset()
        elif isinstance(event, TypedText) or event == "backspace":
            if event == "backspace":
                self.query = self.query[:-1]
            else:
                self.query = (self.query + event.value)[:42]
            self.reset()
        elif rows and (event in ("activate", "right") or isinstance(event, Click)):
            if isinstance(event, Click):
                if event.y not in hit or not 1 <= event.x <= hit[event.y][1]:
                    return True
                self.pos = hit[event.y][0]
            if rows is self.topics:
                self.previous = (self.pos, self.top, self.filter_index, self.query)
                self.topic = self.pos
                self.reset()
            else:
                self.opened = True
        return True

    def render(self, w, h):
        hit = {}
        if w < 72 or h < 16:
            return [Text("Resize to 72 x 16   [Esc] Back", WARN)], hit, 0
        rows = self.rows()
        name = (
            "Machine doctor" if self.topic is None else self.topics[self.topic]["title"]
        )
        body = [heading(name), Text(context(self.report, self.saved), MUTED), Text()]
        if self.opened:
            row = rows[self.pos]
            title = row["assessment"]
            state = row["status"].capitalize()
            body.append(
                Text.assemble(
                    (f"{title}   ", f"bold {STYLES[title]}"),
                    (f"{state}   ·   {self.pos + 1} of {len(rows)}", MUTED),
                )
            )
            block = detail(row, min(w - 2, 91))
            n = h - len(body) - 3
            limit = max(0, len(block) - n)
            self.offset = min(self.offset, limit)
            body.extend(block[self.offset : self.offset + n])
            foot = hints(("Tab", "Next"), ("Shift-Tab", "Previous"), ("Esc", "Back"))
            if limit:
                foot.append("   [↑↓] Scroll", INFO)
            return footer(body, foot, h), hit, limit
        if rows is self.topics:
            body.append(headline(self.report))
            first = self.items[0]
            if first["status"] in ("fail", "unknown"):
                prefix = "!  " if first["status"] == "fail" else "?  "
                body.append(Text(prefix + first["title"], f"bold {WARN}"))
                if h >= 20:
                    body.extend(lines(first["action"], min(90, w - 2))[:2])
            if self.report.get("benchmark") and h >= 20:
                failed = sum(r.get("upstream") == "fail" for r in self.items)
                body.append(Text(f"Hardening review  ·  {failed} failed rules", MUTED))
            body.append(Text())
        count = f"{self.pos + 1 if rows else 0}/{len(rows)}"
        if rows is self.topics:
            caption = "Review by topic"
        elif self.query:
            caption = f"{self.category}  ·  Search  {self.query}"
        else:
            caption = f"Checks  ·  {self.category}"
        body.append(Text.assemble((caption, f"bold {ACCENT}"), ("   " + count, MUTED)))
        if self.filter_index and h >= 20:
            body.extend(lines(ASSESSMENTS[self.category], min(92, w - 2), MUTED))
        # Reserve a preview at larger sizes while preserving list navigation.
        preview = []
        if h >= 24 and rows:
            item = rows[self.pos]
            preview = [
                Text(),
                *lines(item.get("why", item.get("evidence")), min(90, w - 2)),
            ]
            if h >= 30 and item["action"]:
                preview.extend(
                    [
                        Text(),
                        Text("Next step", f"bold {ACCENT}"),
                        *lines(item["action"], min(90, w - 2)),
                    ]
                )
        preview = preview[: max(0, h - len(body) - 7)]
        capacity = max(1, h - len(body) - 3 - len(preview))
        self.top = max(0, min(self.top, self.pos, len(rows) - capacity))
        self.top = max(self.top, self.pos - capacity + 1)
        if not rows:
            body.append(
                Text("No matching checks. Press Esc to clear the filter.", WARN)
            )
        for i in range(self.top, min(self.top + capacity, len(rows))):
            row = rows[i]
            selected = self.pos == i
            line = Text(" ▸ " if selected else "   ", f"bold {GOOD}")
            if rows is self.topics:
                n = len(row["rows"])
                flags = sum(r["status"] in ("fail", "unknown") for r in row["rows"])
                line.append(f"{row['title']:<30}", INK)
                line.append(f"{n:>3} checks ", MUTED)
                if flags:
                    line.append(f"  !  {flags} to address", WARN)
                elif any(r["status"] == "advice" for r in row["rows"]):
                    line.append("   Review", INFO)
            else:
                label = row["assessment"]
                line.append(f"{label:<11}", STYLES[label])
                if "cis" in row:
                    line.append(f"{row['cis']:<17} ", MUTED)
                line.append(row["title"], INK)
            line.pad_right(max(0, min(w - 1, 90) - line.cell_len))
            if selected:
                line.stylize(f"bold on {SELECTION}")
            hit[len(body) + 1] = (i, min(w - 1, line.cell_len))
            body.append(line)
        body.extend(preview)
        back = (
            "Clear"
            if self.query or self.filter_index
            else "Back"
            if self.topic is not None
            else "Close"
        )
        actions = [("↑↓", "Move"), ("Enter", "Review")]
        actions.append(("Tab", "Filter"))
        foot = hints(*actions, ("Esc", back))
        foot.append("   Type to find" if w >= 76 else "   Type", MUTED)
        return footer(body, foot, h), hit, 0


def footer(body, foot, h):
    return body[: h - 3] + [Text()] * (h - 2 - len(body[: h - 3])) + [foot]


def explore(console, report, saved=True):
    if not supports_interactive_screen():
        return False
    view = View(report, saved)
    with bracketed_paste(), interactive_screen() as fd:
        while True:
            size = output_size()
            frame, hit, limit = view.render(size.columns, inline_height(size.lines))
            draw_frame(console, frame, size)
            event = read_frame_event(fd, size, text=True)
            if size != output_size():
                continue
            if (size.columns < 72 or size.lines < 16) and event != "cancel":
                continue
            if not view.change(event, hit, limit):
                break

    return True
