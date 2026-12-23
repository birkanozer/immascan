import cv2
import numpy as np
from pi_bench import PROFILES, quota, thick_defect


def test_quota_keeps_the_kernels_least_quota() -> None:
    assert quota(3.36) == ["--cpu-period=10000", "--cpu-quota=33600"]
    # under 0.1 CPU the period grows: a 1 ms quota at 17.7 ms is 0.0565 CPU, not 0.1
    assert quota(0.0565) == ["--cpu-period=17700", "--cpu-quota=1000"]


def test_profiles_ranges_are_ordered() -> None:
    for p in PROFILES.values():
        assert 0 < p.r[0] < p.r[1] and 0 < p.r_ml[0] < p.r_ml[1]


def test_thick_defect_is_a_png_of_that_size() -> None:
    img = cv2.imdecode(np.frombuffer(thick_defect(120, 90), np.uint8), cv2.IMREAD_UNCHANGED)
    assert img is not None and img.shape == (90, 120)
    assert (img == 255).sum() == 40 * 40 and img[45, 60] == 255
