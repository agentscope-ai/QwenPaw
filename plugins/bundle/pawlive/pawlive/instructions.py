# -*- coding: utf-8 -*-
"""The visual planner's line protocol. Only validated commands leave this module."""

import json
import math
import re
import string
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, time

from .transcript import keypad_groups

ARROWS = {"left", "right", "up", "down"}
NAVIGATION_KEYS = ARROWS | {"pageup", "pagedown"}
KEYS = "tab shift+tab escape return space left right up down home end pageup pagedown cmd+a cmd+f cmd+l cmd+n cmd+t"
SINGLE_KEY = re.compile(r"[a-z0-9]")
MAX_LINES = 6
GRID_LINES = 32
MAX_LINE = 8192
MAX_WAIT_MS = 10000
MAX_DRAG_POINTS = 16
SCROLL = {"down": (0, 1), "up": (0, -1), "right": (1, 0), "left": (-1, 0)}

# One table defines the prompt and the parser. X/Y are points, I is an integer.
FORMS = (
    ("move X Y", "xy", "move"),
    ("click X Y", "xy", "click"),
    ("click X Y right", "xy=right", "click"),
    ("double X Y", "xy", "click"),
    ("drag X Y X2 Y2", "xyxy", "drag"),
    ("hold X Y", "xy", "hold"),
    ("drag_to X Y", "xy", "drag_to"),
    ("release", "", "release"),
    ("scroll X Y DIRECTION PIXELS", "xyii", "scroll"),
    ("press #N", "r", "click"),
    ("click #N", "r", "click"),
    ('click "exact label"', "s", "click"),
    ('type #N "text"', "rs", "type"),
    ('type "text"', "s", "type_text"),
    ("press KEY", "k", "press_key"),
    ("set #N NUMBER|min|max", "rn", "set_value"),
    ('set #N "YYYY-MM-DD"|"HH:MM"|"whole field"', "rs", "set_value"),
    ("select #N", "r", "select"),
    ('select #N "option"', "rs", "select"),
    ("confirm #N", "r", "confirm"),
    ("show #N", "r", "scroll"),
    ("tab next", "=next", "switch_tab"),
    ("tab previous", "=previous", "switch_tab"),
    ('window "app"', "s", "window"),
    ('window "app" "title"', "ss", "window"),
    ("wait MS", "i", "wait"),
    ("watch X Y X2 Y2 MS", "xyxyi", "watch"),
    ("cue_key X Y X2 Y2 CHANGE_OR_RRGGBB MS KEY", "xyxyhik", "cue_key"),
    ('cue_key X Y X2 Y2 "exact text" MS KEY', "xyxysik", "cue_key"),
    ("cue_key MS KEY sound", "ik=sound", "cue_key"),
    ("listen MS", "i", "listen"),
    ('remember "topic" "fact"', "ss", "remember"),
    ('done "summary"', "s", "done"),
    ('say "reason"', "s", "say"),
)
VERBS = {form.split()[0] for form, _, _ in FORMS} | {
    "begin",
    "digits",
    "row",
    "follow",
    "start",
    "target",
    "visit",
}
CONTROL_VERBS = {
    native: form.split()[0]
    for form, spec, native in FORMS
    if spec.startswith("r")
}
QUOTED = r'"(?:\\.|[^"\\])*"'
TOKEN = re.compile(rf'\s*(?:{QUOTED}|[^"\s]+)(?=\s|$)')
PAIR = re.compile(rf"click\s+({QUOTED})\s+({QUOTED})")
REMEMBER_WAIT = re.compile(
    rf"(remember\s+{QUOTED}\s+{QUOTED})\s+(wait\s+[0-9]+)",
)
INT = re.compile(r"-?[0-9]{1,9}")
RGB = re.compile(r"[0-9a-fA-F]{6}")
NUMBER = re.compile(r"-?[0-9]{1,9}(?:\.[0-9]{1,9})?")
AX_REF = re.compile(r"#[1-9][0-9]{0,3}")
EXTREMA = {"min", "max"}
DATE_ROLES = {"AXDateField", "AXTimeField", "AXDateTimeArea"}
LOCAL_DATETIME = re.compile(r"(\d{4}-\d\d-\d\d)T(\d\d:\d\d):(\d\d)")
STRING_FIELDS = DATE_ROLES | {"AXTextField"}
OPTION_ROLES = {"AXMenuButton", "AXPopUpButton", "AXComboBox"}


def option_menu(control):
    return control.get("role") in OPTION_ROLES and "select" in control.get(
        "verbs",
        control.get("actions", ()),
    )


def editor_count(view):
    return sum(
        c.get("role") in {"AXTextField", "AXTextArea", "AXComboBox"}
        and c.get("intersects_window") is not False
        for c in view.get("controls", ())
    )


def empty_editor(view):
    """A single visible text field whose empty value is known."""
    if (
        view.get("surface")
        or view.get("truncated")
        or view.get("creating")
        or view.get("visit_url")
        or editor_count(view) != 1
    ):
        return None
    field = editor(view, "AXTextField")
    if (
        field
        and field.get("image_rect")
        and field.get("value") == ""
        and {"click", "type"}.issubset(field.get("actions", ()))
    ):
        return field["ref"]
    return None


def search_field(view):
    """Recognize an editable in-app search box, excluding browser address bars."""
    field = editor(view, "AXTextField")
    if (
        field
        and field.get("replaceable")
        and re.fullmatch(
            r"搜索|搜寻|查找|search(?: field)?|find",
            (field.get("label") or "").strip(),
            re.I,
        )
    ):
        return field
    return None


def _forms(view, follow=False):
    if follow:
        yield "follow X Y", "xy", "click"
        if view.get("target_click") and view.get("allow_start"):
            yield "start X Y", "xy", "click"
    if view.get("target_click"):
        if not view.get("targets_done"):
            yield "target X Y", "xy", "click"
        yield from (row for row in FORMS if row[2] in {"wait", "say", "done"})
    else:
        for row in FORMS:
            native = row[2]
            if native == "remember" and "task_facts" not in view:
                continue
            if native == "cue_key" and not view.get("cue_keys"):
                continue
            if row[1] == "xyxysik" and not view.get("text_cues"):
                continue
            if row[1] == "ik=sound" and "sound_revision" not in view:
                continue
            if (
                native == "drag"
                and view.get("pointer_hold")
                and not view.get("pointer_held")
            ):
                yield (
                    f"drag X Y X2 Y2 X3 Y3 ... (up to {MAX_DRAG_POINTS} points)",
                    "xy+",
                    "drag_path",
                )
            if native == "hold" and (
                not view.get("pointer_hold") or view.get("pointer_held")
            ):
                continue
            if native == "drag_to" and not (
                view.get("pointer_hold") and view.get("pointer_held")
            ):
                continue
            if native == "release" and not view.get("pointer_held"):
                continue
            yield row


def command_help(view, labels):
    """Use a concrete reference only when exactly one control supports it."""
    lines = []
    for form, spec, native in _forms(view):
        if spec.startswith("r"):
            refs = [
                ref
                for ref, control in view["controls"].items()
                if CONTROL_VERBS[native] in control["verbs"]
                and (
                    native != "select" or spec != "rs" or option_menu(control)
                )
                and (
                    native != "set_value"
                    or (spec == "rs") == (control.get("role") in STRING_FIELDS)
                )
            ]
            if not refs:
                continue
            if len(refs) == 1:
                form = form.replace("#N", refs[0])
        elif native == "click" and spec == "s" and not labels:
            continue
        lines.append(form)
    return "\n".join(lines)


class InvalidCommand(ValueError):
    """A command was rejected before it could reach the desktop."""


def _finite_number(value):
    return type(value) in (float, int) and math.isfinite(value)


@dataclass(frozen=True)
class Command:
    verb: str
    native: str
    args: dict
    index: int
    barrier: bool
    reveal_ref: int | None = None

    @property
    def navigation(self):
        return (
            self.native == "press_key" and self.args["key"] in NAVIGATION_KEYS
        )


def named_buttons(view, *, compact=True):
    """Resolve unique names. Only collapse buttons with no other state or verbs."""
    controls = view.get("controls", ())
    labels = Counter(c.get("label") for c in controls)
    return {
        c["label"]: c["ref"]
        for c in controls
        if c.get("label")
        and labels[c["label"]] == 1
        and "click" in c.get("actions", ())
        and (
            c.get("role") == "AXButton"
            and c.get("intersects_window") is True
            and (
                not compact
                or c["actions"] == ["click"]
                and c.get("value") is None
            )
            or not compact
            and view.get("surface") == "menu"
            and c.get("role") == "AXMenuItem"
        )
    }


def keypad_values(view, request):
    if view.get("truncated") or view.get("surface"):
        return ()
    if set(string.digits).issubset(named_buttons(view)):
        return tuple(n for n in keypad_groups(request) if len(n) <= MAX_LINES)
    return ()


def button_rows(view, buttons):
    """Group a regular block of distinct clickable labels by AX row."""
    rows = defaultdict(list)
    for control in view.get("controls", ()):
        label = control.get("label")
        if label in buttons and (rect := control.get("image_rect")):
            rows[rect[1]].append((rect[0], label))
    block = [sorted(row) for _, row in sorted(rows.items()) if len(row) >= 3]
    if len(block) < 3 or len({len(row) for row in block}) != 1:
        return []
    return [[label for _, label in row] for row in block]


def cell_rows(view, rows):
    """Use only explicit, unique addresses in a full row/column grid."""
    if view.get("surface") or not rows:
        return []
    counts = Counter(
        (c.get("label") or "").rpartition(", ")[2] for c in view["controls"]
    )
    cells = []
    columns = {}
    numbers = {}
    for y, row in enumerate(rows):
        cells.append({})
        for x, label in enumerate(row):
            key = label.rpartition(", ")[2]
            pos = re.fullmatch(r"([A-Za-z]+)([0-9]+)", key)
            if (
                not pos
                or counts[key] != 1
                or columns.setdefault(x, pos[1]) != pos[1]
                or numbers.setdefault(y, pos[2]) != pos[2]
            ):
                return []
            cells[y][key] = label
    return cells


def cell_labels(view, buttons):
    rows = button_rows(view, buttons)
    return {
        key: label
        for row in cell_rows(view, rows)
        for key, label in row.items()
    }


def editor(view, role):
    fields = [
        c
        for c in view.get("controls", ())
        if c.get("role") == role and c.get("intersects_window")
    ]
    return fields[0] if len(fields) == 1 else None


@dataclass(frozen=True)
class BlankCell:
    editor_rect: list
    prefix: str
    row: str
    column: int


def blank_cell(view):
    """Require agreement between an A1 address field and an empty editor."""
    if view.get("surface"):
        return None
    addresses = [
        match.groups()
        for c in view.get("controls", ())
        if c.get("role") == "AXComboBox"
        and c.get("intersects_window")
        and (
            match := re.fullmatch(
                r"([A-Z]{1,3})([1-9]\d*)",
                str(c.get("value")),
            )
        )
    ]
    field = editor(view, "AXTextArea")
    if (
        len(addresses) != 1
        or not field
        or field.get("value")
        or not field.get("image_rect")
    ):
        return None
    letters, row = addresses[0]
    label = (field.get("label") or "").rstrip()
    prefix, _, address = label.rpartition(" ")
    if address not in (letters + row, f"{letters},{row}"):
        return None
    column = 0
    for letter in letters:
        column = 26 * column + ord(letter) - 64
    return BlankCell(field["image_rect"], prefix, row, column)


def inline_entry(view):
    if view.get("focus_role") in {"AXWindow", "AXTextArea"}:
        return blank_cell(view) is not None
    return not view.get("surface") and view.get("focus_role") in {
        "AXTable",
        "AXGrid",
        "AXCell",
        "AXOutline",
        "AXLayoutArea",
    }


class LineParser:
    def __init__(
        self,
        view,
        normalized=False,
        *,
        allow_follow=False,
        timed=False,
        navigation_only=False,
        request="",
    ):
        self.view = view
        self.grid_start = blank_cell(view) if view.get("new_grid") else None
        self.grid_wait = 0
        self.line_limit = GRID_LINES if self.grid_start else MAX_LINES
        self.allow_follow = allow_follow
        self.timed = timed
        self.navigation_only = navigation_only
        self.keypad = keypad_values(view, request) if request else ()
        self.controls = {c["ref"]: c for c in view.get("controls", ())}
        self.normalized = normalized
        self.tail = ""
        self.paired = False
        self.remembered = False
        self.count = self.bytes = 0

    def field_value(self, step):
        """Exact AX value expected after an independently verifiable edit."""
        control = self.controls.get(step.args.get("ref"), {})
        role = control.get("role")
        if step.verb == "set" and role in {"AXTextField", "AXSlider"}:
            return step.args["value"]
        if self.view.get("surface") != "sheet" or self.view.get("truncated"):
            return None
        old = control.get("value")
        if step.native == "click" and role == "AXCheckBox" and old in (0, 1):
            return not old
        if (
            step.verb == "set"
            and role in DATE_ROLES
            and len(step.args["value"]) == 5
            and isinstance(old, str)
            and LOCAL_DATETIME.fullmatch(old)
            and sum(
                c.get("role") in DATE_ROLES for c in self.controls.values()
            )
            == 1
        ):
            return f'{old[:11]}{step.args["value"]}:00'
        return None

    def sequence(self, step):
        """Which commands can be prepared together across an observation?"""
        if (
            step.index == 1
            and step.native == "type"
            and self.view.get("query_button")
        ):
            return "query"
        if self.timed and step.navigation:
            return "navigation"
        if inline_entry(self.view):
            if step.native == "type_text":
                return "inline"
            key = step.args.get("key")
            if key == "tab" or (self.grid_start and key == "return"):
                return "next_cell"
        control = self.controls.get(step.args.get("ref"), {})
        if (
            step.index == 1
            and step.verb == "click"
            and control
            and not self.timed
            and not self.allow_follow
            and control["ref"] == empty_editor(self.view)
        ):
            return "focus"
        if (
            step.native == "click"
            and control.get("role") == "AXButton"
            and control.get("label")
        ):
            return "buttons"
        if self.field_value(step) is not None:
            return "fields"
        return None

    def feed(self, chunk):
        self.bytes += len(chunk.encode())
        if self.bytes > MAX_LINES * MAX_LINE:
            raise ValueError("planner_output_limit")
        *lines, self.tail = (self.tail + chunk).split("\n")
        if len(self.tail.encode()) > MAX_LINE:
            raise ValueError("planner_output_limit")
        # Stop a prose response as soon as its first word rules out a command.
        word = re.match(r"\s*(\S+)\s", self.tail)
        if (
            word
            and word[1] not in VERBS
            and not self.grid_start
            and not (self.navigation_only and word[1] in NAVIGATION_KEYS)
        ):
            lines.append(self.tail)
            self.tail = ""
        return self._lines(lines)

    def flush(self):
        return self.feed("\n") if self.tail.strip() else iter(())

    def _row(self, payload):
        """Validate a full row before queuing any of its ordinary cell edits."""
        try:
            cells = json.loads(payload, parse_int=str, parse_float=str)
        except (ValueError, RecursionError) as exc:
            raise InvalidCommand("planner_invalid_command") from exc
        # A trailing empty field in a new sheet needs no keystroke. Never
        # remove interior blanks: that would shift the remaining columns.
        if isinstance(cells, list):
            while cells and cells[-1] == "":
                cells.pop()
        if (
            not isinstance(cells, list)
            or not cells
            or any(
                not isinstance(s, str) or not s.isprintable() or not s.strip()
                for s in cells
            )
        ):
            raise InvalidCommand("planner_invalid_command")
        if self.count + 2 * len(cells) > self.line_limit:
            raise InvalidCommand("planner_output_limit")
        lines = []
        for cell in cells:
            lines.extend(
                ("type " + json.dumps(cell, ensure_ascii=False), "press tab"),
            )
        lines[-1] = "press return"
        return self._lines(lines, expanded=True)

    def _lines(self, lines, *, expanded=False):
        for line in lines:
            if not (line := line.strip()):
                continue
            if len(line.encode()) > MAX_LINE:
                raise ValueError("planner_output_limit")
            try:
                if self.grid_start and not expanded:
                    if self.grid_wait:
                        raise InvalidCommand("planner_invalid_command")
                    if line.startswith(("row ", "[")):
                        yield from self._row(line.removeprefix("row "))
                        continue
                    # A trailing wait belongs after the entire validated batch.
                    if self.count and line.startswith("wait "):
                        self.grid_wait = self.parse(line).args["ms"]
                        continue
                    if self.count or not line.startswith(("wait ", "say ")):
                        raise InvalidCommand("planner_invalid_command")
                if line.startswith("remember "):
                    if self.remembered or self.count or self.navigation_only:
                        raise InvalidCommand("planner_invalid_command")
                    if combined := REMEMBER_WAIT.fullmatch(line):
                        remember, wait = combined.groups()
                        self.parse(wait)
                        yield from self._lines(
                            (remember, wait),
                            expanded=expanded,
                        )
                        continue
                    step = self.parse(line)
                    self.remembered = True
                    self.line_limit -= 1
                    yield step
                    continue
                if line.startswith("digits ") and not self.navigation_only:
                    value = line.removeprefix("digits ")
                    if value not in self.keypad:
                        raise InvalidCommand("planner_invalid_command")
                    if self.count + len(value) > self.line_limit:
                        raise InvalidCommand("planner_output_limit")
                    yield from self._lines(
                        f'click "{digit}"' for digit in value
                    )
                    continue
                if self.count >= self.line_limit:
                    raise ValueError("planner_output_limit")
                self.count += 1
                if self.navigation_only:
                    step = self.parse(
                        f"press {line}" if line in NAVIGATION_KEYS else line,
                    )
                    if not step.navigation and step.verb not in {
                        "wait",
                        "say",
                    }:
                        raise InvalidCommand("planner_invalid_command")
                    yield step
                    continue
                if self.count == 1 and (pair := PAIR.fullmatch(line)):
                    try:
                        yield from self._pair(*map(json.loads, pair.groups()))
                    except json.JSONDecodeError as exc:
                        raise InvalidCommand(
                            "planner_invalid_command",
                        ) from exc
                    return
                yield self.parse(line)
            except InvalidCommand as exc:
                exc.line = line[:512]
                raise

    def _pair(self, source, dest):
        """Resolve both addresses before releasing either click."""
        if any(
            self.view.get(k) for k in ("truncated", "creating", "target_click")
        ):
            raise InvalidCommand("planner_invalid_command")
        buttons = named_buttons(self.view)
        cells = cell_labels(self.view, buttons)
        # A full label must match verbatim. Never salvage a stale address suffix.
        cells.update({label: label for label in cells.values()})
        source, dest = cells.get(source, ""), cells.get(dest)
        if (
            source == dest
            or not dest
            or not source.rpartition(", ")[0].strip()
        ):
            raise InvalidCommand("planner_control_unavailable")
        self.paired = True
        for self.count, label in enumerate((source, dest), 1):
            yield Command(
                "click",
                "click",
                {"ref": buttons[label]},
                self.count,
                True,
            )

    def parse(self, line):
        if line.startswith("watch "):
            # A leaked DeepSeek delimiter may follow a read-only observation.
            line = line.removesuffix("</｜DSML｜ parameter>").rstrip()
        if self.count == 1 and (url := self.view.get("visit_url")):
            # A model may echo the approved URL. Never navigate to a model-supplied alternative.
            if line in (
                "visit",
                "visit " + json.dumps(url, ensure_ascii=False),
            ):
                return Command("visit", "press_key", {"key": "cmd+l"}, 1, True)
        if self.timed and line == "begin" and self.count == 1:
            return Command("begin", "begin", {}, self.count, False)
        # Typographic quotes are harmless only in non-executable reports.
        if report := re.fullmatch(r"(done|say)\s+“([^“”]+)”", line):
            line = report[1] + " " + json.dumps(report[2], ensure_ascii=False)
        if report := re.fullmatch(
            rf'(done|say)\s+{{\s*"(?:answer|result)"\s*:\s*({QUOTED})\s*}}',
            line,
        ):
            line = f"{report[1]} {report[2]}"
        # Some models wrap a readback in an extra, unescaped answer object.
        if self.view.get("read_only"):
            line = re.sub(
                rf'^done\s+"{{\s*"(?:answer|result)"\s*:\s*({QUOTED})\s*}}"$',
                r"done \1",
                line,
            )
        # Some planners serialize a point as X,Y. Only normalize pointer commands.
        if '"' not in line and re.match(
            r"(?:move|click|double|drag|hold|drag_to|scroll|follow|start|target|cue_key)\s",
            line,
        ):
            line = re.sub(r"(?<=\d),\s*(?=-?\d)", " ", line)
        tokens = []
        end = 0
        for match in TOKEN.finditer(line):
            if match.start() != end:
                raise InvalidCommand("planner_invalid_command")
            tokens.append(match[0].lstrip())
            end = match.end()
        if not tokens or end != len(line):
            raise InvalidCommand("planner_invalid_command")
        verb, *tokens = tokens
        # Normalize named directions to the existing signed two-axis protocol.
        if verb == "scroll" and len(tokens) == 4 and tokens[2] in SCROLL:
            if not re.fullmatch(r"[1-9][0-9]{0,3}", tokens[3]):
                raise InvalidCommand("planner_invalid_command")
            tokens[2:] = [str(d * int(tokens[3])) for d in SCROLL[tokens[2]]]
        reason = "planner_invalid_command"
        for form, spec, native in _forms(self.view, self.allow_follow):
            if form.split()[0] != verb:
                continue
            pattern, _, literal = spec.partition("=")
            if pattern == "xy+":
                if len(tokens) > 2 * MAX_DRAG_POINTS:
                    reason = "planner_drag_path_too_long"
                if (
                    not 6 <= len(tokens) <= 2 * MAX_DRAG_POINTS
                    or len(tokens) % 2
                ):
                    continue
                pattern = "xy" * (len(tokens) // 2)
            if len(tokens) != len(pattern) + bool(literal):
                continue
            if literal and tokens[-1] != literal:
                continue
            try:
                args, barrier = self._args(
                    verb,
                    native,
                    pattern,
                    tokens,
                    literal,
                )
                if self._touches_location(native, args):
                    raise InvalidCommand("planner_control_unavailable")
                if verb == "click" and "ref" in args and self.count == 1:
                    reveal = self._reveal(
                        self.controls[args["ref"]],
                        self.view,
                    )
                    if reveal:
                        return reveal
                return Command(verb, native, args, self.count, barrier)
            except InvalidCommand as exc:
                reason = str(exc)
            except (ValueError, OverflowError):
                continue
        raise InvalidCommand(reason)

    def _reveal(self, item, view):
        """Reveal an offscreen list entry, then replan without replaying the click."""
        if (
            self.timed
            or view.get("surface")
            or view.get("truncated")
            or item.get("intersects_window") is not False
            or item.get("role") not in {"AXRow", "AXCell", "AXGenericElement"}
        ):
            return None
        if "scroll" in item["actions"]:
            return Command(
                "show",
                "scroll",
                {"ref": item["ref"]},
                self.count,
                True,
            )
        rect = item.get("image_rect")
        if not rect or not view.get("coordinate_available"):
            raise InvalidCommand("planner_control_unavailable")
        x, y, w, h = rect
        x += w // 2
        height = view["height"]
        if not 0 <= x < view["width"] or y < height and y + h > 0:
            raise InvalidCommand("planner_control_unavailable")
        dy = min(height // 2, 2400) * (1 if y >= height else -1)
        args = dict(x=x, y=height // 2, dx=0, dy=dy)
        ref = item["ref"] if item.get("label") or item.get("value") else None
        return Command("scroll", "scroll", args, self.count, True, ref)

    def recheck_scroll(self, step, current):
        """Recompute a reveal from the same row. Never promote it to a click."""
        ref = step.reveal_ref
        row = next((c for c in current["controls"] if c["ref"] == ref), None)
        if not row or row != dict(
            self.controls[ref],
            image_rect=row.get("image_rect"),
        ):
            return None
        try:
            updated = self._reveal(row, current)
        except InvalidCommand:
            return None
        if updated and updated.args.get("dy") == step.args["dy"]:
            return updated
        return None

    def _touches_location(self, native, args):
        ref = self.view.get("locked_location")
        if ref is None:
            return False
        if args.get("ref") == ref or args.get("key") == "cmd+l":
            return True
        if native in {"type_text", "press_key"}:
            return (
                self.view.get("focus_ref") == ref
                and args.get("key") != "escape"
            )
        points = args.get("points") or [
            (args[a], args[b])
            for a, b in (("x", "y"), ("x2", "y2"))
            if a in args
        ]
        if not points:
            return False
        x, y, w, h = self.controls[ref]["image_rect"]
        return any(x <= px < x + w and y <= py < y + h for px, py in points)

    def _args(self, verb, native, pattern, tokens, literal):
        values = []
        for kind, token in zip(pattern, tokens):
            if kind == "k" and token.startswith('"'):
                token = json.loads(token)
            if kind == "s" and token.startswith('"'):
                value = json.loads(token)
                if value.strip() and len(value.encode()) <= 4096:
                    values.append(value)
                    continue
            if kind == "k" and (
                token in KEYS.split() or SINGLE_KEY.fullmatch(token)
            ):
                values.append(token)
                continue
            if kind == "h" and (
                token.lower() == "change" or RGB.fullmatch(token)
            ):
                values.append(token.lower())
                continue
            if kind == "r" and AX_REF.fullmatch(token):
                ref = int(token[1:])
                if native not in self.controls.get(ref, {}).get("actions", ()):
                    raise InvalidCommand("planner_control_unavailable")
                values.append(ref)
                continue
            if kind in "xyi" and INT.fullmatch(token):
                number = int(token)
                if kind == "i":
                    values.append(number)
                    continue
                key = "width" if kind == "x" else "height"
                size = self.view[key]
                if not self.view.get("coordinate_available", True):
                    raise ValueError
                if self.normalized and size > 0 and 0 <= number <= 1000:
                    values.append(min(size - 1, number * size // 1000))
                    continue
                if not self.normalized and 0 <= number < size:
                    values.append(number)
                    continue
            if kind == "n":
                if token in EXTREMA:
                    values.append(token)
                    continue
                if NUMBER.fullmatch(token):
                    values.append(float(token) if "." in token else int(token))
                    continue
            raise ValueError

        if verb == "click" and pattern == "s":
            buttons = named_buttons(self.view, compact=False)
            ref = buttons.get(values[0])
            if ref is None:
                ref = buttons.get(
                    cell_labels(self.view, buttons).get(values[0]),
                )
            if ref is None:
                raise InvalidCommand("planner_control_unavailable")
            return {"ref": ref}, True
        if pattern.startswith("r"):
            args = {"ref": values[0]}
            if (
                verb == "select"
                and pattern == "rs"
                and not option_menu(self.controls[values[0]])
            ):
                raise InvalidCommand("planner_control_unavailable")
            if len(values) > 1:
                args[
                    {"type": "text", "set": "value", "select": "option"}[verb]
                ] = values[1]
            if verb == "set":
                control = self.controls[values[0]]
                value = args["value"]
                if control.get("role") == "AXTextField":
                    if (
                        not control.get("replaceable")
                        or pattern != "rs"
                        or len(value) > 300
                        or not value.isprintable()
                    ):
                        raise InvalidCommand("planner_control_unavailable")
                    return args, True
                if control.get("role") in DATE_ROLES:
                    if pattern != "rs":
                        raise ValueError
                    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                        date.fromisoformat(value)
                    elif re.fullmatch(r"[0-9]{2}:[0-9]{2}", value):
                        time.fromisoformat(value)
                    else:
                        raise ValueError
                    return args, True
                if pattern == "rs":
                    raise ValueError
                if isinstance(value, str):
                    value = control.get(value)
                    if not _finite_number(value):
                        raise InvalidCommand("planner_control_bounds_unknown")
                lower, upper = control.get("min"), control.get("max")
                if (
                    not _finite_number(value)
                    or _finite_number(lower)
                    and value < lower
                    or _finite_number(upper)
                    and value > upper
                ):
                    raise InvalidCommand("planner_value_out_of_range")
                args["value"] = value
            if verb == "type":
                # Inserting text can move focus or expand a form. Re-read it
                # before accepting a predicted click or submission.
                return args, editor_count(self.view) > 1 or bool(
                    search_field(self.view),
                )
            return args, verb != "set"
        if verb == "cue_key":
            *cue, ms, key = values
            if (
                self.count > 1
                or not 50 <= ms <= MAX_WAIT_MS
                or not (
                    SINGLE_KEY.fullmatch(key)
                    or key in ARROWS
                    or key == "space"
                )
            ):
                raise ValueError
            result = {"signal": "sound", "ms": ms, "key": key}
            if cue:
                x, y, x2, y2, signal = cue
                if pattern == "xyxysik":
                    label, signal = signal.strip(), "text"
                    if not 1 <= len(label) <= 48 or not label.isprintable():
                        raise ValueError
                    result["text"] = label
                if (
                    x >= x2
                    or y >= y2
                    or (
                        signal in {"change", "text"}
                        and (x2 - x) * (y2 - y)
                        > self.view["width"] * self.view["height"] * 0.15
                    )
                ):
                    raise ValueError
                result.update(x=x, y=y, x2=x2, y2=y2, signal=signal)
            return result, True
        if pattern.startswith("xy"):
            if native == "drag_path":
                return {"points": list(zip(values[::2], values[1::2]))}, True
            if verb == "watch":
                x, y, x2, y2, ms = values
                if x >= x2 or y >= y2 or not 50 <= ms <= MAX_WAIT_MS:
                    raise ValueError
                return {"x": x, "y": y, "x2": x2, "y2": y2, "ms": ms}, True
            fields = {"drag": ("x2", "y2"), "scroll": ("dx", "dy")}
            args = dict(zip(("x", "y", *fields.get(verb, ())), values))
            if verb == "scroll" and not 0 < max(map(abs, values[-2:])) <= 2400:
                raise ValueError
            if literal:
                args["button"] = literal
            if verb == "double":
                args["count"] = 2
            return args, verb != "move"
        if verb == "listen" and "sound_revision" not in self.view:
            raise InvalidCommand("planner_control_unavailable")
        if verb == "remember":
            topic, fact = (value.strip() for value in values)
            if (
                len(topic) > 48
                or len(fact) > 180
                or not all(value.isprintable() for value in (topic, fact))
            ):
                raise ValueError
            return {"topic": topic, "fact": fact}, False
        if verb in {"wait", "listen"} and not 50 <= values[0] <= MAX_WAIT_MS:
            raise ValueError
        names = {
            "type": ("text",),
            "press": ("key",),
            "window": ("app", "title"),
            "release": (),
            "wait": ("ms",),
            "listen": ("ms",),
            "done": ("text",),
            "say": ("text",),
        }
        return (
            {"direction": literal}
            if verb == "tab"
            else dict(zip(names[verb], values))
        ), True
