"""Who is in a video (m37): the faces of its sampled frames, grouped into one per person. Pure
functions on what `faces.detect` and the embedder give; no database."""

import os
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any, NamedTuple

import cv2
import numpy as np

Vector = np.ndarray[Any, Any]

FRAME_SECONDS = 2  # one frame is looked at for about this much video
MAX_CLUSTERS = 200  # held while a video is looked through
KEEP = 30  # people of one video, longest on screen first


class Found(NamedTuple):
    """One face in one frame."""

    box: dict[str, float]  # normalised x, y, w, h
    crop: np.ndarray[Any, Any]  # 112 px, BGR
    vector: Vector  # unit length
    size: float  # area of the box, in one unit for the whole video


class Cluster(NamedTuple):
    """One person of the video. `box` is the face in the frame at `at_ms`, the first it was seen
    in; `crop` is the best one of all frames."""

    at_ms: int
    seconds: int
    box: dict[str, float]
    crop: np.ndarray[Any, Any]
    vector: Vector


@dataclass(eq=False)
class Group:
    seen: list[int]  # the frames, by their time in ms
    box: dict[str, float]  # in the first of them
    total: Vector  # sum of the vectors
    score: float  # of the crop
    crop: np.ndarray[Any, Any]

    def mean(self) -> Vector:
        return self.total / np.linalg.norm(self.total)

    def join(self, other: Group) -> None:
        if other.seen[0] < self.seen[0]:
            self.box = other.box
        self.seen = sorted([*self.seen, *other.seen])
        self.total = self.total + other.total
        if other.score > self.score:
            self.score, self.crop = other.score, other.crop


def _group(at_ms: int, face: Found) -> Group:
    sharpness = cv2.Laplacian(cv2.cvtColor(face.crop, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()
    score = float(face.size * sharpness)
    return Group([at_ms], face.box, np.asarray(face.vector, np.float32), score, face.crop)


class Clusters:
    """`bar`: the cosine to a group's mean from which a face belongs to it. All vectors must come
    from `model_id`: compare it after `load`, the active model may have changed."""

    def __init__(self, bar: float, model_id: str) -> None:
        self.bar = bar
        self.model_id = model_id
        self.last = -1  # time of the last frame added
        self.groups: list[Group] = []

    def add(self, at_ms: int, found: list[Found]) -> None:
        """All faces of one frame. Frames come in order; one that was added before is skipped, so
        a slice that is done again after a crash does not count twice."""
        if at_ms <= self.last:
            return
        self.last = at_ms
        home: dict[int, int] = {}  # face -> group
        if found and self.groups:
            scores = (
                np.stack([f.vector for f in found]) @ np.stack([g.mean() for g in self.groups]).T
            )
            pairs = [(s, i, j) for (i, j), s in np.ndenumerate(scores) if s >= self.bar]
            for _, i, j in sorted(pairs, key=lambda p: -p[0]):  # the best match chooses first
                if i not in home and j not in home.values():
                    home[i] = j
        for i, face in enumerate(found):
            new = _group(at_ms, face)
            if i in home:
                self.groups[home[i]].join(new)
            else:
                self.groups.append(new)
        while len(self.groups) > MAX_CLUSTERS:
            # the least seen goes, but one of this frame last: else nobody new gets into a full list
            self.groups.remove(
                min(self.groups, key=lambda g: (g.seen[-1] == at_ms, len(g.seen), g.seen[-1]))
            )

    def finish(self, person_of: Callable[[Vector], str | None]) -> list[Cluster]:
        """The people of the video, longest on screen first. Groups that `person_of` gives the same
        person are one, unless both are in one frame. The state stays as it is."""
        merged: list[tuple[str | None, Group]] = []
        for g in sorted(self.groups, key=lambda g: -len(g.seen)):
            person = person_of(g.mean())
            for other, into in merged:
                if person is not None and other == person and not {*into.seen} & {*g.seen}:
                    into.join(g)
                    break
            else:
                merged.append((person, Group(g.seen, g.box, g.total, g.score, g.crop)))
        groups = sorted((g for _, g in merged), key=lambda g: (-len(g.seen), g.seen[0]))
        # a face in a single frame is often no face; without any other it is all we have
        groups = [g for g in groups if len(g.seen) > 1] or groups
        return [
            Cluster(g.seen[0], FRAME_SECONDS * len(g.seen), g.box, g.crop, g.mean())
            for g in groups[:KEEP]
        ]

    def save(self, path: Path) -> None:
        """Whole or not at all: a kill in the middle leaves the file of the slice before."""
        part = path.with_suffix(".part")
        with part.open("wb") as f:
            np.savez(
                f,
                bar=self.bar,
                model_id=self.model_id,
                last=self.last,
                ends=np.cumsum([0, *(len(g.seen) for g in self.groups)]),
                seen=np.array([t for g in self.groups for t in g.seen], np.int64),
                box=np.array([[g.box[k] for k in "xywh"] for g in self.groups], np.float64),
                total=np.array([g.total for g in self.groups], np.float32),
                score=np.array([g.score for g in self.groups], np.float64),
                crop=np.array([g.crop for g in self.groups], np.uint8),
            )
            f.flush()
            os.fsync(f.fileno())
        part.replace(path)

    @classmethod
    def load(cls, path: Path) -> Clusters:
        with np.load(path) as z:
            state = {k: z[k] for k in z.files}
        c = cls(float(state["bar"]), str(state["model_id"]))
        c.last = int(state["last"])
        seen = [state["seen"][a:b].tolist() for a, b in pairwise(state["ends"].tolist())]
        boxes = [dict(zip("xywh", b, strict=True)) for b in state["box"].tolist()]
        rest = (state["total"], state["score"].tolist(), state["crop"])
        c.groups = [Group(*g) for g in zip(seen, boxes, *rest, strict=True)]
        return c
