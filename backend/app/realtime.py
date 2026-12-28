from __future__ import annotations

import json
from collections import defaultdict

from starlette.websockets import WebSocket


class ConnectionManager:
    """Open WebSockets per GitHub login (in-memory, single replica)."""

    def __init__(self) -> None:
        self._active: dict[str, set[WebSocket]] = defaultdict(set)

    async def connect(self, login: str, ws: WebSocket) -> None:
        await ws.accept()
        self._active[login].add(ws)

    def disconnect(self, login: str, ws: WebSocket) -> None:
        conns = self._active.get(login)
        if conns:
            conns.discard(ws)
            if not conns:
                self._active.pop(login, None)

    async def send(self, login: str, message: dict) -> None:
        data = json.dumps(message)
        for ws in list(self._active.get(login, ())):
            try:
                await ws.send_text(data)
            except Exception:
                self.disconnect(login, ws)


manager = ConnectionManager()


async def notify_idea(login: str, idea_id: int, action: str = "updated") -> None:
    """Tell a person's open pages that an idea changed."""
    await manager.send(login, {"type": "idea", "action": action, "id": idea_id})


async def notify_board(login: str) -> None:
    """Tell a person's open pages to refetch the board."""
    await manager.send(login, {"type": "board"})
