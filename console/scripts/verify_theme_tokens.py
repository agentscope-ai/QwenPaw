# -*- coding: utf-8 -*-
"""Verify that theme-token overrides reach real components in a browser.

The unit suite can only assert on the stylesheet text an override produces.
This script mounts `theme-verify.html` (a real component tree), applies
overrides through the public registry path, and reads the *computed* colours
back in both schemes. Run from the `console/` directory:

    python scripts/verify_theme_tokens.py

Requires Playwright's Chromium (`python -m playwright install chromium`).
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

CONSOLE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = CONSOLE_ROOT.parent
OUT_DIR = REPO_ROOT / "out"
PORT = 5199
URL = f"http://127.0.0.1:{PORT}/theme-verify.html"

# Each selector consumes a different family through a real stylesheet rule.
SELECTORS = {
    "page_bg": "#root > div",
    "card": "#root > div > div",
    "retry_button": "#root button",
    "error_text": "#root p",
    "text_secondary": "#probe-text",
}

# One swatch per representative role: backgrounds, borders, text, accent and
# the status colours. Each consumes its own custom property directly, so the
# computed value is the token itself rather than a token a shared rule happens
# to use.
ROLE_SELECTORS = {
    "bg": "role_bg",
    "surface": "role_surface",
    "border": "role_border",
    "text": "role_text",
    "accent": "role_accent",
    "error-text": "role_error_text",
    "success-bg": "role_success_bg",
    "warning-border": "role_warning_border",
    "info-text": "role_info_text",
    "focus-ring": "role_focus_ring",
    "scrollbar-thumb": "role_scrollbar_thumb",
    "scrollbar-thumb-hover": "role_scrollbar_thumb_hover",
    "fill": "role_fill",
    "fill-subtle": "role_fill_subtle",
    "fill-faint": "role_fill_faint",
    "fill-strong": "role_fill_strong",
}

# Shape roles consume their token through non-colour properties. For shadows
# the browser normalises the computed value (adds a spread length and moves
# the colour), so those are checked by the lengths and colour they contain.
SHAPE_EXPECTS = [
    ("probe-role-radius", "borderTopLeftRadius", "radius"),
    ("probe-role-radius-card", "borderTopLeftRadius", "radius-card"),
    ("probe-role-radius-panel", "borderTopLeftRadius", "radius-panel"),
    ("probe-role-focus-ring-width", "outlineWidth", "focus-ring-width"),
    ("probe-role-focus-ring-offset", "outlineOffset", "focus-ring-offset"),
    ("probe-role-shadow-sm", "boxShadow", "shadow-sm"),
    ("probe-role-shadow-md", "boxShadow", "shadow-md"),
    ("probe-role-shadow-panel", "boxShadow", "shadow-panel"),
]

SHADOW_TOKENS = {"shadow-sm", "shadow-md", "shadow-panel"}
for _token, _name in ROLE_SELECTORS.items():
    SELECTORS[_name] = f"#probe-role-{_token}"
for _selector, _prop, _token in SHAPE_EXPECTS:
    SELECTORS[_selector] = f"#{_selector}"

# Stands in for App.tsx writing the user preset inline on <html>.
PRESET_BEFORE = {"--app-bg": "#0f0f0f"}
PRESET_AFTER = {"--app-bg": "#2a2a2a"}

OVERRIDE = {
    "bg": {"light": "#010203", "dark": "#040506"},
    "surface": {"light": "#070809", "dark": "#0a0b0c"},
    "surface-raised": {"light": "#0d0e0f", "dark": "#101112"},
    "border": {"light": "#131415", "dark": "#161718"},
    "text": {"light": "#191a1b", "dark": "#1c1d1e"},
    "text-secondary": {"light": "#1f2021", "dark": "#222324"},
    "text-tertiary": {"light": "#252627", "dark": "#28292a"},
    "border-subtle": {"light": "#2b2c2d", "dark": "#2e2f30"},
    "border-strong": {"light": "#313233", "dark": "#343536"},
    "accent": {"light": "#373839", "dark": "#3a3b3c"},
    "accent-hover": {"light": "#3d3e3f", "dark": "#404142"},
    "accent-ring": {"light": "#434445", "dark": "#464748"},
    "error-text": {"light": "#494a4b", "dark": "#4c4d4e"},
    "success-bg": {"light": "#4f5051", "dark": "#525354"},
    "warning-border": {"light": "#555657", "dark": "#58595a"},
    "info-text": {"light": "#5b5c5d", "dark": "#5e5f60"},
    # Shape / depth / focus roles.
    "radius": {"light": "6px", "dark": "10px"},
    "radius-card": {"light": "8px", "dark": "12px"},
    "radius-panel": {"light": "10px", "dark": "14px"},
    "focus-ring-width": {"light": "2px", "dark": "3px"},
    "focus-ring-offset": {"light": "1px", "dark": "2px"},
    "focus-ring": {"light": "#607080", "dark": "#8090a0"},
    "shadow-sm": {
        "light": "0 1px 2px rgb(10, 20, 30)",
        "dark": "0 2px 4px rgb(40, 50, 60)",
    },
    "shadow-md": {
        "light": "0 3px 6px rgb(11, 21, 31)",
        "dark": "0 4px 8px rgb(41, 51, 61)",
    },
    "shadow-panel": {
        "light": "0 5px 10px rgb(12, 22, 32)",
        "dark": "0 6px 12px rgb(42, 52, 62)",
    },
    "scrollbar-thumb": {"light": "#a1b2c3", "dark": "#c3b2a1"},
    "scrollbar-thumb-hover": {"light": "#b2c3d4", "dark": "#d4c3b2"},
    "fill": {"light": "#c3d4e5", "dark": "#e5d4c3"},
    "fill-subtle": {"light": "#d4e5f6", "dark": "#f6e5d4"},
    "fill-faint": {"light": "#e5f6a7", "dark": "#f7a6e5"},
    "fill-strong": {"light": "#f6a7e5", "dark": "#a7e5f6"},
}

REQUIRED_CAPABILITY = "themeTokens"


def rgb(value: str) -> str:
    red = int(value[1:3], 16)
    green = int(value[3:5], 16)
    blue = int(value[5:7], 16)
    return f"rgb({red}, {green}, {blue})"


def parse_alpha(value: str | None) -> float | None:
    if value is None:
        return 1.0
    text = value.strip()
    if text.endswith("%"):
        try:
            return float(text[:-1]) / 100.0
        except ValueError:
            return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_rgb(value: str | None) -> tuple[int, int, int, float] | None:
    match = re.match(
        r"rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+%?))?\)",
        value or "",
    )
    if match is not None:
        alpha = parse_alpha(match.group(4))
        if alpha is None:
            return None
        red, green, blue = (int(part) for part in match.groups()[:3])
        return red, green, blue, alpha
    # color-mix() resolves to color(srgb r g b [/ alpha]) with 0..1 channels.
    mixed = re.match(
        r"color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)"
        r"(?:\s*/\s*([\d.]+%?))?\)",
        value or "",
    )
    if mixed is None:
        return None
    alpha = parse_alpha(mixed.group(4))
    if alpha is None:
        return None
    channels = [round(float(part) * 255) for part in mixed.groups()[:3]]
    return channels[0], channels[1], channels[2], alpha


def composite_over(
    foreground: tuple[int, int, int, float],
    background: tuple[int, int, int],
) -> tuple[int, int, int]:
    red, green, blue, alpha = foreground
    return (
        round(red * alpha + background[0] * (1 - alpha)),
        round(green * alpha + background[1] * (1 - alpha)),
        round(blue * alpha + background[2] * (1 - alpha)),
    )


def relative_luminance(colour: tuple[int, int, int]) -> float:
    channels = []
    for channel in colour:
        srgb = channel / 255.0
        channels.append(
            srgb / 12.92
            if srgb <= 0.04045
            else ((srgb + 0.055) / 1.055) ** 2.4,
        )
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def contrast_ratio(
    foreground: tuple[int, int, int],
    background: tuple[int, int, int],
) -> float:
    first = relative_luminance(foreground)
    second = relative_luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


def _shadow_parts(value: str) -> tuple[list[str], list[str]]:
    """Split a single-layer shadow into its colours and length tokens."""
    colours = re.findall(r"rgba?\([^)]*\)", value)
    rest = re.sub(r"rgba?\([^)]*\)", " ", value).lower()
    stripped = rest.replace("inset", " ")
    lengths = re.findall(
        r"-?(?:\d+(?:\.\d+)?|\.\d+)px|(?<![\d.])0(?![\d.])",
        stripped,
    )
    return colours, ["0px" if item == "0" else item for item in lengths]


def shadow_mismatch(got: str, want: str) -> str | None:
    """Compare a computed box-shadow with the override that produced it."""
    want_colours, want_lengths = _shadow_parts(want)
    got_colours, got_lengths = _shadow_parts(got or "")
    if got_colours != want_colours:
        return f"colours {got_colours} != {want_colours}"
    if got_lengths[: len(want_lengths)] != want_lengths:
        return f"lengths {got_lengths} do not start with {want_lengths}"
    extra = got_lengths[len(want_lengths) :]
    if any(item != "0px" for item in extra) or len(extra) > 1:
        return f"unexpected extra lengths {extra}"
    return None


def wait_for_port(timeout: float = 180.0) -> None:
    """Poll the harness URL until vite answers with 200."""
    import urllib.error
    import urllib.request

    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(URL, timeout=5) as response:
                if response.status == 200:
                    return
                last = f"status {response.status}"
        except (urllib.error.URLError, OSError) as exc:
            last = str(exc)
        time.sleep(1.0)
    raise SystemExit(f"vite did not serve {URL} within {timeout}s: {last}")


def capture(page, scheme: str) -> dict:
    page.evaluate("scheme => window.__themeProbe.setScheme(scheme)", scheme)
    page.wait_for_timeout(120)
    probed = {
        name: page.evaluate("s => window.__themeProbe.read(s)", selector)
        for name, selector in SELECTORS.items()
    }
    # The UA canvas colour (honours color-scheme) is the layer beneath a
    # translucent page background.
    probed["_canvas"] = {
        "backgroundColor": page.evaluate(
            """scheme => {
                const probe = document.createElement("div");
                probe.style.colorScheme = scheme === "dark" ? "dark" : "light";
                probe.style.backgroundColor = "Canvas";
                document.body.appendChild(probe);
                const value = getComputedStyle(probe).backgroundColor;
                probe.remove();
                return value;
            }""",
            scheme,
        ),
    }
    return probed


def collect_failures(report: dict, expects: list) -> list[str]:
    """Everything the run claims to prove, so a wrong result exits non-zero."""
    failures = []
    for name, prop, token, scheme in expects:
        got = report[f"override_{scheme}"][name].get(prop)
        want = rgb(OVERRIDE[token][scheme])
        if got != want:
            failures.append(
                f"{name}.{prop} [{scheme}] = {got!r}, want {want!r}",
            )

    for selector, prop, token in SHAPE_EXPECTS:
        for scheme in ("light", "dark"):
            got = report[f"override_{scheme}"][selector].get(prop)
            want = OVERRIDE[token][scheme]
            if token in SHADOW_TOKENS:
                mismatch = shadow_mismatch(got or "", want)
                if mismatch is not None:
                    failures.append(
                        f"{selector}.{prop} [{scheme}] = {got!r}, {mismatch} "
                        f"for {want!r}",
                    )
            elif got != want:
                failures.append(
                    f"{selector}.{prop} [{scheme}] = {got!r}, want {want!r}",
                )

    # BackendLoadingPage's .card consumes --app-shadow-md through a real
    # stylesheet rule, not a synthetic div.
    for scheme in ("light", "dark"):
        got = report[f"override_{scheme}"]["card"].get("boxShadow")
        mismatch = shadow_mismatch(got or "", OVERRIDE["shadow-md"][scheme])
        if mismatch is not None:
            failures.append(
                f"card.boxShadow [{scheme}] = {got!r}, {mismatch} for "
                f"{OVERRIDE['shadow-md'][scheme]!r}",
            )

    baseline_fields = (
        [
            ("page_bg", "backgroundColor"),
            ("card", "backgroundColor"),
            ("card", "boxShadow"),
            ("retry_button", "backgroundColor"),
            ("error_text", "color"),
            ("text_secondary", "color"),
        ]
        + [
            (role_selector, "backgroundColor")
            for role_selector in ROLE_SELECTORS.values()
        ]
        + [(selector, prop) for selector, prop, _token in SHAPE_EXPECTS]
    )
    for scheme in ("light", "dark"):
        for name, prop in baseline_fields:
            got = report[f"after_dispose_baseline_{scheme}"][name].get(prop)
            want = report[f"baseline_{scheme}"][name].get(prop)
            if got != want:
                failures.append(
                    f"{name}.{prop} after dispose [{scheme}] = {got!r}, "
                    f"baseline {want!r}",
                )

    after = report["after_dispose_light"]["page_bg"].get("backgroundColor")
    want_preset = rgb(PRESET_AFTER["--app-bg"])
    report["restored_after_dispose"] = after == want_preset
    if not report["restored_after_dispose"]:
        failures.append(
            "page_bg.backgroundColor after dispose = "
            f"{after!r}, want the new preset {want_preset!r}",
        )

    before = report["preset_before_light"]["page_bg"].get("backgroundColor")
    want_before = rgb(PRESET_BEFORE["--app-bg"])
    if before != want_before:
        failures.append(
            f"preset before the override = {before!r}, want {want_before!r}",
        )

    during = report["override_after_preset_change_light"]["page_bg"].get(
        "backgroundColor",
    )
    want_override = rgb(OVERRIDE["bg"]["light"])
    if during != want_override:
        failures.append(
            "an override stopped winning after the preset changed: "
            f"{during!r}, want {want_override!r}",
        )

    rejected = report.get("undeclared_rejected")
    if not isinstance(rejected, str) or rejected == "ACCEPTED":
        failures.append(
            f"a plugin that never declared themeTokens was accepted: {rejected!r}",
        )
    elif "themeTokens" not in rejected:
        failures.append(
            "the undeclared-token rejection does not name themeTokens: "
            f"{rejected!r}",
        )

    shape_rejected = report.get("shape_undeclared_rejected")
    if not isinstance(shape_rejected, str) or shape_rejected == "ACCEPTED":
        failures.append(
            "a plugin that never declared themeShapeTokens was accepted: "
            f"{shape_rejected!r}",
        )
    elif "themeShapeTokens" not in shape_rejected:
        failures.append(
            "the undeclared shape-token rejection does not name "
            f"themeShapeTokens: {shape_rejected!r}",
        )

    legacy_rejected = report.get("legacy_rejected")
    if not isinstance(legacy_rejected, str) or legacy_rejected == "ACCEPTED":
        failures.append(
            "a 1.2.0 plugin using themeShapeTokens was accepted: "
            f"{legacy_rejected!r}",
        )
    elif "themeShapeTokens" not in legacy_rejected:
        failures.append(
            "the 1.2.0 shape-token rejection does not name themeShapeTokens: "
            f"{legacy_rejected!r}",
        )

    button = "retry_button"
    button_baseline = report["baseline_light"][button].get("backgroundColor")
    stacking = [
        ("stacked_light", "rgb(176, 176, 176)"),
        ("stacked_after_top_dispose", "rgb(160, 160, 160)"),
        ("stacked_after_all_dispose", button_baseline),
    ]
    for stage, want in stacking:
        got = report[stage][button].get("backgroundColor")
        if got != want:
            failures.append(
                f"{stage}.{button}.backgroundColor = {got!r}, want {want!r}",
            )

    # The focus ring must keep the agreed 3:1 contrast against the effective
    # adjacent backgrounds (page background and card surface), both in the
    # stock theme and once the plugin overrides those backgrounds.
    contrast_report = {}
    for phase in ("baseline", "override"):
        for scheme in ("light", "dark"):
            state = report[f"{phase}_{scheme}"]
            ring = parse_rgb(
                state["role_focus_ring"].get("backgroundColor"),
            )
            canvas = parse_rgb(state["_canvas"].get("backgroundColor"))
            bg = parse_rgb(state["role_bg"].get("backgroundColor"))
            surface = parse_rgb(
                state["role_surface"].get("backgroundColor"),
            )
            if ring is None or canvas is None or bg is None or surface is None:
                failures.append(
                    f"{phase} {scheme}: cannot parse colours "
                    f"ring={state['role_focus_ring'].get('backgroundColor')!r} "
                    f"bg={state['role_bg'].get('backgroundColor')!r} "
                    f"surface={state['role_surface'].get('backgroundColor')!r} "
                    f"canvas={state['_canvas'].get('backgroundColor')!r}",
                )
                continue
            # Missing-background falls through to the UA canvas colour, then
            # the card surface composites onto the page background.
            effective_bg = composite_over(bg, canvas[:3])
            effective_surface = composite_over(surface, effective_bg)
            for backdrop_name, background in (
                ("role_bg", effective_bg),
                ("role_surface", effective_surface),
            ):
                label = f"{phase} {scheme} focus-ring on {backdrop_name}"
                composited = composite_over(ring, background)
                ratio = contrast_ratio(composited, background)
                contrast_report[label] = round(ratio, 2)
                if ratio < 3.0:
                    failures.append(
                        f"{label} contrast = {ratio:.2f}:1, want at least 3:1",
                    )
    report["focus_ring_contrast"] = contrast_report

    # A translucent ring must be composited over each adjacent background
    # before contrast is measured; otherwise white at 10% alpha reports ~21:1
    # on a near-black background instead of its true ~1.2:1.
    alpha_report = {}
    for scheme in ("light", "dark"):
        state = report[f"alpha_{scheme}"]
        ring = parse_rgb(state["role_focus_ring"].get("backgroundColor"))
        backdrop = parse_rgb(state["role_bg"].get("backgroundColor"))
        label = f"alpha probe {scheme} focus-ring on role_bg"
        if ring is None or backdrop is None or abs(ring[3] - 0.1) > 1e-6:
            failures.append(
                f"{label}: expected alpha 0.1, got ring {ring!r} "
                f"backdrop {backdrop!r}",
            )
            continue
        background = backdrop[:3]
        ratio = contrast_ratio(composite_over(ring, background), background)
        alpha_report[label] = round(ratio, 2)
        if ratio >= 3.0:
            failures.append(
                f"{label} was not composited: contrast {ratio:.2f}:1",
            )
    report["alpha_focus_ring_contrast"] = alpha_report

    # Translucent backgrounds: surface must first composite onto the page
    # background (which in turn composites onto the canvas). White text/ring
    # on rgba(0,0,0,0.1) over white is ~1.25:1, not 21:1 against raw black.
    alpha_bg_report = {}
    for scheme in ("light", "dark"):
        state = report[f"alpha_bg_{scheme}"]
        canvas = parse_rgb(state["_canvas"].get("backgroundColor"))
        bg = parse_rgb(state["role_bg"].get("backgroundColor"))
        surface = parse_rgb(state["role_surface"].get("backgroundColor"))
        ring = parse_rgb(state["role_focus_ring"].get("backgroundColor"))
        label = f"alpha background probe {scheme} focus-ring on role_surface"
        if (
            canvas is None
            or bg is None
            or surface is None
            or ring is None
            or abs(surface[3] - 0.1) > 1e-6
        ):
            failures.append(
                f"{label}: expected translucent surface, got surface={surface!r} "
                f"ring={ring!r} bg={bg!r} canvas={canvas!r}",
            )
            continue
        effective_bg = composite_over(bg, canvas[:3])
        effective_surface = composite_over(surface, effective_bg)
        ratio = contrast_ratio(
            composite_over(ring, effective_surface),
            effective_surface,
        )
        alpha_bg_report[label] = round(ratio, 2)
        if ratio >= 3.0:
            failures.append(
                f"{label} background alpha was not composited: "
                f"contrast {ratio:.2f}:1",
            )
    report["alpha_background_contrast"] = alpha_bg_report

    # Both computed-colour spellings Chrome emits must preserve alpha.
    parser_probe = {
        "rgba()": parse_rgb("rgba(255, 255, 255, 0.1)"),
        "color(srgb / alpha)": parse_rgb("color(srgb 1 1 1 / 0.1)"),
    }
    for label, parsed in parser_probe.items():
        if (
            parsed is None
            or parsed[:3] != (255, 255, 255)
            or abs(parsed[3] - 0.1) > 1e-6
        ):
            failures.append(f"alpha parser probe for {label}: got {parsed!r}")
    return failures


def main() -> int:
    OUT_DIR.mkdir(exist_ok=True)
    log_path = OUT_DIR / "theme_tokens_vite.log"
    log_file = log_path.open("w", encoding="utf-8")
    vite_entry = CONSOLE_ROOT / "node_modules" / "vite" / "bin" / "vite.js"
    if not vite_entry.exists():
        raise SystemExit(f"missing vite entry: {vite_entry}")
    server = subprocess.Popen(
        [
            "node",
            str(vite_entry),
            "--host",
            "127.0.0.1",
            "--port",
            str(PORT),
            "--strictPort",
        ],
        cwd=str(CONSOLE_ROOT),
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    try:
        wait_for_port()
        if server.poll() is not None:
            raise SystemExit(
                f"vite exited with {server.returncode}; see {log_path}",
            )
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            errors: list[str] = []
            page.on(
                "pageerror",
                lambda exc: errors.append(f"pageerror: {exc}"),
            )
            page.on(
                "console",
                lambda msg: (
                    errors.append(f"console.{msg.type}: {msg.text}")
                    if msg.type in ("error", "warning")
                    else None
                ),
            )
            # A module script defers DOMContentLoaded until it has executed,
            # and the first vite request has to pre-bundle antd, so wait only
            # for the navigation commit and let the ready marker gate the rest.
            page.goto(URL, wait_until="commit", timeout=120_000)
            try:
                page.wait_for_selector(
                    "[data-probe-ready='1']",
                    timeout=90_000,
                )
            except Exception:
                print("PROBE NOT READY; browser messages:")
                for line in errors[-40:]:
                    print(" ", line)
                raise

            report: dict = {"url": URL, "override": OVERRIDE}

            report["baseline_light"] = capture(page, "light")
            report["baseline_dark"] = capture(page, "dark")

            # Stand in for the user preset, which App.tsx writes inline on
            # <html>. Everything below has to keep working with it present.
            page.evaluate(
                "values => window.__themeProbe.setPreset(values)",
                PRESET_BEFORE,
            )
            page.wait_for_timeout(120)
            report["preset_before_light"] = capture(page, "light")

            # A plugin that never declared the capability must be rejected, so
            # the failure surfaces at the call site instead of as a silent
            # no-op in the UI.
            report["undeclared_rejected"] = page.evaluate(
                """() => {
                    try {
                        window.__themeProbe.overrideRaw("probe-raw", {
                            accent: { light: "#ffffff", dark: "#000000" },
                        });
                        return "ACCEPTED";
                    } catch (error) {
                        return String(
                            error && error.message ? error.message : error,
                        );
                    }
                }""",
            )

            report["shape_undeclared_rejected"] = page.evaluate(
                """() => {
                    try {
                        window.__themeProbe.overrideRaw("probe-raw", {
                            radius: { light: "8px", dark: "8px" },
                        });
                        return "ACCEPTED";
                    } catch (error) {
                        return String(
                            error && error.message ? error.message : error,
                        );
                    }
                }""",
            )

            report["legacy_rejected"] = page.evaluate(
                """() => {
                    try {
                        window.__themeProbe.override("probe-legacy", {
                            radius: { light: "8px", dark: "8px" },
                        });
                        return "ACCEPTED";
                    } catch (error) {
                        return String(
                            error && error.message ? error.message : error,
                        );
                    }
                }""",
            )

            page.evaluate(
                "tokens => window.__themeProbe.override('probe', tokens)",
                OVERRIDE,
            )
            page.wait_for_timeout(150)
            report["override_light"] = capture(page, "light")
            report["override_dark"] = capture(page, "dark")
            page.screenshot(path=str(OUT_DIR / "theme_tokens_dark.png"))

            # The preset may change while an override is active; disposing it
            # must reveal the *current* preset, not the earlier one.
            page.evaluate(
                "values => window.__themeProbe.setPreset(values)",
                PRESET_AFTER,
            )
            page.wait_for_timeout(120)
            report["override_after_preset_change_light"] = capture(
                page,
                "light",
            )

            page.evaluate("() => window.__themeProbe.dispose('probe')")
            page.wait_for_timeout(150)
            report["after_dispose_light"] = capture(page, "light")
            page.evaluate(
                "values => window.__themeProbe.setPreset(values)",
                {"--app-bg": ""},
            )
            page.wait_for_timeout(120)
            report["after_dispose_baseline_light"] = capture(page, "light")
            report["after_dispose_baseline_dark"] = capture(page, "dark")

            # Two plugins claim the same role: the later one wins, and undoing
            # them one at a time must walk back through each layer.
            page.evaluate(
                """() => {
                    window.__themeProbe.override("p-lower", {
                        accent: { light: "#a0a0a0", dark: "#a1a1a1" },
                    });
                    window.__themeProbe.override("p-upper", {
                        accent: { light: "#b0b0b0", dark: "#b1b1b1" },
                    });
                }""",
            )
            page.wait_for_timeout(150)
            report["stacked_light"] = capture(page, "light")
            page.evaluate("() => window.__themeProbe.dispose('p-upper')")
            page.wait_for_timeout(150)
            report["stacked_after_top_dispose"] = capture(page, "light")
            page.evaluate("() => window.__themeProbe.dispose('p-lower')")
            page.wait_for_timeout(150)
            report["stacked_after_all_dispose"] = capture(page, "light")

            # Semi-transparent focus ring: computed styles keep the alpha, and
            # contrast must be measured after compositing over the backdrop.
            page.evaluate(
                """() => {
                    window.__themeProbe.override("p-lower", {
                        bg: { light: "#010203", dark: "#040506" },
                        "focus-ring": {
                            light: "rgba(255, 255, 255, 0.1)",
                            dark: "rgba(255, 255, 255, 0.1)",
                        },
                    });
                }""",
            )
            page.wait_for_timeout(150)
            report["alpha_light"] = capture(page, "light")
            report["alpha_dark"] = capture(page, "dark")
            page.evaluate("() => window.__themeProbe.dispose('p-lower')")

            # Semi-transparent background: white ring over a 10% black card
            # surface on a white page must be checked against #e6e6e6.
            page.evaluate(
                """() => {
                    window.__themeProbe.override("p-lower", {
                        bg: { light: "#ffffff", dark: "#ffffff" },
                        surface: {
                            light: "rgba(0, 0, 0, 0.1)",
                            dark: "rgba(0, 0, 0, 0.1)",
                        },
                        "focus-ring": { light: "#ffffff", dark: "#ffffff" },
                    });
                }""",
            )
            page.wait_for_timeout(150)
            report["alpha_bg_light"] = capture(page, "light")
            report["alpha_bg_dark"] = capture(page, "dark")
            page.evaluate("() => window.__themeProbe.dispose('p-lower')")

            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=15)
        except subprocess.TimeoutExpired:
            server.kill()
        log_file.close()

    # Explicit expectations: a token that reaches the component must change the
    # computed colour to the declared value in the matching scheme.
    expects = [
        ("page_bg", "backgroundColor", "bg", "light"),
        ("card", "backgroundColor", "surface", "dark"),
        ("retry_button", "backgroundColor", "accent", "light"),
        ("error_text", "color", "error-text", "dark"),
        ("text_secondary", "color", "text-secondary", "light"),
    ]
    expects += [
        (selector, "backgroundColor", token, scheme)
        for token, selector in ROLE_SELECTORS.items()
        for scheme in ("light", "dark")
    ]
    failures = collect_failures(report, expects)

    report["checks"] = {
        "expected": (
            len(expects)
            + len(SHAPE_EXPECTS) * 2
            + 2
            + 2 * (6 + len(ROLE_SELECTORS) + len(SHAPE_EXPECTS))
            + 8
            + 2
            + 2
            + 2
        ),
        "failures": failures,
    }
    target = OUT_DIR / "theme_tokens_verify.json"
    target.write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        "utf-8",
    )
    print(json.dumps(report["checks"], indent=2))
    print("restored_after_dispose:", report["restored_after_dispose"])
    print("undeclared_rejected:", report["undeclared_rejected"])
    print("shape_undeclared_rejected:", report["shape_undeclared_rejected"])
    print("legacy_rejected:", report["legacy_rejected"])
    print(
        "min_focus_ring_contrast:",
        min(report["focus_ring_contrast"].values()),
    )
    print("alpha_focus_ring_contrast:", report["alpha_focus_ring_contrast"])
    print(
        "alpha_background_contrast:",
        report["alpha_background_contrast"],
    )
    print("report:", target)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
