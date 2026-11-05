"""Command line.

  python -m cup_volume photo.jpg --rim 8.5 --target 240 --out marked.jpg
  python -m cup_volume photo.jpg --capacity 120 --target 50   # known full volume instead of a ruler
  python -m cup_volume demo --out demo.png
"""
import argparse
import json
import sys

import cv2

from .geometry import Camera
from .measure import annotate, measure
from .synth import Scene, render


def exif_focal_35mm(path):
    """35mm-equivalent focal length from the photo's EXIF, if the phone wrote it."""
    try:
        from PIL import Image
        exif = Image.open(path).getexif().get_ifd(0x8769)  # Exif sub-IFD
        v = exif.get(0xA405)  # FocalLengthIn35mmFilm
        return float(v) if v else None
    except Exception:
        return None


def main(argv=None):
    p = argparse.ArgumentParser(prog="cup_volume", description="Cup volume from one angled photo.")
    p.add_argument("image", help="photo path, or 'demo' for a synthetic cup")
    p.add_argument("--rim", type=float, help="outer rim diameter in cm (measure once with a ruler)")
    p.add_argument("--capacity", type=float, help="known volume of the cup filled to the brim, ml (instead of --rim)")
    p.add_argument("--target", type=float, help="amount you want in the cup, ml (e.g. 240 = 1 cup)")
    p.add_argument("--wall", type=float, default=0.3, help="wall thickness cm (default 0.3)")
    p.add_argument("--base", type=float, default=0.5, help="bottom thickness cm (default 0.5)")
    p.add_argument("--focal35", type=float,
                   help="35mm-equivalent focal length; read from EXIF if omitted, else 26 (phone main camera)")
    p.add_argument("--bbox", type=str, help="x,y,w,h box around the cup if auto-detection fails")
    p.add_argument("--out", default="cup_marked.png", help="annotated output image")
    a = p.parse_args(argv)

    truth = None
    if a.image == "demo":
        sc = Scene(tilt_deg=45, distance=22, liquid_level=4.5)
        img, truth = render(sc)
        rim, wall, base = sc.rim_diameter, sc.wall, sc.base
        target = a.target if a.target is not None else 240
    else:
        img = cv2.imread(a.image)
        if img is None:
            sys.exit(f"Cannot read {a.image}")
        if a.rim is None and a.capacity is None:
            sys.exit("Give --rim (rim diameter, cm) or --capacity (full volume, ml) for a real photo")
        rim, wall, base, target = a.rim, a.wall, a.base, a.target
        if a.focal35 is None:
            a.focal35 = exif_focal_35mm(a.image)
            print(f"Lens from EXIF: {a.focal35} mm" if a.focal35 else
                  "No lens info in EXIF - assuming 26 mm (phone main camera). Pass --focal35 if different.",
                  file=sys.stderr)
    focal35 = a.focal35 or 26.0

    bbox = tuple(int(v) for v in a.bbox.split(",")) if a.bbox else None
    # phone photos are large; ~1200 px is plenty and keeps it fast
    k = 1200 / max(img.shape[:2])
    if k < 1:
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        bbox = tuple(int(v * k) for v in bbox) if bbox else None
    h, w = img.shape[:2]
    m = measure(img, rim, target, wall, base, Camera.for_image(w, h, focal35), bbox,
                known_capacity_ml=None if truth else a.capacity)
    result = m.summary()
    if truth:
        result["truth"] = {k: round(v, 1) for k, v in truth.items() if k != "geometry"}
    print(json.dumps(result, indent=2, ensure_ascii=False))
    cv2.imwrite(a.out, annotate(img, m))
    print(f"Saved {a.out}")


if __name__ == "__main__":
    main()
