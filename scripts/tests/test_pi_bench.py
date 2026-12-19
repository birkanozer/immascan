from pi_bench import PROFILES, quota


def test_quota_keeps_the_kernels_least_quota() -> None:
    assert quota(3.36) == ["--cpu-period=10000", "--cpu-quota=33600"]
    # under 0.1 CPU the period grows: a 1 ms quota at 17.7 ms is 0.0565 CPU, not 0.1
    assert quota(0.0565) == ["--cpu-period=17700", "--cpu-quota=1000"]


def test_profiles_ranges_are_ordered() -> None:
    for p in PROFILES.values():
        assert 0 < p.r[0] < p.r[1] and 0 < p.r_ml[0] < p.r_ml[1]
