# 0001 — Single core container with SQLite and in-process job queue

- Status: accepted (2026-12-09)
- Context: Single user, staging data only, must run on a 4 GB Raspberry Pi and on Docker Desktop.
- Options: (A) one container FastAPI + static web + SQLite; (B) house stack api + Next.js server + Postgres (3-4 containers); (C) FastAPI + HTMX server-rendered.
- Decision: A. The UI (crop editor, before/after slider, map, face boxes) needs a rich client, which rules out C. B costs RAM and setup for data that is deleted after export.
- Consequences: job queue is a SQLite table + asyncio dispatcher + ProcessPoolExecutor; no horizontal scaling (not needed). Splitting a worker container out stays possible later.
