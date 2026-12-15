"""End-to-end: photo -> cup size, volume, current liquid, and a target fill line."""
import math
from dataclasses import dataclass, field, replace
from typing import Optional

import cv2
import numpy as np

from . import fitting
from .geometry import Camera, CupGeometry, Ellipse, solve_geometry


# Near the bottom or the brim the exact amount isn't worth chasing: report a state instead.
EMPTY_BELOW = 0.05   # less than 5% of the cup -> "empty"
FULL_ABOVE = 0.90    # more than 90% of the cup -> "full"


def fill_state(current_ml, capacity_ml):
    if current_ml < EMPTY_BELOW * capacity_ml:
        return "empty"
    if current_ml > FULL_ABOVE * capacity_ml:
        return "full"
    return "partial"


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
    fit_quality: float = 1.0   # share of the outline the fitted cup matches (1.0 = all)
    state: str = "partial"     # "empty", "partial" or "full"

    @property
    def missing_ml(self):
        if self.target_ml is None:
            return None
        return self.target_ml - self.current_ml

    def summary(self):
        g = self.geometry
        out = {
            "view_angle_deg": round(math.degrees(g.tilt), 1),
            "phone_roll_deg": round(math.degrees(g.roll), 1),
            "height_cm": round(g.height, 2),
            "rim_diameter_cm": round(2 * g.rim_radius, 2),
            "bottom_diameter_cm": round(2 * g.bottom_radius, 2),
            "capacity_ml": round(self.capacity_ml),
            "fit_quality": round(self.fit_quality, 2),
            "state": self.state,
            "current_ml": round(self.current_ml),
        }
        if self.target_ml is not None:
            out["target_ml"] = round(self.target_ml)
            out["missing_ml"] = round(self.missing_ml)
            out["target_fits"] = self.target_level_cm is not None
        if self.warnings:
            out["warnings"] = self.warnings
        return out


def rescale(g, k):
    """Same picture, whole scene k times bigger (and k times farther away)."""
    return replace(g, axis_x=g.axis_x * k, bottom_up=g.bottom_up * k,
                   bottom_depth=g.bottom_depth * k, height=g.height * k,
                   rim_radius=g.rim_radius * k, bottom_radius=g.bottom_radius * k)


def scale_to_capacity(g, capacity_ml):
    """Scale factor that makes the cup hold exactly `capacity_ml` when full to the brim."""
    lo, hi = 0.2, 5.0
    for _ in range(50):
        mid = (lo * hi) ** 0.5
        if rescale(g, mid).capacity < capacity_ml:
            lo = mid
        else:
            hi = mid
    return (lo * hi) ** 0.5


def measure(img, rim_diameter_cm=None, target_ml=None, wall_cm=0.3, base_cm=0.5,
            camera=None, bbox=None, known_capacity_ml=None):
    """Give either the rim diameter (ruler) or the cup's known full volume to set the scale."""
    if rim_diameter_cm is None and known_capacity_ml is None:
        raise ValueError("Need rim_diameter_cm or known_capacity_ml to know the real size.")
    # The fit always runs at a fixed nominal size and is scaled afterwards, so the
    # shape found never depends on the size given (the picture is the same at any scale).
    NOMINAL = 8.0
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
    g = solve_geometry(cam, rim, bottom, NOMINAL, wall_cm, base_cm)

    # exact refinement: predicted outline vs the cup's outline
    outline = fitting.outline_points(cup)
    g = fitting.refine_geometry(g, outline,
                                fitting.inner_edge_distance(img, cup))
    if known_capacity_ml is not None:
        g = rescale(g, scale_to_capacity(g, known_capacity_ml))
    else:
        g = rescale(g, rim_diameter_cm / NOMINAL)
    rim = g.ellipse_at(g.height, g.rim_radius)
    bottom = g.ellipse_at(0.0, g.bottom_radius)

    quality = fitting.fit_quality(g, outline)
    at_limit = abs(math.degrees(g.roll)) > 19 or not 6 < math.degrees(g.tilt) < 84
    if quality < 0.75 or at_limit:
        warnings.append(f"Unreliable fit (outline match {quality:.0%}). Retake the photo, "
                        "or draw the box tighter around the cup.")
    deg = math.degrees(g.tilt)
    if deg < 15:
        warnings.append("Shot almost from the side: rim is hard to read. Aim ~30-45 deg from above.")
    if deg > 75:
        warnings.append("Shot almost from above: height is hard to read. Aim ~30-45 deg from above.")
    elif deg > 55:
        warnings.append("Steep shot: height is less precise (up to ~10%). Best is ~30-45 deg.")

    liquid_ellipse, level = None, None
    level = fitting.fit_level(img, g, cup, fitting.rim_band(g, rim, cup.shape))
    if level is not None:
        liquid_ellipse = g.ellipse_at(level, float(g.inner_radius(level)))
    current = g.volume_to_level(level) if level is not None else 0.0
    state = fill_state(current, g.capacity)
    if state == "empty":
        current, level, liquid_ellipse = 0.0, None, None
    elif state == "full":
        current, level, liquid_ellipse = g.capacity, None, None

    m = Measurement(g, rim, bottom, liquid_ellipse, g.capacity, current, level, warnings=warnings,
                    fit_quality=quality, state=state)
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


def _draw_level(img, g, z, color, thick):
    """Draw the inner-wall circle at height z: back half thin, front half thick.
    Returns its leftmost and rightmost image points (for labels)."""
    pts = g.project_circle(z, float(g.inner_radius(z)), 360)
    back, front = pts[:181], np.concatenate([pts[180:], pts[:1]])
    for part, t in ((back, max(thick // 2, 1)), (front, thick)):
        cv2.polylines(img, [np.round(part * 16).astype(np.int32)], False, color, t,
                      cv2.LINE_AA, shift=4)
    return pts[np.argmin(pts[:, 0])], pts[np.argmax(pts[:, 0])]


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
        left, _ = _draw_level(out, g, m.liquid_level_cm, GREEN, thick)
        _label(out, f"Now: {m.current_ml:.0f} ml", (left[0] - 12 * scale, left[1] + 10 * scale),
               GREEN, 0.8 * scale, right_align=True)

    if m.target_ml is not None and m.target_level_cm is not None:
        _, right = _draw_level(out, g, m.target_level_cm, ORANGE, thick)
        _label(out, f"Fill to: {m.target_ml:.0f} ml", (right[0] + 12 * scale, right[1] + 10 * scale),
               ORANGE, 0.8 * scale)

    now = {"empty": "Cup is empty", "full": "Cup is full"}.get(m.state, f"In cup now: {m.current_ml:.0f} ml")
    lines = [f"Cup: {m.capacity_ml:.0f} ml  (h {g.height:.1f} cm)", now]
    if m.target_ml is not None:
        miss = m.missing_ml
        lines.append(f"Missing: {miss:.0f} ml" if miss >= 0 else f"Too much by: {-miss:.0f} ml")
        if m.target_level_cm is None:
            lines.append("Target does not fit!")
    for i, t in enumerate(lines):
        _label(out, t, (14 * scale, (40 + 42 * i) * scale), WHITE, 0.9 * scale)
    return out
