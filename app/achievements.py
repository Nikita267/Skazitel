"""Достижения игрока: глобальные вехи по всем партиям.

Механика заимствована у StoryForge (экран прогресса игрока); в локальной
версии без аккаунтов и валюты — необязательные вехи с тостами. Состояние
мира (сколько партий/ходов/картинок) считается по сейвам на лету, поэтому
ручного редактирования не требуется.
"""
from __future__ import annotations

# metric — ключ из storage.gather_stats(); goal — порог открытия
ACHIEVEMENTS: list[dict] = [
    {"id": "first_game", "title": "Первые шаги", "desc": "начать первую партию",
     "icon": "sword", "metric": "games", "goal": 1},
    {"id": "ten_turns", "title": "Разогрев", "desc": "сыграть 10 ходов",
     "icon": "play", "metric": "turns", "goal": 10},
    {"id": "hundred_turns", "title": "Сказитель", "desc": "сыграть 100 ходов",
     "icon": "book", "metric": "turns", "goal": 100},
    {"id": "marathon", "title": "Марафон", "desc": "сыграть 500 ходов",
     "icon": "clock", "metric": "turns", "goal": 500},
    {"id": "level5", "title": "Опытный герой", "desc": "довести героя до 5 уровня",
     "icon": "crown", "metric": "level", "goal": 5},
    {"id": "level10", "title": "Легенда", "desc": "довести героя до 10 уровня",
     "icon": "sparkles", "metric": "level", "goal": 10},
    {"id": "first_finish", "title": "Конец истории", "desc": "завершить партию",
     "icon": "flag", "metric": "finished", "goal": 1},
    {"id": "saga_closed", "title": "Сага закрыта", "desc": "завершить три партии",
     "icon": "scroll", "metric": "finished", "goal": 3},
    {"id": "heir", "title": "Наследник", "desc": "завершить две партии в одной кампании",
     "icon": "userPlus", "metric": "campaign_finished", "goal": 2},
    {"id": "questmaster", "title": "Квестовик", "desc": "закрыть 10 квестов во всех партиях",
     "icon": "check", "metric": "quests_done", "goal": 10},
    {"id": "chronicler", "title": "Летописец", "desc": "собрать 15 записей знаний мира",
     "icon": "map", "metric": "lore", "goal": 15},
    {"id": "artist", "title": "Художник", "desc": "создать 25 иллюстраций",
     "icon": "image", "metric": "images", "goal": 25},
    {"id": "gambler", "title": "Кости брошены", "desc": "50 проверок и бросков",
     "icon": "dice", "metric": "rolls", "goal": 50},
    {"id": "hero_maker", "title": "Создатель героев", "desc": "5 героев в библиотеке",
     "icon": "users", "metric": "heroes", "goal": 5},
]


def evaluate(stats: dict, unlocked: dict) -> list[dict]:
    """Новые достижения по текущей статистике (то, что ещё не открыто и достигнуто)."""
    fresh = []
    for d in ACHIEVEMENTS:
        if d["id"] not in unlocked and stats.get(d["metric"], 0) >= d["goal"]:
            fresh.append(d)
    return fresh
