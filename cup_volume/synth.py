"""Render a synthetic photo of a glass with liquid, with an exact known answer.

Used for testing the pipeline: we know the true size, volume and liquid level.
"""
import math
from dataclasses import dataclass

import cv2
import numpy as np

from .geometry import Camera, CupGeometry


@dataclass
class Scene:
    rim_diameter: float = 8.0      # cm (outer)
    bottom_diameter: float = 6.0   # cm (outer)
    height: float = 10.0           # cm
    wall: float = 0.3
    base: float = 0.5
    liquid_level: float = 5.0      # cm above the table (0 = empty)
    tilt_deg: float = 40.0         # camera looking down
    distance: float = 35.0         # camera to cup centre (cm)
    x_offset: float = 0.0          # cup shifted sideways (cm)
    width: int = 900
    height_px: int = 1200
    focal_35mm: float = 26.0
    seed: int = 0


BACKGROUND = (150, 175, 200)   # BGR: light wood
GLASS = (225, 215, 205)
RIM = (120, 110, 100)
LIQUID = (30, 60, 110)         # coffee
SURFACE = (70, 120, 170)


def _truth_geometry(sc: Scene) -> CupGeometry:
    cam = Camera.for_image(sc.width, sc.height_px, sc.focal_35mm)
    t = math.radians(sc.tilt_deg)
    s, c = math.sin(t), math.cos(t)
    # camera aims at the cup's mid-height; bottom centre in camera frame:
    mid_up, mid_depth = 0.0, sc.distance
    bottom_up = mid_up - sc.height / 2 * c
    bottom_depth = mid_depth + sc.height / 2 * s
    return CupGeometry(cam, t, sc.x_offset, bottom_up, bottom_depth, sc.height,
                       sc.rim_diameter / 2, sc.bottom_diameter / 2, sc.wall, sc.base)


def _circle_polygon(g: CupGeometry, z, radius, n=180):
    return np.round(g.project_circle(z, radius, n) * 16).astype(np.int32)  # 4-bit subpixel


def render(sc: Scene):
    g = _truth_geometry(sc)
    img = np.empty((sc.height_px, sc.width, 3), np.uint8)
    img[:] = BACKGROUND
    fill = lambda poly, col: cv2.fillPoly(img, [poly], col, cv2.LINE_AA, shift=4)

    for z in np.linspace(0, sc.height, 150):
        fill(_circle_polygon(g, z, g.outer_radius(z)), GLASS)
    if sc.liquid_level > sc.base:
        for z in np.linspace(sc.base, sc.liquid_level, 120):
            fill(_circle_polygon(g, z, g.inner_radius(z)), LIQUID)
        fill(_circle_polygon(g, sc.liquid_level, g.inner_radius(sc.liquid_level)), SURFACE)
    # rim strokes sit just inside the edges, like a real rim (a stroke would otherwise poke out)
    for r in (g.rim_radius - 0.06, g.rim_radius - g.wall + 0.06):
        cv2.polylines(img, [_circle_polygon(g, sc.height, r)], True, RIM, 2, cv2.LINE_AA, shift=4)

    rng = np.random.default_rng(sc.seed)
    img = np.clip(img + rng.normal(0, 4, img.shape), 0, 255).astype(np.uint8)
    img = cv2.GaussianBlur(img, (3, 3), 0)

    truth = {
        "capacity_ml": g.capacity,
        "current_ml": g.volume_to_level(sc.liquid_level),
        "height_cm": sc.height,
        "bottom_diameter_cm": sc.bottom_diameter,
        "liquid_level_cm": sc.liquid_level,
        "geometry": g,
    }
    return img, truth
