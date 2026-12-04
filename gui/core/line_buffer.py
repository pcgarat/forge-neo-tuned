"""Buffer de líneas con cursor absoluto, compartido por tareas y logs.

El cliente pide "dame lo que haya desde la línea N". Como el buffer se recorta
por delante para no crecer sin límite, hay que recordar cuántas líneas se
tiraron: si no, el cursor de un cliente que ya iba al día cae más allá de lo
retenido y se queda mudo.
"""

from __future__ import annotations

DEFAULT_LIMIT = 6000


class LineBuffer:
    def __init__(self, limit: int = DEFAULT_LIMIT):
        self.limit = limit
        self.lines: list[dict] = []
        self.dropped = 0

    def reset(self) -> None:
        self.lines = []
        self.dropped = 0

    def append(self, stream: str, text: str) -> None:
        self.lines.append({"stream": stream, "text": text})

    def trim(self, limit: int | None = None) -> None:
        overflow = len(self.lines) - (limit if limit is not None else self.limit)
        if overflow > 0:
            del self.lines[:overflow]
            self.dropped += overflow

    def view_since(self, since: int) -> tuple[list[dict], int]:
        total = self.dropped + len(self.lines)
        # Un cursor por encima del total viene de un buffer anterior (el del
        # contenedor que ya no existe): se empieza por lo retenido en vez de
        # devolver nada y dejar la consola muda para siempre.
        if since > total:
            since = self.dropped
        start = max(0, since - self.dropped)
        return self.lines[start:], total
