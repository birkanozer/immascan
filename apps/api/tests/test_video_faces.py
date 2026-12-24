from pathlib import Path
from typing import Any

import numpy as np
import pytest
from immascan_api import video_faces
from immascan_api.video_faces import KEEP, MAX_CLUSTERS, Clusters, Found, Vector

BAR = 0.44
RNG = np.random.default_rng(7)
# 128 numbers, as SFace gives: random ones are far from alike
PEOPLE = np.linalg.qr(RNG.normal(size=(128, 128)))[0].astype(np.float32)


@pytest.fixture(autouse=True)
def _same_draws(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever ran before in this process."""
    monkeypatch.setitem(globals(), "RNG", np.random.default_rng(7))


def face(who: Vector, *, x: float = 0.1, size: float = 100.0, detail: int = 40) -> Found:
    """`who` as seen in one frame: the vector shakes, the cosine to `who` stays near 0.87."""
    v = who + RNG.normal(scale=0.05, size=128).astype(np.float32)
    crop = RNG.integers(100, 100 + detail, (112, 112, 3), dtype=np.uint8)
    box = {"x": x, "y": 0.2, "w": 0.1, "h": 0.1}
    return Found(box=box, crop=crop, vector=v / np.linalg.norm(v), size=size)


def nobody(_: Vector) -> str | None:
    return None


def test_two_people_are_two_longest_first() -> None:
    c = Clusters(BAR, "m")
    for t in range(10):
        found = [face(PEOPLE[0])] if t < 4 else []
        c.add(t * 2000, [*found, face(PEOPLE[1], x=0.6)])
    b, a = c.finish(nobody)
    assert (a.at_ms, a.seconds, a.box["x"]) == (0, 8, 0.1)
    assert (b.at_ms, b.seconds, b.box["x"]) == (0, 20, 0.6)
    assert a.vector @ PEOPLE[0] > 0.9 and b.vector @ PEOPLE[1] > 0.9
    assert np.linalg.norm(a.vector) == pytest.approx(1, abs=1e-5) and a.vector.dtype == np.float32


def test_a_person_who_comes_back_is_one() -> None:
    c = Clusters(BAR, "m")
    for t in (3, 4, 900, 901):
        c.add(t * 2000, [face(PEOPLE[0])])
    (only,) = c.finish(nobody)
    assert (only.at_ms, only.seconds) == (6000, 8)


def test_two_faces_of_one_frame_are_never_one() -> None:
    """Not while grouping, and not because both look like the same person."""
    c = Clusters(BAR, "m")
    for t in range(3):
        c.add(t * 2000, [face(PEOPLE[0], x=0.1), face(PEOPLE[0], x=0.6)])
    assert [f.seconds for f in c.finish(nobody)] == [6, 6]
    assert [f.seconds for f in c.finish(lambda _: "p")] == [6, 6]


def test_the_better_match_of_a_frame_gets_the_cluster() -> None:
    c = Clusters(BAR, "m")
    near = 0.6 * PEOPLE[0] + 0.8 * PEOPLE[1]
    c.add(0, [Found({"x": 0.1}, face(PEOPLE[0]).crop, PEOPLE[0], 1)])
    c.add(2000, [Found({"x": 0.5}, face(PEOPLE[0]).crop, near, 1), face(PEOPLE[0], x=0.1)])
    c.add(4000, [face(PEOPLE[0], x=0.1)])
    c.add(6000, [Found({"x": 0.5}, face(PEOPLE[0]).crop, near, 1)])
    assert [(f.box["x"], f.seconds) for f in c.finish(nobody)] == [(0.1, 6), (0.5, 4)]


def test_the_crop_is_the_best_one_and_the_box_the_first_one() -> None:
    c = Clusters(BAR, "m")
    sharp = face(PEOPLE[0], x=0.3, size=400, detail=120)
    c.add(0, [face(PEOPLE[0], x=0.1, size=100, detail=120)])
    c.add(2000, [face(PEOPLE[0], x=0.2, size=500, detail=2)])  # large, but blurred
    c.add(4000, [sharp])
    c.add(6000, [face(PEOPLE[0], x=0.4, size=100, detail=120)])
    (only,) = c.finish(nobody)
    assert np.array_equal(only.crop, sharp.crop)
    assert (only.at_ms, only.box["x"]) == (0, 0.1)


def test_many_faces_seen_once_stay_under_the_cap_and_hide_nobody() -> None:
    c = Clusters(BAR, "m")
    strangers = RNG.normal(size=(500, 128)).astype(np.float32)
    strangers /= np.linalg.norm(strangers, axis=1, keepdims=True)
    for t, v in enumerate(strangers):
        late = [face(PEOPLE[0])] if t >= 490 else []
        c.add(t * 2000, [Found({"x": 0.5}, face(v).crop, v, 1), *late])
        assert len(c.groups) <= MAX_CLUSTERS
    (first, *rest) = c.finish(nobody)
    assert first.vector @ PEOPLE[0] > 0.9 and first.seconds == 20
    assert len(rest) < KEEP


def test_a_full_house_still_takes_someone_new(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(video_faces, "MAX_CLUSTERS", 3)
    c = Clusters(BAR, "m")
    for t in range(2):
        c.add(t * 2000, [face(PEOPLE[i]) for i in range(3)])
    for t in range(2, 7):
        c.add(t * 2000, [face(PEOPLE[5], x=0.7)])
    assert [(f.box["x"], f.seconds) for f in c.finish(nobody)] == [(0.7, 10), (0.1, 4), (0.1, 4)]


def test_clusters_of_one_person_become_one() -> None:
    """Seen young and old, or from two sides; also when each was seen in one frame only."""
    c = Clusters(BAR, "m")
    c.add(0, [face(PEOPLE[3])])
    c.add(2000, [face(PEOPLE[0], x=0.4, size=1)])
    best = face(PEOPLE[1], size=900)
    c.add(4000, [best])
    c.add(6000, [face(PEOPLE[2])])
    c.add(8000, [face(PEOPLE[2])])

    def person_of(v: Vector) -> str | None:
        return "p" if max(v @ PEOPLE[0], v @ PEOPLE[1]) > 0.8 else None

    p, other = c.finish(person_of)
    assert (p.at_ms, p.seconds, p.box["x"]) == (2000, 4, 0.4)
    assert np.array_equal(p.crop, best.crop)
    assert (other.at_ms, other.seconds) == (6000, 4)  # and the one-frame stranger is gone


def test_faces_seen_once_stay_when_there_is_nothing_else() -> None:
    c = Clusters(BAR, "m")
    assert c.finish(nobody) == []
    c.add(0, [])
    for i in range(KEEP + 5):
        c.add(2000 + i * 2000, [face(PEOPLE[i])])
    kept = c.finish(nobody)
    assert [f.at_ms for f in kept] == [2000 + i * 2000 for i in range(KEEP)]
    assert {f.seconds for f in kept} == {2}


def same(a: list[Any], b: list[Any]) -> bool:
    return len(a) == len(b) and all(
        (x.at_ms, x.seconds, x.box) == (y.at_ms, y.seconds, y.box)
        and np.array_equal(x.crop, y.crop)
        and np.array_equal(x.vector, y.vector)
        for x, y in zip(a, b, strict=True)
    )


def test_saved_and_loaded_between_any_two_frames_is_the_same(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_faces, "MAX_CLUSTERS", 6)
    frames = []
    for t in range(40):
        who = RNG.choice(9, size=RNG.integers(0, 4), replace=False)
        frames.append((t * 2000, [face(PEOPLE[i], x=0.05 * int(i)) for i in who]))
    whole = Clusters(BAR, "m")
    for at_ms, found in frames:
        whole.add(at_ms, found)
    file = tmp_path / "faces.npz"
    sliced = Clusters(BAR, "m")
    for at_ms, found in frames:
        sliced.save(file)
        sliced = Clusters.load(file)
        sliced.add(at_ms, found)
    assert len(whole.finish(nobody)) > 3
    assert (sliced.bar, sliced.model_id) == (BAR, "m")
    assert same(whole.finish(nobody), sliced.finish(nobody))
    assert [p.name for p in tmp_path.iterdir()] == ["faces.npz"]


def test_a_slice_done_again_after_a_crash_counts_once(tmp_path: Path) -> None:
    """The file was written, but the process died before the position was."""
    c = Clusters(BAR, "m")
    slice_ = [(t * 2000, [face(PEOPLE[0])]) for t in range(5)]
    for at_ms, found in slice_:
        c.add(at_ms, found)
    c.save(tmp_path / "faces.npz")
    c = Clusters.load(tmp_path / "faces.npz")
    for at_ms, found in [*slice_, (10_000, [face(PEOPLE[0])])]:
        c.add(at_ms, found)
    assert [f.seconds for f in c.finish(nobody)] == [12]


def test_a_save_that_fails_leaves_the_last_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = Clusters(BAR, "m")
    c.add(0, [face(PEOPLE[0])])
    c.save(tmp_path / "faces.npz")

    def full(*_: Any, **__: Any) -> None:
        raise OSError("disk full")

    c.add(2000, [face(PEOPLE[0])])
    with monkeypatch.context() as m:
        m.setattr(np, "savez", full)
        with pytest.raises(OSError, match="disk full"):
            c.save(tmp_path / "faces.npz")
    assert [f.seconds for f in Clusters.load(tmp_path / "faces.npz").finish(nobody)] == [2]
