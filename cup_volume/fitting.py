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

def _surface_and_shadow(img, ref):
    """Pixels that look like the table: its colour, or the same hue but darker (shadow)."""
    f = img.astype(np.float32) + 1.0
    ref = np.asarray(ref, np.float32) + 1.0
    chroma = f / f.sum(2, keepdims=True)
    same_hue = np.linalg.norm(chroma - ref / ref.sum(), axis=2) < 0.025
    ratio = f.sum(2) / ref.sum()
    return same_hue & (ratio > 0.25) & (ratio < 1.1)


def segment_cup(img, bbox=None):
    """Binary mask (uint8 0/1) of the cup.

    On a plain table, pixels with the table's hue (including its darker shadow) are
    marked as probable background first, so a cast shadow isn't taken for the cup.
    """
    h, w = img.shape[:2]
    if bbox is None:
        border = np.concatenate([img[:8].reshape(-1, 3), img[-8:].reshape(-1, 3),
                                 img[:, :8].reshape(-1, 3), img[:, -8:].reshape(-1, 3)])
        bg = np.median(border, 0)
        diff = (np.linalg.norm(img.astype(float) - bg, axis=2) > 30) & ~_surface_and_shadow(img, bg)
        diff = _largest_component(cv2.morphologyEx(diff.astype(np.uint8), cv2.MORPH_OPEN,
                                                   np.ones((5, 5), np.uint8)))
        ys, xs = np.nonzero(diff)
        if len(xs) == 0:
            raise ValueError("Could not find a cup in the image.")
        pad = 15
        x0, y0 = max(xs.min() - pad, 1), max(ys.min() - pad, 1)
        x1, y1 = min(xs.max() + pad, w - 2), min(ys.max() + pad, h - 2)
        bbox = (x0, y0, x1 - x0, y1 - y0)
    x, y, bw, bh = (int(v) for v in bbox)

    # a plain table around the box -> we know its colour, and can spot its shadow
    pad = 12
    ring = np.zeros((h, w), bool)
    ring[max(y - pad, 0):y + bh + pad, max(x - pad, 0):x + bw + pad] = True
    ring[y:y + bh, x:x + bw] = False
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    plain = ring.any() and float(np.median(np.linalg.norm(lab[ring] - np.median(lab[ring], 0), axis=1))) < 6

    mask = np.full((h, w), cv2.GC_BGD, np.uint8)
    mask[y:y + bh, x:x + bw] = cv2.GC_PR_FGD
    if plain:
        table = _surface_and_shadow(img, np.median(img[ring], 0))
        mask[(mask == cv2.GC_PR_FGD) & table] = cv2.GC_PR_BGD
    bgd, fgd = np.zeros((1, 65)), np.zeros((1, 65))
    cv2.setRNGSeed(0)  # GrabCut is randomised; keep results repeatable
    cv2.grabCut(img, mask, None, bgd, fgd, 5, cv2.GC_INIT_WITH_MASK)
    fg = ((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD)).astype(np.uint8)
    fg = cv2.morphologyEx(fg, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    # background blobs touching the cup stick to it as thin bumps; an opening sized to
    # the cup removes them
    k = max(5, int(0.04 * min(bw, bh)) | 1)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))
    return _largest_component(fg)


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
    # width = twice the *smaller* side: a bump stuck on one side doesn't count
    widths = []
    for r in upper:
        xs = np.nonzero(mask[r])[0]
        widths.append(2 * min(cx - xs[0], xs[-1] - cx))
    widths = np.array(widths, float)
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


def _dist_to_polygon(pts, poly):
    """Distance from each point to the boundary of a closed polygon (vectorised)."""
    a = poly
    b = np.roll(poly, -1, axis=0)
    ab = b - a
    t = ((pts[:, None, :] - a[None]) * ab[None]).sum(2) / np.maximum((ab ** 2).sum(1), 1e-9)[None]
    proj = a[None] + np.clip(t, 0, 1)[..., None] * ab[None]
    return np.linalg.norm(pts[:, None, :] - proj, axis=2).min(1)


def silhouette(g, n=180):
    """Predicted outline of the cup: a frustum is convex, so its outline is the convex
    hull of the projected rim and bottom circles."""
    pts = np.concatenate([g.project_circle(g.height, g.rim_radius, n),
                          g.project_circle(0.0, g.bottom_radius, n)])
    # pick hull vertices with OpenCV but keep full precision: the optimiser's tiny
    # finite-difference steps would vanish in float32
    idx = cv2.convexHull(pts.astype(np.float32), returnPoints=False)[:, 0]
    return pts[idx]   # in hull order


def inner_edge_distance(img, cup_mask):
    """Distance (px) from every pixel to the nearest strong edge *inside* the cup,
    e.g. the front of the rim, which is not on the outline."""
    gray = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (5, 5), 0)
    edges = cv2.Canny(gray, 30, 90)
    inside = cv2.erode(cup_mask.astype(np.uint8), np.ones((9, 9), np.uint8))
    edges[inside == 0] = 0
    return cv2.distanceTransform((edges == 0).astype(np.uint8), cv2.DIST_L2, 5)


def fit_quality(g, outline):
    """Share of the cup's outline that the fitted shape matches to within 3 px."""
    pts = outline[:: max(len(outline) // 400, 1)]
    return float(np.mean(_dist_to_polygon(pts, silhouette(g)) < 3.0))


def refine_geometry(g0, outline, edge_dist=None):
    """Adjust pose and shape so the predicted cup outline matches the observed one.

    Parameters fitted: tilt, axis_x, bottom_up, bottom_depth, height, bottom_radius, roll.
    The rim radius stays fixed: it is the known real-world scale. The whole outline is
    used (rim, sides and bottom), which pins the shape down to a single answer.
    """
    from dataclasses import replace
    from scipy.optimize import least_squares

    all_pts = outline[:: max(len(outline) // 400, 1)]   # ~400 points is plenty
    pts = all_pts

    def make(p):
        return replace(g0, tilt=p[0], axis_x=p[1], bottom_up=p[2], bottom_depth=p[3],
                       height=p[4], bottom_radius=p[5], roll=p[6])

    from scipy.ndimage import map_coordinates
    phi = np.linspace(0, 2 * np.pi, 72, endpoint=False)
    front_mid = (np.sin(phi) < 0) & (np.abs(np.cos(phi)) < 0.8)   # front of rim, away from the ends

    def residuals(p):
        g = make(p)
        r = _dist_to_polygon(pts, silhouette(g))
        if edge_dist is None:
            return r
        front = g.project_circle(g.height, g.rim_radius, 72)[front_mid]
        d = map_coordinates(edge_dist, [front[:, 1], front[:, 0]], order=1, mode="nearest")
        return np.concatenate([r, 0.4 * d])

    p0 = np.array([g0.tilt, g0.axis_x, g0.bottom_up, g0.bottom_depth, g0.height,
                   g0.bottom_radius, g0.roll])
    # Fit, then drop outline points far from the fitted shape (background stuck to the
    # cup in the mask) and fit again. Each round starts from the previous answer.
    # physical limits: camera between nearly level and nearly overhead, phone roughly
    # upright, a sensible base and height for the given rim
    R = g0.rim_radius
    lo = [np.radians(5), -np.inf, -np.inf, 1e-3, 0.3 * R, 0.2 * R, np.radians(-20)]
    hi = [np.radians(85), np.inf, np.inf, np.inf, 6.0 * R, 1.5 * R, np.radians(20)]
    p0 = np.clip(p0, np.array(lo) + 1e-6, np.array(hi) - 1e-6)
    for _ in range(3):
        res = least_squares(residuals, p0, loss="soft_l1", f_scale=2.0, x_scale="jac",
                            bounds=(lo, hi))
        p0 = res.x
        d = _dist_to_polygon(all_pts, silhouette(make(p0)))
        keep = d < max(3.0, 3.0 * np.median(d))
        if keep.all() or keep.sum() < 0.5 * len(all_pts):
            break
        pts = all_pts[keep]
    return make(p0)


def liquid_region(g, z, shape):
    """Predicted image region covered by liquid filled to height z (a frustum is convex,
    so its image is the convex hull of its top and bottom circles)."""
    pts = np.concatenate([g.project_circle(g.base, float(g.inner_radius(g.base)), 180),
                          g.project_circle(z, float(g.inner_radius(z)), 180)])
    hull = cv2.convexHull(np.round(pts * 16).astype(np.int32))
    out = np.zeros(shape, np.uint8)
    cv2.fillConvexPoly(out, hull, 1, cv2.LINE_8, shift=4)
    return out


def fit_level(img, g, cup_mask, ignore, min_contrast=20.0):
    """Liquid height (cm above table), or None if the cup looks empty.

    For each candidate level, the cup's pixels are split into three groups: the liquid
    surface (seen from above, often lighter), the liquid body, and the rest of the cup.
    The right level is the one where all groups are most uniform in colour. No reference
    colour is needed, so it works even when the cup is nearly full. If the liquid groups
    don't differ in colour from the rest of the cup (median colours), it is empty.
    """
    from scipy.optimize import minimize_scalar
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(float)
    valid = cv2.erode(cup_mask.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool) & (ignore == 0)
    ys, xs = np.nonzero(valid)
    if len(ys) < 100:
        return None
    col = lab[ys, xs]
    n = len(col)

    def groups(z):
        hull = liquid_region(g, z, cup_mask.shape)[ys, xs].astype(bool)
        surf_img = np.zeros(cup_mask.shape, np.uint8)
        pts = g.project_circle(z, float(g.inner_radius(z)), 180)
        cv2.fillPoly(surf_img, [np.round(pts * 16).astype(np.int32)], 1, cv2.LINE_8, shift=4)
        surf = surf_img[ys, xs].astype(bool) & hull
        return surf, hull & ~surf, ~hull

    def sse(mask):
        k = int(mask.sum())
        if k == 0:
            return 0.0
        c = col[mask]
        return float(((c - c.mean(0)) ** 2).sum())

    def cost(z):
        surf, body, rest = groups(z)
        if (surf | body).sum() < 0.02 * n or rest.sum() < 0.02 * n:
            return float("inf")
        return sse(surf) + sse(body) + sse(rest)

    zs = np.linspace(g.base, g.height, 60)
    costs = [cost(z) for z in zs]
    if not np.isfinite(min(costs)):
        return None
    z0 = zs[int(np.argmin(costs))]
    step = zs[1] - zs[0]
    res = minimize_scalar(cost, bounds=(max(g.base, z0 - step), min(g.height, z0 + step)),
                          method="bounded", options={"xatol": 1e-3})
    z = float(res.x) if res.fun <= cost(z0) else float(z0)

    surf, body, rest = groups(z)
    ref = np.median(col[rest], 0)
    contrast = max(np.linalg.norm(np.median(col[m], 0) - ref) if m.sum() >= 0.01 * n else 0.0
                   for m in (surf, body))
    return z if contrast >= min_contrast else None
