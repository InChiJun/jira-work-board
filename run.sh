#!/usr/bin/env bash
# Usage: ./run.sh [--host H] [--port P]   (default 127.0.0.1:8790)
exec python3 "$(dirname "$(readlink -f "$0")")/server.py" "$@"
