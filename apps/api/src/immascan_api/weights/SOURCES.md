# Model weights shipped in the image

| File | Source | Licence | sha256 |
|---|---|---|---|
| face_detection_yunet_2026may.onnx | YuNet face detector, [opencv_zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) commit 26cc381e (2026-05-22), dynamic input shape for OpenCV 5 | MIT, © 2020 Shiqi Yu (LICENSE in that folder, kept verbatim here as face_detection_yunet.LICENSE) | ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0 |
| face_recognition_sface_2021dec.onnx (not in the repo) | SFace face embedder (MobileFaceNet, SFace loss), [opencv_zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface) commit 26cc381e, same ref as YuNet; fetched at image build (`docker/Dockerfile`, `weights` stage) and by `scripts/dev_models.sh`; the LFS pointer there carries this oid and size 38696353 | Apache-2.0 (LICENSE in that folder) | 0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79 |
