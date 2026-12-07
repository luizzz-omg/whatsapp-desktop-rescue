#!/bin/sh
# Rescate de WhatsApp (macOS/Linux): solo funciona el paso 3 con un historial ya creado en Windows.
cd "$(dirname "$0")"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
exec .venv/bin/python -m rescate "$@"
