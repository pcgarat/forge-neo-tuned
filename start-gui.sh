#!/usr/bin/env bash
# Arranca la GUI de forge-neo en el navegador.
#
# Cero paquetes del sistema: todo sale de la biblioteca estándar de Python 3,
# que el proyecto ya usa (make up-interactive y los tests). No hay venv ni pip
# porque no hay nada que instalar.
#
# El servidor escucha solo en 127.0.0.1 y exige un testigo de sesión en cada
# escritura, así que no queda expuesto a la red ni a otras webs del navegador.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="${PYTHON:-python3}"

if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "No encuentro '$PYTHON'. La GUI solo necesita python3 (sin paquetes extra)." >&2
  exit 1
fi

if [ ! -d "$REPO_DIR/gui/server" ]; then
  echo "No encuentro $REPO_DIR/gui/server; ejecuta el script desde el repo." >&2
  exit 1
fi

export PYTHONPATH="$REPO_DIR${PYTHONPATH:+:$PYTHONPATH}"

exec "$PYTHON" "$REPO_DIR/gui/app.py" "$@"
