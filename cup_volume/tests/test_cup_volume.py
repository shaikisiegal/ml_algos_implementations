"""Tests on synthetic photos with a known answer.  Run:  python -m pytest cup_volume"""
import math

import pytest

from cup_volume.geometry import Camera, CupGeometry
from cup_volume.measure import measure
from cup_volume.synth import Scene, render


def _run(sc, target=None):
    img, truth = render(sc)
    m = measure(img, sc.rim_diameter, target, sc.wall, sc.base,
                Camera.for_image(sc.width, sc.height_px, sc.focal_35mm))
    return m, truth


def test_level_for_volume_is_inverse_of_volume():
    g = CupGeometry(Camera(1000, 450, 600), math.radians(45), 0, -3, 30, 10, 4, 3, 0.3, 0.5)
    for ml in (10, 120, 250):
        assert g.volume_to_level(g.level_for_volume(ml)) == pytest.approx(ml, rel=1e-4)
    assert g.level_for_volume(g.capacity + 1) is None


# steep (60 deg) shots read the height less precisely, so they get a looser bound
@pytest.mark.parametrize("tilt,dist,level,tol", [(30, 20, 3, 0.08), (45, 25, 6, 0.08),
                                                 (60, 30, 4, 0.13)])
def test_capacity_and_current_volume(tilt, dist, level, tol):
    m, truth = _run(Scene(tilt_deg=tilt, distance=dist, liquid_level=level))
    assert m.capacity_ml == pytest.approx(truth["capacity_ml"], rel=tol)
    assert m.current_ml == pytest.approx(truth["current_ml"], rel=tol)
    assert m.geometry.height == pytest.approx(truth["height_cm"], rel=0.07)


def test_empty_cup_is_reported_empty():
    m, _ = _run(Scene(tilt_deg=45, distance=22, liquid_level=0))
    assert m.state == "empty"
    assert m.current_ml == 0


def test_nearly_full_cup_is_reported_full():
    m, truth = _run(Scene(tilt_deg=45, distance=22, liquid_level=9.7))
    assert truth["current_ml"] > 0.9 * truth["capacity_ml"]
    assert m.state == "full"
    assert m.current_ml == pytest.approx(m.capacity_ml)


def test_target_line_and_missing_amount():
    m, truth = _run(Scene(tilt_deg=45, distance=22, liquid_level=4), target=240)
    assert m.target_level_cm is not None
    assert m.missing_ml == pytest.approx(240 - truth["current_ml"], abs=15)
    true_g = truth["geometry"]
    assert m.target_level_cm == pytest.approx(true_g.level_for_volume(240), abs=0.3)


def test_target_too_big_is_flagged():
    m, _ = _run(Scene(tilt_deg=45, distance=22, liquid_level=2), target=1000)
    assert m.target_level_cm is None
    assert any("more than the cup holds" in w for w in m.warnings)
