import pytest

from hilstation.station import REPO_ROOT
from hilstation.variation import draw_units, load_variation, truncated_normal

CFG = REPO_ROOT / "config" / "variation.yaml"


def test_draws_are_reproducible_and_within_3_sigma():
    cfg = load_variation(CFG)
    a = draw_units(cfg, n=300, seed=5)
    b = draw_units(cfg, n=300, seed=5)
    assert [u.plant for u in a] == [u.plant for u in b]
    assert len({u.serial for u in a}) == 300
    for name, spec in cfg["parameters"].items():
        nom = spec["nominal"]
        sig = spec.get("abs_sigma", 0) + spec.get("rel_sigma", 0) * abs(nom)
        clean = [u.plant[name] for u in a if not u.defects]
        assert all(abs(v - nom) <= 3 * sig + 1e-12 for v in clean), name


def test_defects_applied():
    cfg = load_variation(CFG)
    cfg["defects"] = [{"name": "always", "probability": 1.0, "set": {"enc_cpr": 64},
                       "scale": {"tc": 3.0}}]
    cfg["parameters"]["tc"] = {"nominal": 1e-3, "rel_sigma": 0.0}
    u = draw_units(cfg, n=3, seed=1)
    assert all(x.defects == ["always"] and x.plant["enc_cpr"] == 64 for x in u)
    assert all(x.plant["tc"] == pytest.approx(3e-3) for x in u)


def test_unknown_parameter_rejected(tmp_path):
    p = tmp_path / "v.yaml"
    p.write_text("parameters:\n  nonsense: {nominal: 1, rel_sigma: 0.1}\n")
    with pytest.raises(ValueError):
        load_variation(p)


def test_truncated_normal_bounds():
    import numpy as np

    rng = np.random.default_rng(0)
    x = [truncated_normal(rng, 10.0, 1.0, k=2.0) for _ in range(5000)]
    assert min(x) >= 8.0 and max(x) <= 12.0
    assert truncated_normal(rng, 3.0, 0.0) == 3.0
