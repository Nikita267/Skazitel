"""Право менять общую партию."""
from fastapi import HTTPException, Request


def require_editor(game: dict, request: Request) -> None:
    if game.get("mp"):
        from .mp import _mp_player
        player = _mp_player(game["mp"], request.headers.get("x-mp-secret", ""))
        if not player or not player.get("is_host"):
            raise HTTPException(403, "Общую партию меняет ведущий")


async def shared_edit(request: Request) -> None:
    """Общие правки сетевого стола проходят с ключом ведущего."""
    game_id = request.path_params.get("game_id")
    if not game_id or request.method in ("GET", "HEAD", "OPTIONS"):
        return
    if request.scope["route"].path == "/api/games/{game_id}/finish":
        return  # проверяет ключ из тела запроса
    from . import storage
    game = storage.load(game_id)
    if game:
        require_editor(game, request)
