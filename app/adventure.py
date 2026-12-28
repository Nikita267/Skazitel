"""События игры, общие для одиночных ходов и раундов."""
from copy import deepcopy
from . import journal, atlas, world, realm

MODULES = (journal, realm, world, atlas,)
LIVE = ("journal", "profiles", "realm", "world", "atlas",)
REWIND = ("realm", "companion", "world", "atlas",)


def background(game, recent):
    return "\n\n".join(filter(None, (m.context(game, recent) for m in MODULES)))


def refresh(game, fresh):
    for key in LIVE:
        if key in fresh:
            game[key] = fresh[key]
        else:
            game.pop(key, None)


def snapshot(game):
    return {key: deepcopy(game[key]) for key in REWIND if key in game}


def restore(game, data):
    for key in REWIND:
        if key in data:
            game[key] = deepcopy(data[key])
        else:
            game.pop(key, None)


def settle(game, state, narrative):
    for module in MODULES:
        module.settle(game, state, narrative)
