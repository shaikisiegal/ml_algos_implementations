"""Cup geometry from an angled photo.

Model: the cup is a truncated cone (frustum) standing upright on a table.
Horizontal circles on it (rim, bottom, liquid surface) appear as ellipses
whose major axis is horizontal. A pinhole camera, tilted down by `tilt`,
looks at the cup with no roll.

Units: pixels in the image, centimetres in the world (1 cm^3 = 1 ml).
"""
import math
from dataclasses import dataclass

import numpy as np


@dataclass
class Ellipse:
    """Axis-aligned ellipse in the image: a = horizontal semi-axis, b = vertical."""
    cx: float
    cy: float
    a: float
    b: float


@dataclass
class Camera:
    f: float    # focal length in pixels
    cx0: float  # principal point (image centre)
    cy0: float

    @staticmethod
    def for_image(width, height, focal_35mm=26.0):
        """Phone-camera default: a 35mm-equivalent focal length mapped to pixels."""
        diag = math.hypot(width, height)
        return Camera(f=focal_35mm / 43.27 * diag, cx0=width / 2, cy0=height / 2)


@dataclass
class CupGeometry:
    camera: Camera
    tilt: float           # camera tilt below horizontal (radians)
    axis_x: float         # cup axis position in camera coords (cm)
    bottom_up: float      # bottom centre: "up" coordinate in camera frame (cm)
    bottom_depth: float   # bottom centre: distance along optical axis (cm)
    height: float         # outer height (cm)
    rim_radius: float     # outer radius at the rim (cm)
    bottom_radius: float  # outer radius at the bottom (cm)
    wall: float = 0.3     # wall thickness (cm)
    base: float = 0.5     # bottom thickness (cm)
    roll: float = 0.0     # phone rotated sideways (radians, + = clockwise in the image)

    # ---- shape ----
    def outer_radius(self, z):
        t = np.clip(np.asarray(z, float) / self.height, 0.0, 1.0)
        return self.bottom_radius + (self.rim_radius - self.bottom_radius) * t

    def inner_radius(self, z):
        return np.maximum(self.outer_radius(z) - self.wall, 0.0)

    # ---- volume ----
    def volume_to_level(self, z):
        """Inner volume (ml) from the inside bottom up to height z (z measured from the table)."""
        z = float(np.clip(z, self.base, self.height))
        if z <= self.base:
            return 0.0
        zs = np.linspace(self.base, z, 2001)
        return float(np.trapezoid(math.pi * self.inner_radius(zs) ** 2, zs))

    @property
    def capacity(self):
        return self.volume_to_level(self.height)

    def level_for_volume(self, ml):
        """Height (from the table) the liquid must reach to hold `ml`. None if it doesn't fit."""
        if ml <= 0:
            return self.base
        if ml > self.capacity:
            return None
        lo, hi = self.base, self.height
        for _ in range(60):
            mid = (lo + hi) / 2
            if self.volume_to_level(mid) < ml:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2

    # ---- projection back into the image ----
    def axis_point(self, z):
        """Camera-frame (up, depth) of the point on the cup axis at height z."""
        s, c = math.sin(self.tilt), math.cos(self.tilt)
        return self.bottom_up + z * c, self.bottom_depth - z * s

    def ellipse_at(self, z, radius):
        """Image ellipse of the horizontal circle at height z with the given radius."""
        cam = self.camera
        up, depth = self.axis_point(z)
        v = cam.cy0 - cam.f * up / depth
        u = cam.cx0 + cam.f * self.axis_x / depth
        a = cam.f * radius / depth
        elevation = self.tilt - math.atan((cam.cy0 - v) / cam.f)
        return Ellipse(u, v, a, a * math.sin(max(elevation, 0.0)))

    def project_points(self, x, away, z):
        """Image points of world points given relative to the cup axis: `x` sideways,
        `away` horizontally away from the camera, `z` height above the table (cm)."""
        cam = self.camera
        s, c = math.sin(self.tilt), math.cos(self.tilt)
        x, away, z = (np.asarray(t, float) for t in (x, away, z))
        up = self.bottom_up + z * c + away * s
        depth = self.bottom_depth - z * s + away * c
        u = cam.f * (self.axis_x + x) / depth
        v = -cam.f * up / depth
        if self.roll:
            c_, s_ = math.cos(self.roll), math.sin(self.roll)
            u, v = c_ * u - s_ * v, s_ * u + c_ * v
        return np.stack([cam.cx0 + u, cam.cy0 + v], -1)

    def project_circle(self, z, radius, n=360):
        """Exact pinhole projection of the 3D horizontal circle (height z, given radius).

        Returns an (n, 2) array of image points; index 0..n/2 is the far (back) half.
        """
        phi = np.linspace(0, 2 * math.pi, n, endpoint=False)
        return self.project_points(radius * np.cos(phi), radius * np.sin(phi), np.full(n, float(z)))

    def level_from_ellipse_center(self, v):
        """Height above the table of a horizontal circle whose ellipse centre is at image row v."""
        return _height_offset(self.camera, self.tilt, self.bottom_up, self.bottom_depth, v)


def _height_offset(cam, tilt, up0, depth0, v):
    """How far up the axis (cm) from reference point (up0, depth0) a point projecting to row v lies.

    A point dz higher on the axis sits at (up0 + dz*cos(tilt), depth0 - dz*sin(tilt)).
    Solving  v = cy0 - f*up/depth  for dz gives the expression below.
    """
    s, c = math.sin(tilt), math.cos(tilt)
    k = cam.cy0 - v
    return (k * depth0 - cam.f * up0) / (k * s + cam.f * c)


def solve_geometry(cam, rim, bottom, rim_diameter_cm, wall=0.3, base=0.5):
    """Recover the cup's real size and pose from the rim and bottom ellipses.

    The known rim diameter fixes the scale (how far the cup is from the camera).
    The rim ellipse's squash (b/a) gives the viewing angle.
    """
    rim_r = rim_diameter_cm / 2
    # viewing angle of the ray to the rim centre, then camera tilt
    phi = math.asin(float(np.clip(rim.b / rim.a, 0.0, 1.0)))
    alpha = math.atan((cam.cy0 - rim.cy) / cam.f)
    tilt = phi + alpha

    rim_depth = cam.f * rim_r / rim.a
    rim_up = (cam.cy0 - rim.cy) * rim_depth / cam.f
    axis_x = (rim.cx - cam.cx0) * rim_depth / cam.f

    height = -_height_offset(cam, tilt, rim_up, rim_depth, bottom.cy)
    if height <= 0:
        height = 2 * rim_r  # rough start went wrong; begin from a typical cup, the fit corrects it
    s, c = math.sin(tilt), math.cos(tilt)
    bottom_up = rim_up - height * c
    bottom_depth = rim_depth + height * s
    bottom_r = bottom.a * bottom_depth / cam.f

    return CupGeometry(cam, tilt, axis_x, bottom_up, bottom_depth,
                       height, rim_r, bottom_r, wall, base)
