"""Право менять общую партию."""
from fastapi import HTTPException, Request


def require_editor(game: dict, request: Request) -> None:
    if game.get("mp"):
        from .mp import _mp_player
        player = _mp_player(game["mp"], request.headers.get("x-mp-secret", ""))
        if not player or not player.get("is_host"):
            raise HTTPException(403, "Общую партию меняет ведущий")
