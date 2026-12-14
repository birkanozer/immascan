"""The models a runner can serve: id -> weights URL, sha256, licence, I/O. Weights are never in
this repo or the image: the runner downloads them into its /models volume once the licence is
accepted (Settings > Models or IMMASCAN_ACCEPT_LICENCE=true), and refuses any file whose sha256
differs."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Entry:
    id: str
    kind: str  # embed (a runner implements only the endpoints of its kind)
    url: str
    sha256: str
    size: int
    licence: str  # short name for lists
    licence_url: str  # a permalink to where `licence_text` comes from
    non_commercial: bool
    size_px: int  # input is a square crop of this size, RGB
    dim: int
    threshold: float  # cosine above which two faces are the same person
    licence_text: str  # the upstream words the user accepts, shown before any download


# The "License" section of InsightFace's README at the pinned commit, word for word; only the
# Markdown link and code marks are dropped so it reads as plain text.
INSIGHTFACE_LICENCE = """\
The code of InsightFace is released under the MIT License. There is no limitation for both \
academic and commercial usage.

The training data containing the annotation (and the models trained with these data) are \
available for non-commercial research purposes only.

Both manual-downloading models from our github repo and auto-downloading models with our \
python-library follow the above license policy(which is for non-commercial research purposes \
only).

2025-11-24 Update:

1. For inswapper series face swap models (e.g., inswapper_128.onnx/inswapper-512-live), please \
contact contact@insightface.ai for licensing and additional support.
2. For open-sourced face recognition models (e.g., buffalo_l package), please contact \
recognition-oss-pack@insightface.ai for licensing.
3. For advanced face recognition SDK and models (e.g., InspireFace SDK), please contact \
contact@insightface.ai for licensing and additional support."""
INSIGHTFACE_LICENCE_URL = (
    "https://github.com/deepinsight/insightface/blob/7aaa8e52fa787eb27b87d654a268483a53505c59"
    "/README.md#license"
)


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
            licence_url=INSIGHTFACE_LICENCE_URL,
            non_commercial=True,
            size_px=112,
            dim=512,
            threshold=0.35,  # shortcut: a common ArcFace cosine cut-off, tune with real photos
            licence_text=INSIGHTFACE_LICENCE,
        ),
        Entry(
            id="insightface-buffalo_s",
            kind="embed",
            # buffalo_s's recognition network (MobileFaceNet, w600k_mbf, 13.6 MB) for the Pi, from
            # the same Immich repository family, pinned to one commit; sha256 and size from the
            # Hub's LFS metadata for the file at that commit
            url="https://huggingface.co/immich-app/buffalo_s/resolve/0ff1751885575e62e084dff70549ce24a11fa5dc/recognition/model.onnx",
            sha256="9cc6e4a75f0e2bf0b1aed94578f144d15175f357bdc05e815e5c4a02b319eb4f",
            size=13616099,
            licence="InsightFace: non-commercial research use only",
            licence_url=INSIGHTFACE_LICENCE_URL,
            non_commercial=True,
            size_px=112,
            dim=512,
            threshold=0.35,  # shortcut: buffalo_l's cut-off, tune with real photos
            licence_text=INSIGHTFACE_LICENCE,
        ),
    ]
}


def default_model(machine: str) -> str:
    """The pack a runner serves when neither Settings nor IMMASCAN_MODEL chose one: the small
    one on ARM (Raspberry Pi), the accurate one elsewhere."""
    arm = machine.lower() in ("aarch64", "arm64")
    return "insightface-buffalo_s" if arm else "insightface-buffalo_l"
