"""Servidor HTTP y servicio compartido de la GUI."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .service import Service
from .server import serve

REPO_ROOT = Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="forge-neo-gui",
        description="GUI local de forge-neo (se abre en el navegador).",
    )
    parser.add_argument("--port", type=int, default=0, help="puerto; 0 elige uno libre")
    parser.add_argument(
        "--no-browser", action="store_true", help="no abrir el navegador automáticamente"
    )
    args = parser.parse_args(argv)

    service = Service(REPO_ROOT)
    try:
        server = serve(service, port=args.port, open_browser=not args.no_browser)
    except OSError as exc:
        print(f"No se pudo abrir el puerto: {exc}", file=sys.stderr)
        return 1

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nCerrando…", file=sys.stderr)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
