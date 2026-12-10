"""The models a runner can serve: id -> weights URL, sha256, licence, I/O. Weights are never in
this repo or the image: the runner downloads them into its /models volume, once the operator
has set IMMASCAN_ACCEPT_LICENCE=true, and refuses any file whose sha256 differs."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Entry:
    id: str
    kind: str  # embed (a runner implements only the endpoints of its kind)
    url: str
    sha256: str
    size: int
    licence: str
    licence_url: str
    non_commercial: bool
    size_px: int  # input is a square crop of this size, RGB
    dim: int
    threshold: float  # cosine above which two faces are the same person


REGISTRY: dict[str, Entry] = {
    e.id: e
    for e in [
        Entry(
            id="insightface-buffalo_l",
            kind="embed",
            # buffalo_l's recognition network (ArcFace R50, w600k_r50) as the ONNX export Immich
            # hosts, pinned to one commit of that repository; sha256 and size are from the Hub's
            # LFS metadata for the file at that commit
            url="https://huggingface.co/immich-app/buffalo_l/resolve/d09715916a0778919a770c343533641e250b8699/recognition/model.onnx",
            sha256="4c06341c33c2ca1f86781dab0e829f88ad5b64be9fba56e56bc9ebdefc619e43",
            size=174383860,
            licence="InsightFace: non-commercial research use only",
            licence_url="https://github.com/deepinsight/insightface/tree/master/python-package#license",
            non_commercial=True,
            size_px=112,
            dim=512,
            threshold=0.35,  # shortcut: a common ArcFace cosine cut-off, tune with real photos
        )
    ]
}
