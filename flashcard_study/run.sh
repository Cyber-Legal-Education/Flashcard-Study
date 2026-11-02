#!/usr/bin/env bash
# Launches Flashcard Study using the project's virtual environment if present.
set -eu
cd "$(dirname "$(readlink -f "$0")")"
if [ -x ".venv/bin/python" ]; then
    exec .venv/bin/python main.py
fi
exec python3 main.py
