#!/usr/bin/env python3
"""Zero-token WCAG-verified design system & theme generator for Vibe Overdrive.

Deterministically generates cohesive, mathematically WCAG 2.1 AA/AAA-verified
design tokens (CSS, Tailwind v4, JSON, or compact AI summary) directly to disk
so agents spend ~60 tokens instead of ~900+ output tokens inventing CSS.

Strictly Python 3.8+ compatible, stdlib-only, Windows & Unix safe.
"""
from __future__ import annotations

import argparse
import colorsys
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vibe_common as vc  # noqa: E402

RGB = Tuple[int, int, int]

# Minimum baseline raw output tokens saved when generating a studio design system
# directly to disk instead of authoring CSS + verifying contrast in LLM output.
BASELINE_DESIGN_CHARS = 3400

SPACING_SCALE: List[Tuple[str, str]] = [
    ("space-1", "4px"),
    ("space-2", "8px"),
    ("space-3", "12px"),
    ("space-4", "16px"),
    ("space-5", "20px"),
    ("space-6", "24px"),
    ("space-7", "32px"),
    ("space-8", "40px"),
    ("space-9", "48px"),
    ("space-10", "64px"),
    ("space-11", "80px"),
    ("space-12", "96px"),
]

TYPE_SCALE: List[Tuple[str, str]] = [
    ("text-xs", "clamp(0.75rem, 0.72rem + 0.15vw, 0.8125rem)"),
    ("text-sm", "clamp(0.84rem, 0.81rem + 0.16vw, 0.9rem)"),
    ("text-base", "clamp(0.95rem, 0.92rem + 0.18vw, 1.025rem)"),
    ("text-lg", "clamp(1.1rem, 1.04rem + 0.3vw, 1.25rem)"),
    ("text-xl", "clamp(1.3rem, 1.18rem + 0.55vw, 1.6rem)"),
    ("text-2xl", "clamp(1.65rem, 1.42rem + 1.05vw, 2.25rem)"),
    ("text-display", "clamp(2.15rem, 1.7rem + 2.1vw, 3.5rem)"),
]

MOTION_TOKENS: Dict[str, str] = {
    "ease-out": "cubic-bezier(0.2, 0, 0, 1)",
    "dur-fast": "150ms",
    "dur-base": "220ms",
}

THEMES: Dict[str, Dict[str, Any]] = {
    "obsidian": {
        "tagline": "Precision dark developer & AI studio — deep ink, electric amber, hairline borders",
        "fonts": {
            "display": "'Space Grotesk', 'Inter', system-ui, -apple-system, sans-serif",
            "body": "'Inter', system-ui, -apple-system, sans-serif",
            "mono": "'JetBrains Mono', ui-monospace, SFMono-Regular, monospace",
            "google_href": (
                "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700"
                "&family=JetBrains+Mono:wght@400;500&family=Space+Grotesk:wght@500;600;700&display=swap"
            ),
        },
        "radius": {"sm": "6px", "md": "10px", "lg": "14px", "pill": "9999px"},
        "dark": {
            "bg_canvas": "#0a0c10",
            "bg_surface": "#12161f",
            "bg_elevated": "#19202c",
            "bg_hover": "#212938",
            "border_subtle": "rgba(255, 255, 255, 0.08)",
            "border_strong": "rgba(255, 255, 255, 0.16)",
            "ink_primary": "#f2f5f9",
            "ink_secondary": "#9ba6ba",
            "ink_muted": "#727e94",
            "accent": "#f59e0b",
            "status_success": "#34d399",
            "status_warn": "#fbbf24",
            "status_danger": "#f87171",
            "shadows": {
                "sm": "0 1px 2px rgba(0, 0, 0, 0.45)",
                "md": "0 6px 20px rgba(0, 0, 0, 0.50)",
                "lg": "0 16px 40px rgba(0, 0, 0, 0.62)",
            },
        },
        "light": {
            "bg_canvas": "#f7f8fa",
            "bg_surface": "#ffffff",
            "bg_elevated": "#eef1f6",
            "bg_hover": "#e4e9f0",
            "border_subtle": "rgba(15, 23, 42, 0.09)",
            "border_strong": "rgba(15, 23, 42, 0.18)",
            "ink_primary": "#0f172a",
            "ink_secondary": "#475569",
            "ink_muted": "#64748b",
            "accent": "#b45309",
            "status_success": "#047857",
            "status_warn": "#a16207",
            "status_danger": "#b91c1c",
            "shadows": {
                "sm": "0 1px 2px rgba(15, 23, 42, 0.06)",
                "md": "0 6px 18px rgba(15, 23, 42, 0.08)",
                "lg": "0 16px 36px rgba(15, 23, 42, 0.12)",
            },
        },
    },
    "editorial": {
        "tagline": "Magazine & luxury SaaS — warm alabaster/charcoal, serif display, vermilion ink",
        "fonts": {
            "display": "'Instrument Serif', 'Playfair Display', Georgia, serif",
            "body": "'Plus Jakarta Sans', system-ui, -apple-system, sans-serif",
            "mono": "'IBM Plex Mono', ui-monospace, SFMono-Regular, monospace",
            "google_href": (
                "https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500"
                "&family=Instrument+Serif:ital@0;1&family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap"
            ),
        },
        "radius": {"sm": "4px", "md": "8px", "lg": "12px", "pill": "9999px"},
        "dark": {
            "bg_canvas": "#141210",
            "bg_surface": "#1d1a17",
            "bg_elevated": "#27231e",
            "bg_hover": "#312c26",
            "border_subtle": "rgba(246, 241, 233, 0.10)",
            "border_strong": "rgba(246, 241, 233, 0.20)",
            "ink_primary": "#f6f1e9",
            "ink_secondary": "#b8aea2",
            "ink_muted": "#8a8074",
            "accent": "#f26b4e",
            "status_success": "#4ade80",
            "status_warn": "#f59e0b",
            "status_danger": "#fb7185",
            "shadows": {
                "sm": "0 1px 3px rgba(0, 0, 0, 0.42)",
                "md": "0 8px 24px rgba(0, 0, 0, 0.48)",
                "lg": "0 20px 48px rgba(0, 0, 0, 0.60)",
            },
        },
        "light": {
            "bg_canvas": "#faf7f2",
            "bg_surface": "#ffffff",
            "bg_elevated": "#f1ebe1",
            "bg_hover": "#e7dfd1",
            "border_subtle": "rgba(28, 25, 23, 0.10)",
            "border_strong": "rgba(28, 25, 23, 0.22)",
            "ink_primary": "#1c1917",
            "ink_secondary": "#57534e",
            "ink_muted": "#756e67",
            "accent": "#c23616",
            "status_success": "#166534",
            "status_warn": "#9a5404",
            "status_danger": "#b91c1c",
            "shadows": {
                "sm": "0 1px 2px rgba(28, 25, 23, 0.05)",
                "md": "0 6px 20px rgba(28, 25, 23, 0.07)",
                "lg": "0 18px 40px rgba(28, 25, 23, 0.11)",
            },
        },
    },
    "kinetic": {
        "tagline": "High-energy consumer product & fintech — crisp graphite/snow, cobalt punch",
        "fonts": {
            "display": "'Syne', 'Plus Jakarta Sans', system-ui, sans-serif",
            "body": "'DM Sans', system-ui, -apple-system, sans-serif",
            "mono": "'JetBrains Mono', ui-monospace, SFMono-Regular, monospace",
            "google_href": (
                "https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;500;600;700"
                "&family=JetBrains+Mono:wght@400;500&family=Syne:wght@600;700;800&display=swap"
            ),
        },
        "radius": {"sm": "8px", "md": "12px", "lg": "18px", "pill": "9999px"},
        "dark": {
            "bg_canvas": "#0d0f14",
            "bg_surface": "#151922",
            "bg_elevated": "#1e2431",
            "bg_hover": "#272f40",
            "border_subtle": "rgba(248, 250, 252, 0.09)",
            "border_strong": "rgba(248, 250, 252, 0.18)",
            "ink_primary": "#f8fafc",
            "ink_secondary": "#9faac0",
            "ink_muted": "#758299",
            "accent": "#60a5fa",
            "status_success": "#a3e635",
            "status_warn": "#fbbf24",
            "status_danger": "#f87171",
            "shadows": {
                "sm": "0 2px 6px rgba(0, 0, 0, 0.40)",
                "md": "0 10px 26px rgba(0, 0, 0, 0.48)",
                "lg": "0 22px 48px rgba(0, 0, 0, 0.60)",
            },
        },
        "light": {
            "bg_canvas": "#f8fafc",
            "bg_surface": "#ffffff",
            "bg_elevated": "#edf2f8",
            "bg_hover": "#e2eaf4",
            "border_subtle": "rgba(15, 23, 42, 0.09)",
            "border_strong": "rgba(15, 23, 42, 0.18)",
            "ink_primary": "#0b1220",
            "ink_secondary": "#435066",
            "ink_muted": "#627087",
            "accent": "#1d4ed8",
            "status_success": "#3f6212",
            "status_warn": "#a16207",
            "status_danger": "#be123c",
            "shadows": {
                "sm": "0 1px 3px rgba(15, 23, 42, 0.06)",
                "md": "0 8px 22px rgba(29, 78, 216, 0.08)",
                "lg": "0 20px 44px rgba(15, 23, 42, 0.12)",
            },
        },
    },
    "botanical": {
        "tagline": "Calm wellness, climate & craft — warm stone/pine with tactile sage accents",
        "fonts": {
            "display": "'Fraunces', Georgia, serif",
            "body": "'Source Sans 3', system-ui, -apple-system, sans-serif",
            "mono": "'IBM Plex Mono', ui-monospace, SFMono-Regular, monospace",
            "google_href": (
                "https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,500;9..144,600;9..144,700"
                "&family=IBM+Plex+Mono:wght@400;500&family=Source+Sans+3:wght@400;500;600&display=swap"
            ),
        },
        "radius": {"sm": "8px", "md": "14px", "lg": "20px", "pill": "9999px"},
        "dark": {
            "bg_canvas": "#101714",
            "bg_surface": "#17221d",
            "bg_elevated": "#202f28",
            "bg_hover": "#293c33",
            "border_subtle": "rgba(238, 244, 239, 0.10)",
            "border_strong": "rgba(238, 244, 239, 0.20)",
            "ink_primary": "#eef4ef",
            "ink_secondary": "#a2b8ab",
            "ink_muted": "#799183",
            "accent": "#7bc494",
            "status_success": "#6ee7b7",
            "status_warn": "#eab308",
            "status_danger": "#f28b82",
            "shadows": {
                "sm": "0 2px 6px rgba(5, 12, 8, 0.42)",
                "md": "0 10px 26px rgba(5, 12, 8, 0.50)",
                "lg": "0 20px 46px rgba(5, 12, 8, 0.62)",
            },
        },
        "light": {
            "bg_canvas": "#f6f4ef",
            "bg_surface": "#fcfbf8",
            "bg_elevated": "#ebe6dc",
            "bg_hover": "#e0d9cb",
            "border_subtle": "rgba(27, 42, 34, 0.10)",
            "border_strong": "rgba(27, 42, 34, 0.22)",
            "ink_primary": "#1b2a22",
            "ink_secondary": "#465a4e",
            "ink_muted": "#64786c",
            "accent": "#2d6a4f",
            "status_success": "#166534",
            "status_warn": "#9a5804",
            "status_danger": "#b42318",
            "shadows": {
                "sm": "0 1px 3px rgba(27, 42, 34, 0.06)",
                "md": "0 8px 22px rgba(27, 42, 34, 0.08)",
                "lg": "0 18px 40px rgba(27, 42, 34, 0.11)",
            },
        },
    },
    "brutalist": {
        "tagline": "Bold indie & creative portfolio — raw paper/pitch, 0-2px radii, hard offset shadows",
        "fonts": {
            "display": "'Archivo Black', 'Impact', system-ui, sans-serif",
            "body": "'IBM Plex Sans', system-ui, -apple-system, sans-serif",
            "mono": "'Space Mono', ui-monospace, SFMono-Regular, monospace",
            "google_href": (
                "https://fonts.googleapis.com/css2?family=Archivo+Black"
                "&family=IBM+Plex+Sans:wght@400;500;600;700&family=Space+Mono:wght@400;700&display=swap"
            ),
        },
        "radius": {"sm": "0px", "md": "2px", "lg": "2px", "pill": "2px"},
        "dark": {
            "bg_canvas": "#090909",
            "bg_surface": "#141414",
            "bg_elevated": "#1f1f1f",
            "bg_hover": "#2b2b2b",
            "border_subtle": "rgba(247, 247, 242, 0.24)",
            "border_strong": "#f7f7f2",
            "ink_primary": "#f7f7f2",
            "ink_secondary": "#c0c0b6",
            "ink_muted": "#8f8f85",
            "accent": "#ff6a1a",
            "status_success": "#4ade80",
            "status_warn": "#facc15",
            "status_danger": "#ff4d4d",
            "shadows": {
                "sm": "2px 2px 0 0 #f7f7f2",
                "md": "4px 4px 0 0 #f7f7f2",
                "lg": "6px 6px 0 0 #ff6a1a",
            },
        },
        "light": {
            "bg_canvas": "#f4f1e8",
            "bg_surface": "#ffffff",
            "bg_elevated": "#e8e3d5",
            "bg_hover": "#dcd5c3",
            "border_subtle": "rgba(17, 17, 17, 0.28)",
            "border_strong": "#111111",
            "ink_primary": "#111111",
            "ink_secondary": "#3b3b36",
            "ink_muted": "#5c5c54",
            "accent": "#c2410c",
            "status_success": "#15803d",
            "status_warn": "#92400e",
            "status_danger": "#b91c1c",
            "shadows": {
                "sm": "2px 2px 0 0 #111111",
                "md": "4px 4px 0 0 #111111",
                "lg": "6px 6px 0 0 #111111",
            },
        },
    },
    "cyber": {
        "tagline": "Telemetry, gaming & synth dashboard — midnight navy, neon teal, tabular mono",
        "fonts": {
            "display": "'Chakra Petch', 'Space Grotesk', system-ui, sans-serif",
            "body": "'IBM Plex Sans', system-ui, -apple-system, sans-serif",
            "mono": "'JetBrains Mono', ui-monospace, SFMono-Regular, monospace",
            "google_href": (
                "https://fonts.googleapis.com/css2?family=Chakra+Petch:wght@500;600;700"
                "&family=IBM+Plex+Sans:wght@400;500;600&family=JetBrains+Mono:wght@400;500;600&display=swap"
            ),
        },
        "radius": {"sm": "2px", "md": "4px", "lg": "8px", "pill": "9999px"},
        "dark": {
            "bg_canvas": "#070b14",
            "bg_surface": "#0e1526",
            "bg_elevated": "#162038",
            "bg_hover": "#1e2c4c",
            "border_subtle": "rgba(45, 212, 191, 0.16)",
            "border_strong": "rgba(45, 212, 191, 0.36)",
            "ink_primary": "#e8f1ff",
            "ink_secondary": "#95aad0",
            "ink_muted": "#6e83a8",
            "accent": "#2dd4bf",
            "status_success": "#34d399",
            "status_warn": "#f59e0b",
            "status_danger": "#f472b6",
            "shadows": {
                "sm": "0 0 0 1px rgba(45, 212, 191, 0.14)",
                "md": "0 8px 26px rgba(2, 6, 23, 0.65), 0 0 18px rgba(45, 212, 191, 0.10)",
                "lg": "0 18px 46px rgba(2, 6, 23, 0.78), 0 0 28px rgba(45, 212, 191, 0.16)",
            },
        },
        "light": {
            "bg_canvas": "#f2f6fc",
            "bg_surface": "#ffffff",
            "bg_elevated": "#e4ecf7",
            "bg_hover": "#d6e2f3",
            "border_subtle": "rgba(11, 19, 36, 0.12)",
            "border_strong": "rgba(15, 118, 110, 0.32)",
            "ink_primary": "#0b1324",
            "ink_secondary": "#3b4d6b",
            "ink_muted": "#5a6d8e",
            "accent": "#0f766e",
            "status_success": "#047857",
            "status_warn": "#9a5804",
            "status_danger": "#be185d",
            "shadows": {
                "sm": "0 1px 2px rgba(11, 19, 36, 0.06)",
                "md": "0 6px 18px rgba(15, 118, 110, 0.08)",
                "lg": "0 16px 36px rgba(11, 19, 36, 0.12)",
            },
        },
    },
    "warm-minimal": {
        "tagline": "Linear/Notion-inspired calm productivity — warm zinc/sand, refined slate blue",
        "fonts": {
            "display": "'Inter', system-ui, -apple-system, sans-serif",
            "body": "'Inter', system-ui, -apple-system, sans-serif",
            "mono": "'JetBrains Mono', ui-monospace, SFMono-Regular, monospace",
            "google_href": (
                "https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700"
                "&family=JetBrains+Mono:wght@400;500&display=swap"
            ),
        },
        "radius": {"sm": "6px", "md": "8px", "lg": "12px", "pill": "9999px"},
        "dark": {
            "bg_canvas": "#121211",
            "bg_surface": "#1a1a18",
            "bg_elevated": "#232320",
            "bg_hover": "#2d2d29",
            "border_subtle": "rgba(243, 242, 239, 0.09)",
            "border_strong": "rgba(243, 242, 239, 0.18)",
            "ink_primary": "#f3f2ef",
            "ink_secondary": "#a5a49e",
            "ink_muted": "#7c7b75",
            "accent": "#7aa2f7",
            "status_success": "#4ade80",
            "status_warn": "#f59e0b",
            "status_danger": "#f87171",
            "shadows": {
                "sm": "0 1px 2px rgba(0, 0, 0, 0.35)",
                "md": "0 6px 18px rgba(0, 0, 0, 0.42)",
                "lg": "0 16px 38px rgba(0, 0, 0, 0.54)",
            },
        },
        "light": {
            "bg_canvas": "#f9f8f6",
            "bg_surface": "#ffffff",
            "bg_elevated": "#f0eee9",
            "bg_hover": "#e6e3dc",
            "border_subtle": "rgba(24, 24, 22, 0.09)",
            "border_strong": "rgba(24, 24, 22, 0.18)",
            "ink_primary": "#181816",
            "ink_secondary": "#52514d",
            "ink_muted": "#706f69",
            "accent": "#3b5ccc",
            "status_success": "#15803d",
            "status_warn": "#a16207",
            "status_danger": "#b91c1c",
            "shadows": {
                "sm": "0 1px 2px rgba(24, 24, 22, 0.05)",
                "md": "0 6px 16px rgba(24, 24, 22, 0.07)",
                "lg": "0 14px 32px rgba(24, 24, 22, 0.10)",
            },
        },
    },
    "aurora": {
        "tagline": "Creative AI & media studio — deep plum-black / soft pearl, luminous coral",
        "fonts": {
            "display": "'Outfit', 'Plus Jakarta Sans', system-ui, sans-serif",
            "body": "'Plus Jakarta Sans', system-ui, -apple-system, sans-serif",
            "mono": "'Fira Code', ui-monospace, SFMono-Regular, monospace",
            "google_href": (
                "https://fonts.googleapis.com/css2?family=Fira+Code:wght@400;500"
                "&family=Outfit:wght@500;600;700&family=Plus+Jakarta+Sans:wght@400;500;600&display=swap"
            ),
        },
        "radius": {"sm": "8px", "md": "12px", "lg": "16px", "pill": "9999px"},
        "dark": {
            "bg_canvas": "#110c17",
            "bg_surface": "#1a1324",
            "bg_elevated": "#251b33",
            "bg_hover": "#312442",
            "border_subtle": "rgba(246, 241, 252, 0.10)",
            "border_strong": "rgba(246, 241, 252, 0.20)",
            "ink_primary": "#f6f1fc",
            "ink_secondary": "#b7a8c9",
            "ink_muted": "#8a7a9e",
            "accent": "#fb7185",
            "status_success": "#34d399",
            "status_warn": "#fbbf24",
            "status_danger": "#f87171",
            "shadows": {
                "sm": "0 2px 6px rgba(7, 3, 12, 0.45)",
                "md": "0 10px 28px rgba(7, 3, 12, 0.54)",
                "lg": "0 20px 48px rgba(7, 3, 12, 0.66)",
            },
        },
        "light": {
            "bg_canvas": "#faf8fc",
            "bg_surface": "#ffffff",
            "bg_elevated": "#f1ecf7",
            "bg_hover": "#e6def0",
            "border_subtle": "rgba(29, 20, 41, 0.10)",
            "border_strong": "rgba(29, 20, 41, 0.20)",
            "ink_primary": "#1d1429",
            "ink_secondary": "#57496b",
            "ink_muted": "#726487",
            "accent": "#be185d",
            "status_success": "#047857",
            "status_warn": "#a16207",
            "status_danger": "#b91c1c",
            "shadows": {
                "sm": "0 1px 3px rgba(29, 20, 41, 0.06)",
                "md": "0 8px 22px rgba(190, 24, 93, 0.08)",
                "lg": "0 18px 40px rgba(29, 20, 41, 0.12)",
            },
        },
    },
}

THEME_ORDER: Tuple[str, ...] = (
    "obsidian",
    "editorial",
    "kinetic",
    "botanical",
    "brutalist",
    "cyber",
    "warm-minimal",
    "aurora",
)


# ---------------------------------------------------------------------------
# Pure WCAG 2.1 Color Math & Auto-Tuner (stdlib colorsys only)
# ---------------------------------------------------------------------------

def parse_hex(value: str) -> RGB:
    """Parse #RGB, #RRGGBB, or RRGGBB into (r, g, b) ints in 0..255."""
    s = value.strip()
    if s.startswith("#"):
        s = s[1:]
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        raise ValueError("Invalid hex color {!r}: expected #RGB or #RRGGBB".format(value))
    try:
        r = int(s[0:2], 16)
        g = int(s[2:4], 16)
        b = int(s[4:6], 16)
    except ValueError:
        raise ValueError("Invalid hex digits in {!r}".format(value))
    return (r, g, b)


def rgb_to_hex(rgb: RGB) -> str:
    """Format an RGB tuple as lowercase #rrggbb."""
    r = max(0, min(255, int(rgb[0])))
    g = max(0, min(255, int(rgb[1])))
    b = max(0, min(255, int(rgb[2])))
    return "#{:02x}{:02x}{:02x}".format(r, g, b)


def _srgb_to_linear(channel_8bit: int) -> float:
    """Convert an 8-bit sRGB channel (0..255) to WCAG 2.1 linear light."""
    s = channel_8bit / 255.0
    if s <= 0.04045:
        return s / 12.92
    return ((s + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: RGB) -> float:
    """Compute WCAG 2.1 relative luminance: 0.2126*R + 0.7152*G + 0.0722*B."""
    r = _srgb_to_linear(rgb[0])
    g = _srgb_to_linear(rgb[1])
    b = _srgb_to_linear(rgb[2])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(rgb1: RGB, rgb2: RGB) -> float:
    """Compute WCAG 2.1 contrast ratio (L1 + 0.05) / (L2 + 0.05)."""
    l1 = relative_luminance(rgb1)
    l2 = relative_luminance(rgb2)
    hi = l1 if l1 >= l2 else l2
    lo = l2 if l1 >= l2 else l1
    return (hi + 0.05) / (lo + 0.05)


def wcag_grade(ratio: float) -> str:
    """Map contrast ratio to WCAG 2.1 conformance label."""
    if ratio >= 7.0:
        return "AAA"
    if ratio >= 4.5:
        return "AA"
    if ratio >= 3.0:
        return "AA-Lg"
    return "FAIL"


def _hls_to_rgb255(h: float, l: float, s: float) -> RGB:
    """Convert HLS (0..1) to clamped 8-bit RGB tuple."""
    l_clamped = max(0.0, min(1.0, l))
    s_clamped = max(0.0, min(1.0, s))
    r, g, b = colorsys.hls_to_rgb(h % 1.0, l_clamped, s_clamped)
    return (
        max(0, min(255, int(round(r * 255.0)))),
        max(0, min(255, int(round(g * 255.0)))),
        max(0, min(255, int(round(b * 255.0)))),
    )


def tune_for_contrast(
    fg_hex: str,
    bg_hexes: List[str],
    min_ratio: float,
) -> Tuple[str, float, bool]:
    """Tune fg lightness in HLS to satisfy min_ratio against all bg_hexes.

    Returns (hex_color, achieved_min_ratio, was_tuned).
    """
    fg_rgb = parse_hex(fg_hex)
    bgs = [parse_hex(b) for b in bg_hexes]
    cur_min = min(contrast_ratio(fg_rgb, bg) for bg in bgs)
    if cur_min >= min_ratio:
        return (rgb_to_hex(fg_rgb), cur_min, False)

    h, l_orig, s_orig = colorsys.rgb_to_hls(
        fg_rgb[0] / 255.0, fg_rgb[1] / 255.0, fg_rgb[2] / 255.0
    )
    avg_bg_lum = sum(relative_luminance(bg) for bg in bgs) / float(len(bgs))
    # Prefer lighter foreground on dark backgrounds, darker foreground on light backgrounds.
    directions = (1.0, 0.0) if avg_bg_lum < 0.5 else (0.0, 1.0)

    best_rgb = fg_rgb
    best_ratio = cur_min

    for target_l in directions:
        extreme_rgb = _hls_to_rgb255(h, target_l, s_orig)
        extreme_ratio = min(contrast_ratio(extreme_rgb, bg) for bg in bgs)
        if extreme_ratio < min_ratio:
            if extreme_ratio > best_ratio:
                best_rgb = extreme_rgb
                best_ratio = extreme_ratio
            continue

        # Binary search for the lightness closest to l_orig meeting min_ratio.
        lo = l_orig
        hi = target_l
        cand_rgb = extreme_rgb
        cand_ratio = extreme_ratio
        for _ in range(28):
            mid = (lo + hi) * 0.5
            mid_rgb = _hls_to_rgb255(h, mid, s_orig)
            mid_ratio = min(contrast_ratio(mid_rgb, bg) for bg in bgs)
            if mid_ratio >= min_ratio:
                cand_rgb = mid_rgb
                cand_ratio = mid_ratio
                hi = mid
            else:
                lo = mid
        return (rgb_to_hex(cand_rgb), cand_ratio, True)

    return (rgb_to_hex(best_rgb), best_ratio, True)


def pick_button_ink(
    accent_hex: str,
    dark_candidate: str,
    light_candidate: str,
    min_ratio: float = 4.5,
) -> Tuple[str, float]:
    """Select the highest-contrast text color on accent_hex, guaranteeing >= min_ratio."""
    acc_rgb = parse_hex(accent_hex)
    candidates = [dark_candidate, light_candidate, "#050608", "#ffffff"]
    best_hex = "#ffffff"
    best_ratio = 0.0
    # Prefer theme-matched dark/light candidates first when they already clear min_ratio.
    theme_dark = parse_hex(dark_candidate)
    theme_light = parse_hex(light_candidate)
    r_dark = contrast_ratio(theme_dark, acc_rgb)
    r_light = contrast_ratio(theme_light, acc_rgb)
    if r_dark >= r_light and r_dark >= min_ratio:
        return (rgb_to_hex(theme_dark), r_dark)
    if r_light > r_dark and r_light >= min_ratio:
        return (rgb_to_hex(theme_light), r_light)

    for cand in candidates:
        c_rgb = parse_hex(cand)
        ratio = contrast_ratio(c_rgb, acc_rgb)
        if ratio > best_ratio:
            best_ratio = ratio
            best_hex = rgb_to_hex(c_rgb)
    return (best_hex, best_ratio)


def derive_accent_hover(
    accent_hex: str,
    canvas_hex: str,
    accent_ink_hex: str,
    is_dark: bool,
) -> str:
    """Derive a tactile hover shade from accent while maintaining WCAG contrast."""
    rgb = parse_hex(accent_hex)
    h, l, s = colorsys.rgb_to_hls(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    canvas_rgb = parse_hex(canvas_hex)
    ink_rgb = parse_hex(accent_ink_hex)
    deltas = (0.07, -0.07, 0.11, -0.11) if is_dark else (-0.07, 0.07, -0.11, 0.11)
    for d in deltas:
        cand_rgb = _hls_to_rgb255(h, max(0.05, min(0.95, l + d)), s)
        if (
            contrast_ratio(cand_rgb, canvas_rgb) >= 4.5
            and contrast_ratio(cand_rgb, ink_rgb) >= 4.5
        ):
            return rgb_to_hex(cand_rgb)
    # Fallback: subtle shift toward primary direction.
    fallback_l = min(0.95, l + 0.06) if is_dark else max(0.05, l - 0.06)
    return rgb_to_hex(_hls_to_rgb255(h, fallback_l, s))


def derive_accent_soft(accent_hex: str, is_dark: bool) -> str:
    """Return a low-opacity rgba tint for subtle accent surfaces and focus badges."""
    r, g, b = parse_hex(accent_hex)
    alpha = "0.14" if is_dark else "0.11"
    return "rgba({}, {}, {}, {})".format(r, g, b, alpha)


# ---------------------------------------------------------------------------
# Palette Resolution & WCAG Verification
# ---------------------------------------------------------------------------

def resolve_mode_palette(
    theme_name: str,
    mode_name: str,
    custom_accent: Optional[str] = None,
) -> Dict[str, Any]:
    """Build and WCAG-verify a single mode ('dark' or 'light') token dictionary."""
    theme = THEMES[theme_name]
    raw = theme[mode_name]
    is_dark = mode_name == "dark"

    canvas = raw["bg_canvas"]
    surface = raw["bg_surface"]
    elevated = raw["bg_elevated"]
    hover = raw["bg_hover"]

    # Verify/tune inks on both canvas and surface.
    ink_primary, ink_ratio, _ = tune_for_contrast(raw["ink_primary"], [canvas, surface], 7.0)
    ink_secondary, sec_ratio, _ = tune_for_contrast(raw["ink_secondary"], [canvas, surface], 4.5)
    ink_muted, muted_ratio, _ = tune_for_contrast(raw["ink_muted"], [canvas], 3.2)

    # Verify/tune accent (default or user-supplied) on canvas >= 4.5:1.
    requested_accent = custom_accent if custom_accent else raw["accent"]
    accent, acc_ratio, acc_tuned = tune_for_contrast(requested_accent, [canvas], 4.5)

    # Select accessible button text color on accent >= 4.5:1.
    dark_btn_ink = theme["dark"]["bg_canvas"]
    light_btn_ink = "#ffffff"
    accent_ink, btn_ratio = pick_button_ink(accent, dark_btn_ink, light_btn_ink, 4.5)

    accent_hover = derive_accent_hover(accent, canvas, accent_ink, is_dark)
    accent_soft = derive_accent_soft(accent, is_dark)

    # Verify semantic status colors >= 4.5:1 on canvas.
    status_success, succ_ratio, _ = tune_for_contrast(raw["status_success"], [canvas], 4.5)
    status_warn, warn_ratio, _ = tune_for_contrast(raw["status_warn"], [canvas], 4.5)
    status_danger, dang_ratio, _ = tune_for_contrast(raw["status_danger"], [canvas], 4.5)

    colors: Dict[str, str] = {
        "bg-canvas": canvas,
        "bg-surface": surface,
        "bg-elevated": elevated,
        "bg-hover": hover,
        "border-subtle": raw["border_subtle"],
        "border-strong": raw["border_strong"],
        "ink-primary": ink_primary,
        "ink-secondary": ink_secondary,
        "ink-muted": ink_muted,
        "accent": accent,
        "accent-hover": accent_hover,
        "accent-soft": accent_soft,
        "accent-ink": accent_ink,
        "status-success": status_success,
        "status-warn": status_warn,
        "status-danger": status_danger,
    }

    wcag: Dict[str, Any] = {
        "ink_primary": {"ratio": round(ink_ratio, 2), "grade": wcag_grade(ink_ratio)},
        "ink_secondary": {"ratio": round(sec_ratio, 2), "grade": wcag_grade(sec_ratio)},
        "ink_muted": {"ratio": round(muted_ratio, 2), "grade": wcag_grade(muted_ratio)},
        "accent_on_canvas": {
            "ratio": round(acc_ratio, 2),
            "grade": wcag_grade(acc_ratio),
            "tuned": acc_tuned,
            "requested": rgb_to_hex(parse_hex(requested_accent)),
        },
        "accent_ink_on_accent": {"ratio": round(btn_ratio, 2), "grade": wcag_grade(btn_ratio)},
        "status_success": {"ratio": round(succ_ratio, 2), "grade": wcag_grade(succ_ratio)},
        "status_warn": {"ratio": round(warn_ratio, 2), "grade": wcag_grade(warn_ratio)},
        "status_danger": {"ratio": round(dang_ratio, 2), "grade": wcag_grade(dang_ratio)},
        "passed": (
            ink_ratio >= 7.0
            and sec_ratio >= 4.5
            and acc_ratio >= 4.5
            and btn_ratio >= 4.5
            and succ_ratio >= 4.5
            and warn_ratio >= 4.5
            and dang_ratio >= 4.5
        ),
    }

    return {
        "mode": mode_name,
        "colors": colors,
        "shadows": dict(raw["shadows"]),
        "wcag": wcag,
    }


def format_wcag_badge(mode_data: Dict[str, Any]) -> str:
    """Format a compact single-line WCAG verification summary for a mode."""
    w = mode_data["wcag"]
    acc_note = ""
    if w["accent_on_canvas"]["tuned"]:
        acc_note = " (tuned from {})".format(w["accent_on_canvas"]["requested"])
    return (
        "WCAG verified ({mode}): ink {ink:.1f}:1 ({ink_g}) | "
        "secondary {sec:.1f}:1 ({sec_g}) | accent {acc:.1f}:1 ({acc_g}){note} | "
        "btn-ink {btn:.1f}:1 ({btn_g})"
    ).format(
        mode=mode_data["mode"],
        ink=w["ink_primary"]["ratio"],
        ink_g=w["ink_primary"]["grade"],
        sec=w["ink_secondary"]["ratio"],
        sec_g=w["ink_secondary"]["grade"],
        acc=w["accent_on_canvas"]["ratio"],
        acc_g=w["accent_on_canvas"]["grade"],
        note=acc_note,
        btn=w["accent_ink_on_accent"]["ratio"],
        btn_g=w["accent_ink_on_accent"]["grade"],
    )


def build_design_spec(
    theme_name: str,
    mode: str,
    custom_accent: Optional[str] = None,
) -> Dict[str, Any]:
    """Assemble the complete verified design system specification."""
    theme = THEMES[theme_name]
    mode_list = ["dark", "light"] if mode == "both" else [mode]
    modes: Dict[str, Dict[str, Any]] = {}
    for m in mode_list:
        modes[m] = resolve_mode_palette(theme_name, m, custom_accent=custom_accent)

    return {
        "theme": theme_name,
        "tagline": theme["tagline"],
        "mode": mode,
        "fonts": dict(theme["fonts"]),
        "typography": {k: v for k, v in TYPE_SCALE},
        "spacing": {k: v for k, v in SPACING_SCALE},
        "radius": dict(theme["radius"]),
        "motion": dict(MOTION_TOKENS),
        "modes": modes,
        "wcag_passed": all(m["wcag"]["passed"] for m in modes.values()),
    }


# ---------------------------------------------------------------------------
# Output Renderers (css, tailwind, json, summary)
# ---------------------------------------------------------------------------

def _render_color_shadow_vars(mode_data: Dict[str, Any], indent: str = "  ") -> List[str]:
    lines: List[str] = ["{}color-scheme: {};".format(indent, mode_data["mode"])]
    c = mode_data["colors"]
    for key in (
        "bg-canvas",
        "bg-surface",
        "bg-elevated",
        "bg-hover",
        "border-subtle",
        "border-strong",
        "ink-primary",
        "ink-secondary",
        "ink-muted",
        "accent",
        "accent-hover",
        "accent-soft",
        "accent-ink",
        "status-success",
        "status-warn",
        "status-danger",
    ):
        lines.append("{}--{}: {};".format(indent, key, c[key]))
    s = mode_data["shadows"]
    for key in ("sm", "md", "lg"):
        lines.append("{}--shadow-{}: {};".format(indent, key, s[key]))
    return lines


def _render_shared_vars(spec: Dict[str, Any], indent: str = "  ") -> List[str]:
    lines: List[str] = []
    f = spec["fonts"]
    lines.append("{}--font-display: {};".format(indent, f["display"]))
    lines.append("{}--font-body: {};".format(indent, f["body"]))
    lines.append("{}--font-mono: {};".format(indent, f["mono"]))
    for key, val in TYPE_SCALE:
        lines.append("{}--{}: {};".format(indent, key, val))
    for key, val in SPACING_SCALE:
        lines.append("{}--{}: {};".format(indent, key, val))
    r = spec["radius"]
    for key in ("sm", "md", "lg", "pill"):
        lines.append("{}--radius-{}: {};".format(indent, key, r[key]))
    m = spec["motion"]
    for key in ("ease-out", "dur-fast", "dur-base"):
        lines.append("{}--{}: {};".format(indent, key, m[key]))
    return lines


def _render_base_reset() -> List[str]:
    return [
        "/* Base Reset & Craft Utilities */",
        "*, *::before, *::after { box-sizing: border-box; }",
        "body {",
        "  margin: 0;",
        "  background-color: var(--bg-canvas);",
        "  color: var(--ink-primary);",
        "  font-family: var(--font-body);",
        "  font-size: var(--text-base);",
        "  line-height: 1.55;",
        "  -webkit-font-smoothing: antialiased;",
        "  text-rendering: optimizeLegibility;",
        "}",
        "h1, h2, h3, h4 {",
        "  font-family: var(--font-display);",
        "  letter-spacing: -0.02em;",
        "  line-height: 1.15;",
        "  margin: 0;",
        "}",
        "code, pre, kbd { font-family: var(--font-mono); }",
        ":focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }",
        ".tabular-nums { font-variant-numeric: tabular-nums; }",
        "",
        "@media (prefers-reduced-motion: reduce) {",
        "  *, *::before, *::after {",
        "    animation-duration: 0.01ms !important;",
        "    animation-iteration-count: 1 !important;",
        "    transition-duration: 0.01ms !important;",
        "    scroll-behavior: auto !important;",
        "  }",
        "}",
    ]


def render_css(spec: Dict[str, Any]) -> str:
    """Render standard CSS custom properties + base reset utilities."""
    lines: List[str] = [
        "/* Vibe Overdrive Design System — theme: {} | mode: {} */".format(
            spec["theme"], spec["mode"]
        ),
        "/* {} */".format(spec["tagline"]),
        '/* Google Fonts: <link rel="stylesheet" href="{}"> */'.format(
            spec["fonts"]["google_href"]
        ),
    ]
    for m_data in spec["modes"].values():
        lines.append("/* {} */".format(format_wcag_badge(m_data)))
    lines.append("")

    primary_mode = "dark" if "dark" in spec["modes"] else "light"
    if spec["mode"] == "both":
        lines.append(':root, [data-theme="dark"] {')
    else:
        lines.append(":root {")
    lines.extend(_render_color_shadow_vars(spec["modes"][primary_mode]))
    lines.append("")
    lines.extend(_render_shared_vars(spec))
    lines.append("}")

    if spec["mode"] == "both":
        lines.append("")
        lines.append('[data-theme="light"] {')
        lines.extend(_render_color_shadow_vars(spec["modes"]["light"]))
        lines.append("}")

    lines.append("")
    lines.extend(_render_base_reset())
    return "\n".join(lines) + "\n"


def render_tailwind(spec: Dict[str, Any]) -> str:
    """Render Tailwind v4 @theme block + CSS variable bindings."""
    lines: List[str] = [
        "/* Vibe Overdrive Tailwind v4 Theme — theme: {} | mode: {} */".format(
            spec["theme"], spec["mode"]
        ),
        '/* Google Fonts: <link rel="stylesheet" href="{}"> */'.format(
            spec["fonts"]["google_href"]
        ),
    ]
    for m_data in spec["modes"].values():
        lines.append("/* {} */".format(format_wcag_badge(m_data)))
    lines.append("")

    primary_mode = "dark" if "dark" in spec["modes"] else "light"
    if spec["mode"] == "both":
        lines.append(':root, [data-theme="dark"] {')
    else:
        lines.append(":root {")
    lines.extend(_render_color_shadow_vars(spec["modes"][primary_mode]))
    lines.append("")
    lines.extend(_render_shared_vars(spec))
    lines.append("}")

    if spec["mode"] == "both":
        lines.append("")
        lines.append('[data-theme="light"] {')
        lines.extend(_render_color_shadow_vars(spec["modes"]["light"]))
        lines.append("}")

    lines.append("")
    lines.append("@theme {")
    tw_colors = [
        ("canvas", "--bg-canvas"),
        ("surface", "--bg-surface"),
        ("elevated", "--bg-elevated"),
        ("hover", "--bg-hover"),
        ("border-subtle", "--border-subtle"),
        ("border-strong", "--border-strong"),
        ("ink-primary", "--ink-primary"),
        ("ink-secondary", "--ink-secondary"),
        ("ink-muted", "--ink-muted"),
        ("accent", "--accent"),
        ("accent-hover", "--accent-hover"),
        ("accent-soft", "--accent-soft"),
        ("accent-ink", "--accent-ink"),
        ("status-success", "--status-success"),
        ("status-warn", "--status-warn"),
        ("status-danger", "--status-danger"),
    ]
    for tw_name, css_var in tw_colors:
        lines.append("  --color-{}: var({});".format(tw_name, css_var))
    lines.append("  --font-display: var(--font-display);")
    lines.append("  --font-sans: var(--font-body);")
    lines.append("  --font-mono: var(--font-mono);")
    lines.append("  --radius-sm: var(--radius-sm);")
    lines.append("  --radius-md: var(--radius-md);")
    lines.append("  --radius-lg: var(--radius-lg);")
    lines.append("  --shadow-sm: var(--shadow-sm);")
    lines.append("  --shadow-md: var(--shadow-md);")
    lines.append("  --shadow-lg: var(--shadow-lg);")
    lines.append("  --ease-snappy: var(--ease-out);")
    lines.append("}")
    lines.append("")
    lines.extend(_render_base_reset())
    return "\n".join(lines) + "\n"


def render_json(spec: Dict[str, Any]) -> str:
    """Render structured JSON with tokens and WCAG contrast audit report."""
    return json.dumps(spec, indent=2) + "\n"


def _compact_wcag_inline(spec: Dict[str, Any]) -> str:
    """Single-line compact WCAG contrast summary across active modes."""
    parts: List[str] = []
    for m_name, m_data in spec["modes"].items():
        w = m_data["wcag"]
        t = "*" if w["accent_on_canvas"]["tuned"] else ""
        parts.append(
            "{}(ink {:.1f} {}, sec {:.1f} {}, acc {:.1f}{} {}, btn {:.1f} {})".format(
                m_name,
                w["ink_primary"]["ratio"],
                w["ink_primary"]["grade"],
                w["ink_secondary"]["ratio"],
                w["ink_secondary"]["grade"],
                w["accent_on_canvas"]["ratio"],
                t,
                w["accent_on_canvas"]["grade"],
                w["accent_ink_on_accent"]["ratio"],
                w["accent_ink_on_accent"]["grade"],
            )
        )
    return "WCAG: " + " | ".join(parts)


def render_summary(spec: Dict[str, Any]) -> str:
    """Render an ultra-compact ~60-token cheat sheet for LLM context."""
    f = spec["fonts"]
    r = spec["radius"]
    disp = f["display"].split(",")[0].strip().strip("'")
    body = f["body"].split(",")[0].strip().strip("'")
    mono = f["mono"].split(",")[0].strip().strip("'")
    lines: List[str] = [
        "DESIGN {}/{} | {}/{}/{} | rad {}/{}/{}".format(
            spec["theme"], spec["mode"], disp, body, mono, r["sm"], r["md"], r["lg"]
        )
    ]
    for m_name, m_data in spec["modes"].items():
        c = m_data["colors"]
        w = m_data["wcag"]
        t = "*" if w["accent_on_canvas"]["tuned"] else ""
        lines.append(
            "{}: bg={} surf={} ink={}({:.1f}) sec={}({:.1f}) acc={}{}({:.1f}) btn={}({:.1f})".format(
                m_name,
                c["bg-canvas"],
                c["bg-surface"],
                c["ink-primary"],
                w["ink_primary"]["ratio"],
                c["ink-secondary"],
                w["ink_secondary"]["ratio"],
                c["accent"],
                t,
                w["accent_on_canvas"]["ratio"],
                c["accent-ink"],
                w["accent_ink_on_accent"]["ratio"],
            )
        )
    lines.append(
        "Vars: --bg-{canvas,surface,elevated,hover} --border-{subtle,strong} "
        "--ink-{primary,secondary,muted} --accent{,-hover,-soft,-ink} "
        "--status-{success,warn,danger} --space-1..12 --text-{xs..display}"
    )
    return "\n".join(lines) + "\n"


def render_theme_list() -> str:
    """Render compact 1-line-per-theme directory."""
    lines: List[str] = ["THEMES (8 WCAG-verified presets; use --theme <name> --mode dark|light|both):"]
    for name in THEME_ORDER:
        t = THEMES[name]
        disp = t["fonts"]["display"].split(",")[0].strip().strip("'")
        lines.append(
            "  {:<13} dark={} light={} rad={}/{} font={} — {}".format(
                name,
                t["dark"]["accent"],
                t["light"]["accent"],
                t["radius"]["sm"],
                t["radius"]["md"],
                disp,
                t["tagline"],
            )
        )
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vibe_design.py",
        description="Zero-token WCAG 2.1 AA/AAA-verified design system & theme generator.",
    )
    parser.add_argument(
        "--theme",
        choices=list(THEME_ORDER),
        default="obsidian",
        help="Curated aesthetic theme preset (default: obsidian).",
    )
    parser.add_argument(
        "--mode",
        choices=["dark", "light", "both"],
        default="dark",
        help="Color mode to emit (default: dark).",
    )
    parser.add_argument(
        "--accent",
        default=None,
        help='Custom accent hex color (e.g. "#3b82f6"); auto-tuned for WCAG AA contrast.',
    )
    parser.add_argument(
        "--format",
        choices=["css", "tailwind", "json", "summary"],
        default="css",
        help="Output format (default: css).",
    )
    parser.add_argument(
        "--out",
        default=None,
        help="Write full output directly to PATH and print a ~60-token confirmation.",
    )
    parser.add_argument(
        "--list-themes",
        action="store_true",
        help="List all 8 curated themes and exit.",
    )
    parser.add_argument(
        "--no-telemetry",
        action="store_true",
        help="Do not write savings telemetry to .vibe/telemetry.jsonl.",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    vc.configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.list_themes:
        sys.stdout.write(render_theme_list())
        return 0

    custom_accent: Optional[str] = None
    if args.accent is not None:
        try:
            custom_accent = rgb_to_hex(parse_hex(args.accent))
        except ValueError as exc:
            sys.stderr.write("error: {}\n".format(exc))
            return 2

    spec = build_design_spec(args.theme, args.mode, custom_accent=custom_accent)

    if args.format == "css":
        rendered = render_css(spec)
    elif args.format == "tailwind":
        rendered = render_tailwind(spec)
    elif args.format == "json":
        rendered = render_json(spec)
    else:
        rendered = render_summary(spec)

    repo_root: Optional[Path] = None
    if not args.no_telemetry:
        repo_root = vc.find_repo_root(Path(args.out).parent if args.out else Path.cwd())

    if args.out:
        out_path = Path(args.out)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(rendered, encoding="utf-8")
        except OSError as exc:
            sys.stderr.write("error: failed to write {}: {}\n".format(out_path, exc))
            return 1

        line_count = rendered.count("\n")
        byte_count = len(rendered.encode("utf-8"))
        summary_lines = [
            "WROTE {} ({} B, {}L) | {}/{}/{}".format(
                out_path.as_posix(), byte_count, line_count, args.theme, args.mode, args.format
            ),
            _compact_wcag_inline(spec),
            "Vars: --bg-{canvas,surface,elevated,hover} --border-{subtle,strong} "
            "--ink-{primary,secondary,muted} --accent{,-hover,-soft,-ink} "
            "--status-{success,warn,danger} --font-{display,body,mono} "
            "--text-{xs..display} --space-1..12 --radius-{sm,md,lg,pill} "
            "--shadow-{sm,md,lg} --ease-out --dur-{fast,base}",
        ]
        confirm_text = "\n".join(summary_lines)
        raw_chars = len(rendered)
        stats = vc.record_telemetry(
            "vibe_design",
            raw_chars,
            len(confirm_text),
            root=repo_root,
            detail="{} {} {} -> {}".format(args.theme, args.mode, args.format, out_path.name),
            persist=not args.no_telemetry,
        )
        print(confirm_text)
        print(vc.format_savings_footer(stats, extra="zero-token disk write"))
        return 0

    if args.format == "summary":
        full_css_len = len(render_css(spec))
        stats = vc.record_telemetry(
            "vibe_design",
            full_css_len,
            len(rendered),
            root=repo_root,
            detail="{} {} summary".format(args.theme, args.mode),
            persist=not args.no_telemetry,
        )
        sys.stdout.write(rendered)
        print(vc.format_savings_footer(stats, extra="summary mode"))
        return 0

    # Raw css / tailwind / json printed directly to stdout (kept strictly parseable).
    sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
