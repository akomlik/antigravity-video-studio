#!/bin/zsh
SCRIPT_DIR="${0:A:h}"
open "http://127.0.0.1:8765/" &
exec "$SCRIPT_DIR/.venv/bin/unison-vo" --port 8765
