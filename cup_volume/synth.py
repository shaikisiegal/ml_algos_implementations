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
    roll_deg: float = 0.0          # phone rotated sideways
    y_shift: float = 0.0           # cup higher/lower in the frame (cm)
    background: tuple = (150, 175, 200)   # BGR
    textured: bool = False         # speckled stone-like counter instead of a plain one
    liquid: tuple = (30, 60, 110)  # BGR body colour; the surface is drawn lighter
    # realism (all off by default, so the plain scenes stay as they were)
    transparency: float = 0.0      # 0 = milky/opaque cup, 0.85 = clear glass
    liquid_opacity: float = 1.0    # <1: background faintly visible through the liquid
    reflections: float = 0.0       # strength of highlights (0..1)
    shadow: float = 0.0            # how dark the cast shadow is (0..1)
    light_azimuth_deg: float = 30.0   # where the light comes from (0 = from the right)
    light_elevation_deg: float = 50.0
    bright_rim: bool = False       # rim shows as a bright highlight instead of a dark line


GLASS = (225, 215, 205)
RIM = (120, 110, 100)


def _truth_geometry(sc: Scene) -> CupGeometry:
    cam = Camera.for_image(sc.width, sc.height_px, sc.focal_35mm)
    t = math.radians(sc.tilt_deg)
    s, c = math.sin(t), math.cos(t)
    # camera aims at the cup's mid-height; bottom centre in camera frame:
    mid_up, mid_depth = 0.0, sc.distance
    bottom_up = mid_up - sc.height / 2 * c
    bottom_depth = mid_depth + sc.height / 2 * s
    return CupGeometry(cam, t, sc.x_offset, bottom_up + sc.y_shift, bottom_depth, sc.height,
                       sc.rim_diameter / 2, sc.bottom_diameter / 2, sc.wall, sc.base,
                       roll=math.radians(sc.roll_deg))


def _stone_background(sc: Scene, rng):
    """Busy counter: random blobs of related colours, like granite or terrazzo."""
    img = np.empty((sc.height_px, sc.width, 3), np.uint8)
    img[:] = sc.background
    base = np.array(sc.background, float)
    for _ in range(400):
        c = np.clip(base + rng.normal(0, 35, 3), 0, 255)
        if rng.random() < 0.08:
            c = np.array([225, 225, 230]) + rng.normal(0, 10, 3)   # occasional white chip
        center = (int(rng.integers(0, sc.width)), int(rng.integers(0, sc.height_px)))
        axes = (int(rng.integers(8, 60)), int(rng.integers(6, 40)))
        cv2.ellipse(img, center, axes, float(rng.uniform(0, 180)), 0, 360,
                    tuple(float(v) for v in np.clip(c, 0, 255)), -1, cv2.LINE_AA)
    return cv2.GaussianBlur(img, (5, 5), 0)


def _circle_polygon(g: CupGeometry, z, radius, n=180):
    return np.round(g.project_circle(z, radius, n) * 16).astype(np.int32)  # 4-bit subpixel


def _poly_mask(shape, pts):
    m = np.zeros(shape, np.uint8)
    cv2.fillPoly(m, [np.round(pts * 16).astype(np.int32)], 1, cv2.LINE_AA, shift=4)
    return m


def _frustum_mask(g, shape, z0, z1, radius_fn, n=180):
    """Image region of a frustum (convex: hull of its end circles)."""
    pts = np.concatenate([g.project_circle(z0, float(radius_fn(z0)), n),
                          g.project_circle(z1, float(radius_fn(z1)), n)])
    hull = cv2.convexHull(np.round(pts * 16).astype(np.int32))
    m = np.zeros(shape, np.uint8)
    cv2.fillConvexPoly(m, hull, 1, cv2.LINE_AA, shift=4)
    return m


def _soft(mask, k):
    """Anti-aliased / feathered mask as float in [0, 1]."""
    k = max(int(k) | 1, 1)
    return cv2.GaussianBlur(mask.astype(np.float32), (k, k), 0)


def _refracted(bg, g, axis_u):
    """What the background looks like through the cup: blurred and squeezed toward the axis."""
    h, w = bg.shape[:2]
    xs, ys = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    map_x = axis_u + (xs - axis_u) * 1.15
    map_y = ys + 4.0
    out = cv2.remap(bg, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
    return cv2.GaussianBlur(out, (7, 7), 0)


def render(sc: Scene):
    g = _truth_geometry(sc)
    rng = np.random.default_rng(sc.seed)
    shape = (sc.height_px, sc.width)
    if sc.textured:
        bg = _stone_background(sc, rng).astype(np.float32)
    else:
        bg = np.empty((*shape, 3), np.float32)
        bg[:] = sc.background

    # ---- cast shadow on the table (drawn before the cup, so the cup covers part of it)
    if sc.shadow > 0:
        el, az = math.radians(sc.light_elevation_deg), math.radians(sc.light_azimuth_deg)
        reach = sc.height / math.tan(el)                       # rim's shadow offset on the table
        dx, dy = -reach * math.cos(az), -reach * math.sin(az)  # away from the light
        phi = np.linspace(0, 2 * math.pi, 180, endpoint=False)
        base = g.project_points(g.bottom_radius * np.cos(phi), g.bottom_radius * np.sin(phi), np.zeros(180))
        top = g.project_points(dx + g.rim_radius * np.cos(phi), dy + g.rim_radius * np.sin(phi), np.zeros(180))
        hull = cv2.convexHull(np.concatenate([base, top]).astype(np.float32))[:, 0, :]
        sh = _soft(_poly_mask(shape, hull), 0.06 * g.ellipse_at(0, g.bottom_radius).a + 3)
        # clear glass lets light through, so its shadow is lighter
        bg *= (1 - sc.shadow * (1 - 0.5 * sc.transparency) * sh)[..., None]

    img = bg.copy()
    cup = _soft(_frustum_mask(g, shape, 0, sc.height, g.outer_radius), 3)
    axis_u = g.ellipse_at(sc.height / 2, 1).cx

    # ---- glass: a mix of the cup's own colour and the background seen through it
    through = _refracted(bg, g, axis_u)
    glass = (1 - sc.transparency) * np.array(GLASS, np.float32) + sc.transparency * through
    # walls are seen edge-on at the sides, so they look darker/denser there (Fresnel)
    dist = cv2.distanceTransform((cup > 0.5).astype(np.uint8), cv2.DIST_L2, 5)
    edge_w = max(0.035 * g.ellipse_at(sc.height, g.rim_radius).a, 3)
    edge = np.clip(1 - dist / edge_w, 0, 1)[..., None] * (0.25 + 0.5 * sc.transparency)
    glass = glass * (1 - edge) + np.array([90, 90, 90], np.float32) * edge
    img = img * (1 - cup[..., None]) + glass * cup[..., None]

    # ---- liquid: body, then the lighter surface seen from above
    if sc.liquid_level > sc.base:
        surface_col = np.array([min(255, v * 1.6 + 25) for v in sc.liquid], np.float32)
        body = _soft(_frustum_mask(g, shape, sc.base, sc.liquid_level, g.inner_radius), 3)
        top_pts = g.project_circle(sc.liquid_level, float(g.inner_radius(sc.liquid_level)), 180)
        surf = _soft(_poly_mask(shape, top_pts), 3)
        lq = sc.liquid_opacity * np.array(sc.liquid, np.float32) + (1 - sc.liquid_opacity) * through
        sq = sc.liquid_opacity * surface_col + (1 - sc.liquid_opacity) * through
        img = img * (1 - body[..., None]) + lq * body[..., None]
        img = img * (1 - surf[..., None]) + sq * surf[..., None]

    # ---- rim
    rim_col = (245, 245, 245) if sc.bright_rim else RIM
    layer = np.zeros(shape, np.uint8)
    for r in (g.rim_radius - 0.06, g.rim_radius - g.wall + 0.06):
        cv2.polylines(layer, [_circle_polygon(g, sc.height, r)], True, 255, 2, cv2.LINE_AA, shift=4)
    a = cv2.GaussianBlur(layer, (3, 3), 0).astype(np.float32)[..., None] / 255
    img = img * (1 - a) + np.array(rim_col, np.float32) * a

    # ---- reflections: vertical streaks on the front of the cup, glint on the liquid
    if sc.reflections > 0:
        hl = np.zeros(shape, np.float32)
        a_px = g.ellipse_at(sc.height, g.rim_radius).a
        light_phi = math.radians(sc.light_azimuth_deg)
        for k, phi in enumerate((-math.pi / 2 + 0.6 * math.cos(light_phi), -math.pi / 2 - 0.9)):
            zs = np.linspace(0.08 * sc.height, 0.92 * sc.height, 40)
            rr = g.outer_radius(zs) - 0.02
            pts = g.project_points(rr * math.cos(phi), rr * math.sin(phi), zs)
            cv2.polylines(hl, [np.round(pts).astype(np.int32)], False, 1.0 if k == 0 else 0.5,
                          max(int(0.06 * a_px), 2), cv2.LINE_AA)
        if sc.liquid_level > sc.base:
            e = g.ellipse_at(sc.liquid_level, float(g.inner_radius(sc.liquid_level)))
            cv2.ellipse(hl, (int(e.cx + 0.3 * e.a), int(e.cy - 0.2 * e.b)),
                        (max(int(0.15 * e.a), 2), max(int(0.06 * e.a), 1)), -15, 0, 360, 0.8, -1, cv2.LINE_AA)
        hl = cv2.GaussianBlur(hl, (0, 0), max(0.02 * a_px, 1.5)) * sc.reflections
        img = img * (1 - hl[..., None]) + 255 * hl[..., None]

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
