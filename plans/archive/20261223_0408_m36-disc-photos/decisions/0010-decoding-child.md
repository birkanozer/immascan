# 0010 — Files from a disc are decoded first in a child process with hard limits

- Status: accepted (m36, 2026-12-23)
- Context: The photo files of an old disc come from strangers, or are damaged. The size in the header does not say what a decoder will hold: a progressive JPEG is held whole at any scale, a TIFF strip can contain a JPEG many times its own size, a small colour profile can claim a table of hundreds of megabytes. A list of checked TIFF layouts was tried first and got around six times in reviews. Without a limit, one such file ends the worker, or on a small board the whole app.
- Decision:
  - The first decode of every file from a disc happens in a child process (`decode.py`, started by `originals.Decoder`). The kernel limits its memory (`ROOM`, with a smaller value in low-memory mode), its parent the time for one file (`DECODE_SECONDS`). Nothing else may decode such a file before it passed there.
  - The child reads with as many libvips threads as the app, and a TIFF in the way that takes the app the most memory: each thread holds a tile, whose size the file chooses.
  - A file that fails in a child that has done others is tried once more in a new one, so that its neighbours do not decide about it. A child that something outside killed says nothing about the file (`crashed`, tried again by the next import).
  - Cheap checks stay in front: the kind of file by its first bytes, its size in pixels by its header.
  - Some libraries go on silently without the memory they did not get. So the child reports a file as too large when what may have been refused would not have fitted, and forgives a damaged TIFF only for errors on a fixed list.
  - What passed may be decoded anywhere later, by the reasons given per format at the top of `decode.py`. A new format, or a later decode that holds more than the child did, needs its own reason there.
  - A file that ends or outlasts the child is skipped and named on the Disc page; the import goes on in a new child.
- Limits: It bounds memory and time, it is no sandbox. The child runs as the same user, with the same files and network; a decoder bug that runs code is not contained by it. What stands against that is the short list of decoders and the container (no root, no capabilities, read-only).
- Consequences: One more process of about 30 MB during an import. The limits were measured with the libraries in the image and 1 to 32 threads: measure again when libvips, libtiff or OpenCV change (`test_originals.py` holds the hostile files). A few honest files are refused as too large, mostly TIFFs that hold one very large progressive JPEG; they can still be downloaded.
