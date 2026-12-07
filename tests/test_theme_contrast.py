"""WCAG AA regression checks for the shared dark theme's text tokens."""
from pathlib import Path
import re


CSS = (Path(__file__).resolve().parents[1] / "vibeforge-ui.css").read_text()
TOKENS = dict(re.findall(r"--vf-([\w-]+):\s*([^;]+);", CSS))


def rgb(name):
    value = TOKENS[name].strip()
    if value.startswith("#"):
        return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))
    raise AssertionError(f"Expected opaque colour: {name}={value}")


def soft_background(name, base):
    values = re.fullmatch(r"rgba\(([^)]+)\)", TOKENS[name].strip())
    assert values, f"Expected rgba colour: {name}"
    red, green, blue, alpha = map(float, values[1].split(","))
    return tuple(alpha * c / 255 + (1 - alpha) * b
                 for c, b in zip((red, green, blue), base))


def luminance(colour):
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
              for c in colour]
    return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def assert_aa(foreground, background, label):
    light, dark = sorted((luminance(foreground), luminance(background)), reverse=True)
    ratio = (light + 0.05) / (dark + 0.05)
    assert ratio >= 4.5, f"{label}: {ratio:.2f}:1 is below 4.5:1"


def test_normal_and_hover_text_on_dark_surfaces():
    for surface in ("bg", "surface", "surface-raised"):
        for text in ("primary", "primary-hover", "primary-text", "primary-text-hover",
                     "success", "success-text", "danger-text", "warning-text"):
            assert_aa(rgb(text), rgb(surface), f"{text} on {surface}")


def test_badges_active_navigation_and_outline_hover():
    for surface in ("bg", "surface", "surface-raised"):
        for semantic in ("primary", "success", "warning", "danger"):
            background = soft_background(f"{semantic}-soft", rgb(surface))
            assert_aa(rgb(f"{semantic}-text"), background,
                      f"{semantic} badge on {surface}")
        assert_aa(rgb("primary"), soft_background("primary-soft", rgb(surface)),
                  f"outline hover on {surface}")


def test_white_button_text_normal_and_hover():
    for semantic in ("primary", "success", "warning", "danger"):
        for suffix in ("bg", "bg-hover"):
            assert_aa(rgb(f"{semantic}-fg"), rgb(f"{semantic}-{suffix}"),
                      f"{semantic} button {suffix}")
