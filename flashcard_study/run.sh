#!/usr/bin/env bash
# Launches Flashcard Study using the project's virtual environment if present.
set -eu
umask 077   # files created by the app (database, journal) stay private to you
cd "$(dirname "$(readlink -f "$0")")"
if [ -x ".venv/bin/python" ]; then
    exec .venv/bin/python main.py
fi
# python3-tk belongs to the system Python, so prefer it over pyenv/conda builds.
if [ -x /usr/bin/python3 ]; then
    exec /usr/bin/python3 main.py
fi
exec python3 main.py
