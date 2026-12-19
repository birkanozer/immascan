# Simulated Raspberry Pi runs (2026-12-19)

The user asked for realistic simulations of different Pi models, with the CPU speed simulated. The speed
figures below are **calibrated estimates**, not emulation: qemu (arm64) was used only to prove the arm64
images work, because its translation overhead says nothing about Pi speed.

## Method

1. **arm64 correctness (qemu, binfmt registered on the host):** the arm64 core image passed
   `scripts/smoke.py` (setup, split of 2 prints, export); the arm64 model runner answered `/health`, was
   ready with buffalo_l, and an onnxruntime 1.32 aarch64 session ran.
2. **Calibration:** p7zip 16.02 (the version sbc-bench uses) on this host (i5-9300H, CPUs 0-3 = 4 physical
   cores): 3921 MIPS single-thread, 12364 MIPS 4-thread (median of 3). Integer ratio r per Pi core from
   Geekbench 6 single (low end) and sbc-bench 7-Zip single (high end). ML ratio r_ml from peak FP32 width
   and published cross-Pi MobileNet ratios (ncnn, TFLite); this host's orientation v1 time (1.8 ms per
   224 px image) against published MobileNetV3 Pi times falls inside every range. On A53/A72 boards ML runs
   2-8x slower than 7-Zip implies (NEON vs AVX2).
3. **Simulation:** `scripts/pi_bench.py --sim` runs the core image per profile: RAM cap with swap off, then
   CPU quotas (all cores at 4*r, one core at r, ONNX steps at 2*r_ml, short CFS period, lengthened when the
   quota would fall under the kernel's 1 ms minimum). The table gives the **scaled estimate** (x86 time / r,
   r_ml for ONNX steps); the throttled runs bound it. A shared quota does not slow a single thread when
   cores*r >= 1, and ONNX threads spin against a tiny quota, so throttled numbers are bounds, not estimates.
4. **First start:** the real image with an empty data dir under each profile's limits.

| r (integer) | r_ml (ONNX) |
|---|---|
| Zero 2 W 0.11-0.23 | 0.014-0.057 |
| Pi 3B+ 0.12-0.27 | 0.026-0.075 |
| Pi 4B 0.22-0.48 | 0.048-0.123 |
| Pi 5 0.50-0.84 | 0.30-0.75 |

## Results (scaled estimate; split per page of 2 prints, the rest per photo)

| profile | split | render | orient v1 | orient v2 | OCR | first-start pick | memory |
|---|---|---|---|---|---|---|---|
| Pi 5 4 GB | 1.2-2.0 s | 0.4-0.7 s | 81-203 ms | 0.54-1.35 s | 0.4-1.1 s | v1 or v2 (v2 crosses 1 s at r_ml 0.343, inside the range) | ~390 MB, no OOM |
| Pi 4B 2 GB | 2.0-4.4 s | 0.8-1.7 s | 0.5-1.3 s | 3.3-8.4 s | 2.6-6.6 s | v1; the benchmark holds the worker 45-116 s | ~390 MB, no OOM |
| Pi 3B+ 1 GB | 3.6-8.1 s | 1.4-3.0 s | 0.8-2.3 s | 5.4-15.6 s | 4.2-12.2 s | v1; 74-215 s | 391 of 640 MB, no OOM |
| Zero 2 W | 4.2-8.9 s | 1.6-3.3 s | 1.1-4.4 s | 7-29 s | 5.5-22.6 s | benchmark OOM-killed, falls back to v1 | OOM at 320 MB (split, first start) |

`/api/health` never failed. Docker's healthcheck read "unhealthy" only under 0.1 CPU (its probe starts a
Python process in the starved container); at 4*r every profile was healthy within 3-21 s.

## Reading

- **Pi 5:** comfortable; whether v2 is picked depends on where the real board falls in the range.
- **Pi 4 / 3B+:** usable with v1. The first-start benchmark runs v2 on all 10 photos and blocks the only
  worker for 1-4 minutes before it falls back to v1: worth an early stop (BACKLOG Fixes).
- **Zero 2 W:** not supported: the split runs out of memory (320 MB usable assumed: 427 MB minus OS and
  Docker, swap off).
- Not checked: real Pi hardware; swap on the Zero 2 W.

## Sources

- sbc-bench results: https://github.com/ThomasKaiser/sbc-bench/blob/master/Results.md
- Raspberry Pi 5 benchmarks: https://www.raspberrypi.com/news/benchmarking-raspberry-pi-5/
- Host Geekbench 6 (search snippets): https://browser.geekbench.com/processors/intel-core-i5-9300h ,
  https://www.cpu-monkey.com/en/cpu-intel_core_i5_9300h
- ML on the edge (MobileNet on Pi): https://github.com/aallan/benchmarking-ml-on-the-edge ,
  https://www.hackster.io/news/benchmarking-tensorflow-and-tensorflow-lite-on-raspberry-pi-5-b9156d58a6a2
- ncnn benchmarks: https://github.com/Tencent/ncnn/blob/master/benchmark/README.md
