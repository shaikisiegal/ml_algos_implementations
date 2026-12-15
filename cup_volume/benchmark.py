"""Benchmark on random synthetic 3D cups with a known answer.

  python -m cup_volume.benchmark --n 100 --out bench_out

Each cup gets a random size and shape, camera angle, distance, phone roll, position in
the frame, liquid colour and level, and a plain or speckled-stone background. The rim
diameter is given as known (as if measured with a ruler). On stone backgrounds a box
around the cup is passed, as a user would tap/drag on the phone.
"""
import argparse
import csv
import math
import os
import time
from multiprocessing import Pool

import cv2
import numpy as np

from .geometry import Camera
from .measure import annotate, fill_state, measure
from .synth import Scene, render, _truth_geometry

LIQUIDS = {            # BGR
    "coffee": (30, 60, 110),
    "orange juice": (20, 140, 240),
    "red juice": (40, 30, 170),
    "cola": (20, 30, 50),
    "green tea": (60, 150, 120),
}


def random_scene(i, seed=12345, real=True):
    r = np.random.default_rng(seed + i)
    rim = r.uniform(5.5, 10.0)
    height = r.uniform(5.0, 14.0)
    base = r.uniform(0.3, 0.8)
    empty = r.random() < 0.15      # some empty, and the random level also gives some full
    liquid_name = list(LIQUIDS)[r.integers(len(LIQUIDS))]
    return Scene(
        rim_diameter=rim,
        bottom_diameter=rim * r.uniform(0.55, 0.95),
        height=height,
        wall=r.uniform(0.15, 0.4),
        base=base,
        liquid_level=0.0 if empty else r.uniform(base + 0.5, 0.95 * height),
        tilt_deg=r.uniform(25, 65),
        distance=r.uniform(1.8, 3.5) * max(height, rim),
        x_offset=r.uniform(-2, 2),
        y_shift=r.uniform(-2, 2),
        roll_deg=r.uniform(-6, 6),
        background=tuple(int(v) for v in r.integers(60, 230, 3)),
        textured=bool(r.random() < 0.5),
        liquid=LIQUIDS[liquid_name],
        seed=int(seed + i),
        **(realistic(r) if real else {}),
    ), ("empty" if empty else liquid_name)



def realistic(r):
    """See-through glass, reflections and a cast shadow, each at a random strength."""
    return dict(
        transparency=r.uniform(0.0, 0.85),
        liquid_opacity=r.uniform(0.7, 1.0),
        reflections=r.uniform(0.3, 1.0),
        shadow=r.uniform(0.2, 0.6),
        light_azimuth_deg=r.uniform(0, 360),
        light_elevation_deg=r.uniform(30, 70),
        bright_rim=bool(r.random() < 0.5),
    )


def true_bbox(sc, rng):
    """Box around the cup with a random margin, like a user's tap/drag."""
    g = _truth_geometry(sc)
    pts = np.concatenate([g.project_circle(sc.height, g.rim_radius),
                          g.project_circle(0, g.bottom_radius)])
    x0, y0 = pts.min(0) - rng.uniform(8, 30, 2)
    x1, y1 = pts.max(0) + rng.uniform(8, 30, 2)
    x0, y0 = max(x0, 1), max(y0, 1)
    x1, y1 = min(x1, sc.width - 2), min(y1, sc.height_px - 2)
    return int(x0), int(y0), int(x1 - x0), int(y1 - y0)


def run_one(args):
    i, out_dir, real = args
    sc, liquid_name = random_scene(i, real=real)
    img, truth = render(sc)
    bbox = true_bbox(sc, np.random.default_rng(i)) if sc.textured else None
    row = {"id": i, "liquid": liquid_name, "background": "stone" if sc.textured else "plain",
           "tilt_deg": sc.tilt_deg, "roll_deg": sc.roll_deg, "distance_cm": sc.distance,
           "true_height": sc.height, "true_capacity": truth["capacity_ml"],
           "true_level": sc.liquid_level, "true_current": truth["current_ml"]}
    t0 = time.time()
    try:
        m = measure(img, sc.rim_diameter, None, sc.wall, sc.base,
                    Camera.for_image(sc.width, sc.height_px, sc.focal_35mm), bbox)
        row.update(ok=True, est_height=m.geometry.height, est_capacity=m.capacity_ml,
                   est_level=m.liquid_level_cm or 0.0, est_current=m.current_ml,
                   est_tilt=math.degrees(m.geometry.tilt), est_roll=math.degrees(m.geometry.roll),
                   est_state=m.state, true_state=fill_state(truth["current_ml"], truth["capacity_ml"]),
                   flagged=any(w.startswith("Unreliable") for w in m.warnings), quality=m.fit_quality)
        if out_dir:
            vis = annotate(img, m)
            cv2.putText(vis, f"#{i} true: h {sc.height:.1f}cm  now {truth['current_ml']:.0f}ml",
                        (14, vis.shape[0] - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 0), 4, cv2.LINE_AA)
            cv2.putText(vis, f"#{i} true: h {sc.height:.1f}cm  now {truth['current_ml']:.0f}ml",
                        (14, vis.shape[0] - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2, cv2.LINE_AA)
            cv2.imwrite(os.path.join(out_dir, f"cup_{i:03d}.jpg"), vis, [cv2.IMWRITE_JPEG_QUALITY, 85])
    except Exception as e:  # a failure is a result too
        row.update(ok=False, error=repr(e))
    row["seconds"] = time.time() - t0
    return row


def summarize(rows):
    measured = [r for r in rows if r["ok"]]
    flagged = [r for r in measured if r["flagged"]]
    ok = [r for r in measured if not r["flagged"]]   # what a user would accept
    h_err = np.array([r["est_height"] - r["true_height"] for r in ok])
    h_pct = np.array([100 * (r["est_height"] / r["true_height"] - 1) for r in ok])
    cap_pct = np.array([100 * (r["est_capacity"] / r["true_capacity"] - 1) for r in ok])
    # amounts are compared only where both truth and estimate say "partly filled"
    filled = [r for r in ok if r["true_state"] == "partial" and r["est_state"] == "partial"]
    lvl_err = np.array([r["est_level"] - r["true_level"] for r in filled])
    cur_err = np.array([r["est_current"] - r["true_current"] for r in filled])
    states = ("empty", "partial", "full")
    confusion = {(t, e): sum(1 for r in ok if r["true_state"] == t and r["est_state"] == e)
                 for t in states for e in states}
    right = sum(confusion[(t, t)] for t in states)
    wrong = [f"#{r['id']} true {r['true_state']} ({100 * r['true_current'] / r['true_capacity']:.0f}%) "
             f"-> {r['est_state']}" for r in ok if r["true_state"] != r["est_state"]]

    def stats(name, a, unit):
        a = np.abs(a)
        return (f"{name}: median {np.median(a):.2f}{unit}, 90% of cups within {np.percentile(a, 90):.2f}{unit}, "
                f"worst {a.max():.2f}{unit}")

    fl = ", ".join(f"#{r['id']} (height off {100 * (r['est_height'] / r['true_height'] - 1):+.0f}%)"
                   for r in flagged) or "none"
    lines = [f"cups: {len(rows)}, crashed: {len(rows) - len(measured)}, "
             f"flagged 'unreliable, retake': {len(flagged)} -> {fl}",
             f"stats below are for the {len(ok)} cups that were not flagged:",
             stats("height error", h_err, " cm"),
             stats("height error", h_pct, "%"),
             f"height within 5%: {np.mean(np.abs(h_pct) <= 5) * 100:.0f}% of cups, "
             f"within 10%: {np.mean(np.abs(h_pct) <= 10) * 100:.0f}%",
             stats("capacity error", cap_pct, "%"),
             f"empty / partly filled / full: {right} of {len(ok)} right "
             f"(truth counts: " + ", ".join(f"{t} {sum(confusion[(t, e)] for e in states)}" for t in states) + ")",
             "  misread: " + ("; ".join(wrong) or "none"),
             f"partly filled cups ({len(filled)}):",
             stats("  liquid level error", lvl_err, " cm"),
             stats("  liquid amount error", cur_err, " ml")]
    for bg in ("plain", "stone"):
        sub = [r for r in ok if r["background"] == bg]
        if sub:
            e = np.abs([100 * (r["est_height"] / r["true_height"] - 1) for r in sub])
            lines.append(f"  {bg} background: height median {np.median(e):.1f}%, worst {e.max():.1f}% (n={len(sub)})")
    return "\n".join(lines)


def contact_sheet(out_dir, ids, path, cols=3, w=300):
    tiles = []
    for i in ids:
        im = cv2.imread(os.path.join(out_dir, f"cup_{i:03d}.jpg"))
        if im is not None:
            tiles.append(cv2.resize(im, (w, int(w * im.shape[0] / im.shape[1]))))
    if not tiles:
        return
    h = max(t.shape[0] for t in tiles)
    tiles += [np.zeros_like(tiles[0])] * (-len(tiles) % cols)
    rows = [np.concatenate([cv2.copyMakeBorder(t, 0, h - t.shape[0], 0, 0, cv2.BORDER_CONSTANT)
                            for t in tiles[k:k + cols]], 1) for k in range(0, len(tiles), cols)]
    cv2.imwrite(path, np.concatenate(rows, 0), [cv2.IMWRITE_JPEG_QUALITY, 85])


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=100)
    p.add_argument("--out", default="bench_out")
    p.add_argument("--workers", type=int, default=os.cpu_count())
    p.add_argument("--simple", action="store_true",
                   help="old look: opaque cup, no reflections or shadow")
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    with Pool(a.workers) as pool:
        rows = pool.map(run_one, [(i, a.out, not a.simple) for i in range(a.n)])
    keys = sorted({k for r in rows for k in r})
    with open(os.path.join(a.out, "results.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, keys)
        w.writeheader()
        w.writerows(rows)
    text = summarize(rows)
    with open(os.path.join(a.out, "summary.txt"), "w") as f:
        f.write(text + "\n")
    print(text)
    ok = [r for r in rows if r["ok"] and not r["flagged"]]
    worst = sorted(ok, key=lambda r: -abs(r["est_height"] / r["true_height"] - 1))[:6]
    contact_sheet(a.out, [r["id"] for r in ok[:9]], os.path.join(a.out, "sheet_first9.jpg"))
    contact_sheet(a.out, [r["id"] for r in worst], os.path.join(a.out, "sheet_worst6.jpg"))


if __name__ == "__main__":
    main()
