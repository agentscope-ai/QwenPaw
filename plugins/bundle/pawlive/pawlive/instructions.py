# -*- coding: utf-8 -*-
"""The visual planner's line protocol. Only validated commands leave this module."""

import json
import math
import re
from dataclasses import dataclass

KEYS = "tab shift+tab escape return space left right up down home end pageup pagedown cmd+a cmd+f"
MAX_LINES = 6
MAX_LINE = 8192

# One table defines the prompt and the parser. X/Y are points, I is an integer.
FORMS = (
    ("move X Y", "xy", "move"),
    ("click X Y", "xy", "click"),
    ("click X Y right", "xy=right", "click"),
    ("double X Y", "xy", "click"),
    ("drag X Y X2 Y2", "xyxy", "drag"),
    ("scroll X Y DX DY", "xyii", "scroll"),
    ("press #N", "r", "click"),
    ('type #N "text"', "rs", "type"),
    ('type "text"', "s", "type_text"),
    ("press KEY", "k", "press_key"),
    ("set #N NUMBER|min|max", "rn", "set_value"),
    ("select #N", "r", "select"),
    ('select #N "option"', "rs", "select"),
    ("confirm #N", "r", "confirm"),
    ("show #N", "r", "scroll"),
    ("tab next", "=next", "switch_tab"),
    ("tab previous", "=previous", "switch_tab"),
    ('window "app"', "s", "window"),
    ('window "app" "title"', "ss", "window"),
    ("wait MS", "i", "wait"),
    ('done "summary"', "s", "done"),
    ('say "reason"', "s", "say"),
)
HELP = "\n".join(form for form, _, _ in FORMS)
TOKEN = re.compile(r'\s*(?:"(?:\\.|[^"\\])*"|[^"\s]+)(?=\s|$)')
INT = re.compile(r"-?[0-9]{1,9}")
NUMBER = re.compile(r"-?[0-9]{1,9}(?:\.[0-9]{1,9})?")
AX_REF = re.compile(r"#[1-9][0-9]{0,3}")
EXTREMA = {"min", "max"}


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


class LineParser:
    def __init__(self, view, normalized=False):
        self.view = view
        self.controls = {c["ref"]: c for c in view.get("controls", ())}
        self.normalized = normalized
        self.tail = ""
        self.count = self.bytes = 0

    def feed(self, chunk):
        self.bytes += len(chunk.encode())
        if self.bytes > MAX_LINES * MAX_LINE:
            raise ValueError("planner_output_limit")
        *lines, self.tail = (self.tail + chunk).split("\n")
        if len(self.tail.encode()) > MAX_LINE:
            raise ValueError("planner_output_limit")
        return self._lines(lines)

    def flush(self):
        return self.feed("\n") if self.tail.strip() else iter(())

    def _lines(self, lines):
        for line in lines:
            if not (line := line.strip()):
                continue
            self.count += 1
            if self.count > MAX_LINES or len(line.encode()) > MAX_LINE:
                raise ValueError("planner_output_limit")
            try:
                yield self.parse(line)
            except InvalidCommand as exc:
                exc.line = line[:512]
                raise

    def parse(self, line):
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
        reason = "planner_invalid_command"
        for form, spec, native in FORMS:
            pattern, _, literal = spec.partition("=")
            if form.split()[0] != verb or len(tokens) != len(pattern) + bool(
                literal,
            ):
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
                return Command(verb, native, args, self.count, barrier)
            except InvalidCommand as exc:
                reason = str(exc)
            except (ValueError, OverflowError):
                continue
        raise InvalidCommand(reason)

    def _args(self, verb, native, pattern, tokens, literal):
        values = []
        for kind, token in zip(pattern, tokens):
            if kind == "s" and token.startswith('"'):
                value = json.loads(token)
                if value.strip() and len(value.encode()) <= 4096:
                    values.append(value)
                    continue
            if kind == "k" and token in KEYS.split():
                values.append(token)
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

        if pattern.startswith("r"):
            args = {"ref": values[0]}
            if len(values) > 1:
                args[
                    {"type": "text", "set": "value", "select": "option"}[verb]
                ] = values[1]
            if verb == "set":
                control = self.controls[values[0]]
                value = args["value"]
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
            return args, verb not in {"type", "set"}
        if pattern.startswith("xy"):
            fields = {"drag": ("x2", "y2"), "scroll": ("dx", "dy")}
            args = dict(zip(("x", "y", *fields.get(verb, ())), values))
            if verb == "scroll" and not 0 < max(map(abs, values[-2:])) <= 2400:
                raise ValueError
            if literal:
                args["button"] = literal
            if verb == "double":
                args["count"] = 2
            return args, verb != "move"
        if verb == "wait" and not 50 <= values[0] <= 1000:
            raise ValueError
        names = {
            "type": ("text",),
            "press": ("key",),
            "window": ("app", "title"),
            "wait": ("ms",),
            "done": ("text",),
            "say": ("text",),
        }
        return (
            {"direction": literal}
            if verb == "tab"
            else dict(zip(names[verb], values))
        ), True
