"""Find the cup, the liquid and the three ellipses (rim, bottom, liquid surface).

Pipeline (classic computer vision, no neural network yet):
  1. Cup mask: GrabCut, started from the region that differs from the border colour.
  2. Rough rim: an ellipse through the top edge of the mask.
  3. Exact fit: adjust camera pose, cup height and bottom size so the true 3D rim and
     bottom circles, projected through a pinhole camera, lie on the mask outline.
  4. Liquid: pixels inside the cup whose colour differs from the empty inside wall.
     The level is the height whose predicted liquid shape best overlaps those pixels.
"""
import cv2
import numpy as np

from .geometry import Ellipse


# ---------- segmentation ----------

def segment_cup(img, bbox=None):
    """Binary mask (uint8 0/1) of the cup."""
    h, w = img.shape[:2]
    if bbox is None:
        border = np.concatenate([img[:8].reshape(-1, 3), img[-8:].reshape(-1, 3),
                                 img[:, :8].reshape(-1, 3), img[:, -8:].reshape(-1, 3)])
        bg = np.median(border, 0)
        diff = np.linalg.norm(img.astype(float) - bg, axis=2) > 30
        diff = _largest_component(cv2.morphologyEx(diff.astype(np.uint8), cv2.MORPH_OPEN,
                                                   np.ones((5, 5), np.uint8)))
        ys, xs = np.nonzero(diff)
        if len(xs) == 0:
            raise ValueError("Could not find a cup in the image.")
        pad = 15
        x0, y0 = max(xs.min() - pad, 1), max(ys.min() - pad, 1)
        x1, y1 = min(xs.max() + pad, w - 2), min(ys.max() + pad, h - 2)
        bbox = (x0, y0, x1 - x0, y1 - y0)
    mask = np.zeros((h, w), np.uint8)
    bgd, fgd = np.zeros((1, 65)), np.zeros((1, 65))
    cv2.grabCut(img, mask, tuple(int(v) for v in bbox), bgd, fgd, 5, cv2.GC_INIT_WITH_RECT)
    fg = ((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)).astype(np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    return _largest_component(fg)


def segment_liquid(img, cup_mask, rim, geometry=None, min_frac=0.01, thresh=28.0):
    """Mask of liquid inside the cup, or None if the cup looks empty.

    Reference 'empty' colour = the inside back wall, i.e. cup pixels between the
    top of the rim and the rim centre (liquid never reaches there unless overfull).
    The rim itself (often a darker line) is cut out so it can't join the liquid.
    """
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(float)
    rows = np.arange(img.shape[0])[:, None]
    band = (cup_mask > 0) & (rows > rim.cy - 0.7 * rim.b) & (rows < rim.cy)
    if band.sum() < 20:
        return None
    ref = np.median(lab[band], 0)
    liquid = ((np.linalg.norm(lab - ref, axis=2) > thresh) & (cup_mask > 0)).astype(np.uint8)
    band = rim_band(geometry, rim, cup_mask.shape) if geometry is not None else None
    if band is not None:
        liquid[band > 0] = 0
    liquid = cv2.morphologyEx(liquid, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    # the front rim line can split the liquid seen through the opening from the liquid
    # seen through the wall, so keep every sizeable piece, not just the largest
    n, labels, stats, _ = cv2.connectedComponentsWithStats(liquid, 8)
    if n > 1:
        areas = stats[1:, cv2.CC_STAT_AREA]
        keep = 1 + np.nonzero(areas >= 0.05 * areas.max())[0]
        liquid = np.isin(labels, keep).astype(np.uint8)
    if liquid.sum() < min_frac * cup_mask.sum():
        return None
    return liquid


def rim_band(g, rim, shape):
    """Pixels on/near the rim lines (outer and inner edge) - excluded from the liquid."""
    band = np.zeros(shape, np.uint8)
    for r in (g.rim_radius, g.rim_radius - g.wall):
        pts = np.round(g.project_circle(g.height, r, 720)).astype(np.int32)
        cv2.polylines(band, [pts], True, 1, max(int(round(0.04 * rim.a)), 3))
    return band


def _largest_component(mask):
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
    if n <= 1:
        return mask.astype(np.uint8)
    best = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
    return (labels == best).astype(np.uint8)


# ---------- edges of a mask ----------

def _column_edges(mask, top=True):
    cols = np.nonzero(mask.any(0))[0]
    if top:
        rows = mask[:, cols].argmax(0)
    else:
        rows = mask.shape[0] - 1 - mask[::-1, cols].argmax(0)
    return cols.astype(float), rows.astype(float)


def symmetry_axis(mask):
    """Cup axis x: median of row midpoints (cups are left-right symmetric)."""
    mids = []
    for r in np.nonzero(mask.any(1))[0]:
        xs = np.nonzero(mask[r])[0]
        mids.append((xs[0] + xs[-1]) / 2)
    return float(np.median(mids))


# ---------- ellipse fits ----------

def fit_rim(mask):
    """Rough rim ellipse: its left/right ends are the widest row of the cup's upper part,
    and its back edge is the top of the mask. (The front of the rim lies inside the
    silhouette, so it can't be read from the outline.)"""
    cx = symmetry_axis(mask)
    rows = np.nonzero(mask.any(1))[0]
    top, bot = rows.min(), rows.max()
    upper = rows[rows < top + 0.6 * (bot - top)]
    widths = np.array([np.ptp(np.nonzero(mask[r])[0]) for r in upper], float)
    widths = np.convolve(widths, np.ones(5) / 5, mode="same")   # smooth out jaggies
    best = widths.max()
    # below the rim's ends the walls keep the width almost the same, so take the highest
    # row that is (nearly) the widest
    cy = float(upper[np.argmax(widths >= best - 0.5)])
    a = best / 2
    b = max(cy - top, 1.0)
    return Ellipse(cx, cy, float(a), float(min(b, a)))


# ---------- exact refinement ----------

def _dist_to_curve(pts, curve):
    """Distance from each point to the nearest point of a densely sampled closed curve."""
    d = np.linalg.norm(pts[:, None, :] - curve[None, :, :], axis=2)
    return d.min(1)


def outline_points(mask):
    """All boundary points of the mask (x, y), including the steep left/right sides."""
    cs, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    c = max(cs, key=len)[:, 0, :].astype(float)
    return c


def refine_geometry(g0, rim_pts, bottom_pts):
    """Adjust pose and shape so the exact projected rim/bottom circles hit the edge points.

    Parameters fitted: tilt, axis_x, bottom_up, bottom_depth, height, bottom_radius.
    The rim radius stays fixed: it is the known real-world scale.
    """
    from dataclasses import replace
    from scipy.optimize import least_squares

    def make(p):
        return replace(g0, tilt=p[0], axis_x=p[1], bottom_up=p[2], bottom_depth=p[3],
                       height=p[4], bottom_radius=p[5])

    def residuals(p):
        g = make(p)
        # top edge = back half of the rim; bottom edge = front half of the base
        r1 = _dist_to_curve(rim_pts, g.project_circle(g.height, g.rim_radius, 720)[:360])
        r2 = _dist_to_curve(bottom_pts, g.project_circle(0.0, g.bottom_radius, 720)[360:])
        return np.concatenate([r1, r2])

    p0 = np.array([g0.tilt, g0.axis_x, g0.bottom_up, g0.bottom_depth, g0.height, g0.bottom_radius])
    res = least_squares(residuals, p0, loss="soft_l1", f_scale=2.0, x_scale="jac")
    return make(res.x)


def liquid_region(g, z, shape):
    """Predicted image region covered by liquid filled to height z (a frustum is convex,
    so its image is the convex hull of its top and bottom circles)."""
    pts = np.concatenate([g.project_circle(g.base, float(g.inner_radius(g.base)), 180),
                          g.project_circle(z, float(g.inner_radius(z)), 180)])
    hull = cv2.convexHull(np.round(pts * 16).astype(np.int32))
    out = np.zeros(shape, np.uint8)
    cv2.fillConvexPoly(out, hull, 1, cv2.LINE_8, shift=4)
    return out


def fit_level(g, liquid_mask, ignore):
    """Liquid height (cm above table) whose predicted region best matches the liquid pixels.

    Scores every candidate level by how many pixels disagree; rim pixels are ignored.
    """
    from scipy.optimize import minimize_scalar
    valid = ignore == 0
    obs = liquid_mask.astype(bool) & valid

    def cost(z):
        pred = liquid_region(g, z, liquid_mask.shape).astype(bool) & valid
        return float(np.count_nonzero(pred ^ obs))

    zs = np.linspace(g.base, g.height, 60)
    z0 = zs[np.argmin([cost(z) for z in zs])]
    step = zs[1] - zs[0]
    res = minimize_scalar(cost, bounds=(max(g.base, z0 - step), min(g.height, z0 + step)),
                          method="bounded", options={"xatol": 1e-3})
    return float(res.x) if res.fun <= cost(z0) else float(z0)
