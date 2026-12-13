#!/usr/bin/env bash
# Run Sign Maker straight from Python (no exe). Needed libraries install themselves.
cd "$(dirname "$0")"
exec python3 sign_maker.py "$@"
