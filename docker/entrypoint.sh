#!/bin/sh
# Low-memory mode (m34): the allocator and libvips variables only work when set before the
# interpreter starts, and only that mode wants them (VIPS_CONCURRENCY=1 slows everyone else).
# The app makes the call (immascan_api/lowmem.py, the same rule Settings shows); a variable
# already set is kept. Then the command runs as given (the app, or the worker's).
set -e
eval "$(python -m immascan_api.lowmem)"
exec "$@"
