"""End-to-end: photo -> cup size, volume, current liquid, and a target fill line."""
import math
from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

from . import fitting
from .geometry import Camera, CupGeometry, Ellipse, solve_geometry


@dataclass
class Measurement:
    geometry: CupGeometry
    rim: Ellipse
    bottom: Ellipse
    liquid: Optional[Ellipse]
    capacity_ml: float
    current_ml: float
    liquid_level_cm: Optional[float]
    target_ml: Optional[float] = None
    target_level_cm: Optional[float] = None
    warnings: list = field(default_factory=list)

    @property
    def missing_ml(self):
        if self.target_ml is None:
            return None
        return self.target_ml - self.current_ml

    def summary(self):
        g = self.geometry
        out = {
            "view_angle_deg": round(math.degrees(g.tilt), 1),
            "height_cm": round(g.height, 2),
            "rim_diameter_cm": round(2 * g.rim_radius, 2),
            "bottom_diameter_cm": round(2 * g.bottom_radius, 2),
            "capacity_ml": round(self.capacity_ml),
            "current_ml": round(self.current_ml),
        }
        if self.target_ml is not None:
            out["target_ml"] = round(self.target_ml)
            out["missing_ml"] = round(self.missing_ml)
            out["target_fits"] = self.target_level_cm is not None
        if self.warnings:
            out["warnings"] = self.warnings
        return out


def measure(img, rim_diameter_cm, target_ml=None, wall_cm=0.3, base_cm=0.5,
            camera=None, bbox=None):
    h, w = img.shape[:2]
    cam = camera or Camera.for_image(w, h)
    warnings = []

    cup = fitting.segment_cup(img, bbox)
    rim = fitting.fit_rim(cup)
    tilt = math.asin(min(rim.b / rim.a, 1.0)) + math.atan((cam.cy0 - rim.cy) / cam.f)

    def squash_at(v):
        return math.sin(max(tilt - math.atan((cam.cy0 - v) / cam.f), 0.05))

    # rough start: assume bottom is 80% of the rim width and sits at the mask's lowest row
    ymax = float(np.nonzero(cup.any(1))[0].max())
    a_b = 0.8 * rim.a
    b_b = a_b * squash_at(ymax)
    bottom = Ellipse(rim.cx, ymax - b_b, a_b, b_b)
    g = solve_geometry(cam, rim, bottom, rim_diameter_cm, wall_cm, base_cm)

    # exact refinement against the cup outline
    outline = fitting.outline_points(cup)
    for _ in range(3):  # later passes re-pick the points using the improved fit
        rim_pts = outline[outline[:, 1] <= rim.cy]
        bottom_pts = outline[(outline[:, 1] >= bottom.cy) &
                             (np.abs(outline[:, 0] - bottom.cx) < 0.7 * bottom.a)]
        g = fitting.refine_geometry(g, rim_pts, bottom_pts)
        rim = g.ellipse_at(g.height, g.rim_radius)
        bottom = g.ellipse_at(0.0, g.bottom_radius)
    rim = g.ellipse_at(g.height, g.rim_radius)
    bottom = g.ellipse_at(0.0, g.bottom_radius)

    deg = math.degrees(g.tilt)
    if deg < 15:
        warnings.append("Shot almost from the side: rim is hard to read. Aim ~30-45 deg from above.")
    if deg > 75:
        warnings.append("Shot almost from above: height is hard to read. Aim ~30-45 deg from above.")
    elif deg > 55:
        warnings.append("Steep shot: height is less precise (up to ~10%). Best is ~30-45 deg.")

    liquid_ellipse, level = None, None
    liquid_mask = fitting.segment_liquid(img, cup, rim, g)
    if liquid_mask is not None:
        level = fitting.fit_level(g, liquid_mask, fitting.rim_band(g, rim, cup.shape))
        liquid_ellipse = g.ellipse_at(level, float(g.inner_radius(level)))
    current = g.volume_to_level(level) if level is not None else 0.0

    m = Measurement(g, rim, bottom, liquid_ellipse, g.capacity, current, level, warnings=warnings)
    if target_ml is not None:
        m.target_ml = float(target_ml)
        m.target_level_cm = g.level_for_volume(target_ml)
        if m.target_level_cm is None:
            warnings.append(f"Target {target_ml:.0f} ml is more than the cup holds "
                            f"({m.capacity_ml:.0f} ml).")
    return m


# ---------- drawing ----------

GREEN = (80, 200, 60)
ORANGE = (0, 140, 255)
WHITE = (255, 255, 255)


def _draw_level(img, e: Ellipse, color, thick):
    c = (int(round(e.cx)), int(round(e.cy)))
    ax = (max(int(round(e.a)), 1), max(int(round(e.b)), 1))
    cv2.ellipse(img, c, ax, 0, 180, 360, color, max(thick // 2, 1), cv2.LINE_AA)  # back half
    cv2.ellipse(img, c, ax, 0, 0, 180, color, thick, cv2.LINE_AA)                # front half


def _label(img, text, org, color, scale, right_align=False):
    font = cv2.FONT_HERSHEY_SIMPLEX
    th = max(int(scale * 2), 1)
    (tw, tht), base = cv2.getTextSize(text, font, scale, th)
    x, y = int(org[0] - (tw if right_align else 0)), int(org[1])
    x = min(max(x, 4), img.shape[1] - tw - 8)
    cv2.rectangle(img, (x - 4, y - tht - 6), (x + tw + 4, y + base + 2), (0, 0, 0), -1)
    cv2.putText(img, text, (x, y), font, scale, color, th, cv2.LINE_AA)


def annotate(img, m: Measurement):
    out = img.copy()
    g = m.geometry
    scale = img.shape[1] / 900
    thick = max(int(3 * scale), 2)

    if m.liquid_level_cm is not None:
        e = g.ellipse_at(m.liquid_level_cm, g.inner_radius(m.liquid_level_cm))
        _draw_level(out, e, GREEN, thick)
        _label(out, f"Now: {m.current_ml:.0f} ml", (e.cx - e.a - 12 * scale, e.cy + 10 * scale),
               GREEN, 0.8 * scale, right_align=True)

    if m.target_ml is not None and m.target_level_cm is not None:
        e = g.ellipse_at(m.target_level_cm, g.inner_radius(m.target_level_cm))
        _draw_level(out, e, ORANGE, thick)
        _label(out, f"Fill to: {m.target_ml:.0f} ml", (e.cx + e.a + 12 * scale, e.cy + 10 * scale),
               ORANGE, 0.8 * scale)

    lines = [f"Cup: {m.capacity_ml:.0f} ml  (h {g.height:.1f} cm)",
             f"In cup now: {m.current_ml:.0f} ml"]
    if m.target_ml is not None:
        miss = m.missing_ml
        lines.append(f"Missing: {miss:.0f} ml" if miss >= 0 else f"Too much by: {-miss:.0f} ml")
        if m.target_level_cm is None:
            lines.append("Target does not fit!")
    for i, t in enumerate(lines):
        _label(out, t, (14 * scale, (40 + 42 * i) * scale), WHITE, 0.9 * scale)
    return out
