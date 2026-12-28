# -*- coding: utf-8 -*-
"""Прогнать все тесты разом. Запуск: python stack/run_tests.py (или stack/run_tests.bat).

Самопроверка мета-теста (test_static_selfcheck) портит и восстанавливает
файлы статики — поэтому он всегда идёт последним.

Настоящий config.json сторожится: в git его нет и резервной копии тоже, а набор,
дошедший до save_config без перехвата, перезаписывает его значениями стенда
(временный saves_dir, фейковый адрес внешней ветки). Сторож снимает файл до
прогона и сверяет после каждого набора: виновник назван по имени, файл возвращён,
прогон красный.

С ним сторожится saves/usage.json — расход за день и статистика веток: со сцены 2
каждый вызов модели пишет их на диск, и набор, не уведший saves_dir во временный
каталог, оставляет в пользовательской статистике тестовые цифры.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.json"


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _usage_path(config_bytes: bytes | None) -> Path:
    """Настоящий usage.json лежит в saves_dir конфига — как его читает приложение:
    относительный путь считается от корня проекта (оттуда запускаются наборы),
    отсутствующий или битый конфиг даёт каталог по умолчанию."""
    try:
        root = Path(json.loads(config_bytes or b"{}").get("saves_dir") or "saves")
    except (ValueError, TypeError, AttributeError):
        root = Path("saves")
    return (root if root.is_absolute() else ROOT / root) / "usage.json"


USAGE = _usage_path(_read(CONFIG))


def _restore(path: Path, before: bytes | None, what: str) -> str:
    """Вернуть файл к состоянию до прогона; непустая строка — что случилось."""
    now = _read(path)
    if now == before:
        return ""
    did = "создал" if before is None else ("стер" if now is None else "перезаписал")
    try:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(before)
    except OSError as exc:
        return f"тест {did} {what} и вернуть его не вышло ({exc})"
    return f"тест {did} {what} — файл возвращён к состоянию до прогона"


def _config_state() -> bytes | None:
    return _read(CONFIG)


def _config_guard(before: bytes | None) -> str:
    return _restore(CONFIG, before, "настоящий config.json")


def _usage_state() -> bytes | None:
    return _read(USAGE)


def _usage_guard(before: bytes | None) -> str:
    return _restore(USAGE, before, "настоящий usage.json (расход за день и статистика веток)")

COMMANDS = [
    ("целостность UI", ["node", "stack/test_static.js"]),
    ("разметка мастера", ["node", "stack/test_rich.js"]),
    ("ключевые слова лора", [sys.executable, "stack/test_lore.py"]),
    ("подбор знаний мира и кодекса", [sys.executable, "stack/test_lore_match.py"]),
    ("схема сейва и миграции", [sys.executable, "stack/test_save_schema.py"]),
    ("кубики: преимущество, помеха, критические", [sys.executable, "stack/test_dice_rules.py"]),
    ("кубики на клиенте", ["node", "stack/test_dice_rules.js"]),
    ("архив партии", [sys.executable, "stack/test_archive.py"]),
    ("архив партии на клиенте", ["node", "stack/test_archive.js"]),
    ("карточки SillyTavern", [sys.executable, "stack/test_stcard.py"]),
    ("карточки SillyTavern на клиенте", ["node", "stack/test_stcard.js"]),
    ("цепочка провайдеров", [sys.executable, "stack/test_providers.py"]),
    ("кто ответил", [sys.executable, "stack/test_who_answered.py"]),
    ("расходы и потолок", [sys.executable, "stack/test_usage.py"]),
    ("отказ без ошибки", [sys.executable, "stack/test_refusal.py"]),
    ("статистика веток", [sys.executable, "stack/test_stats.py"]),
    ("журнал запросов", [sys.executable, "stack/test_llm_log.py"]),
    ("цепочка художника", [sys.executable, "stack/test_images_chain.py"]),
    ("очередь картинок", [sys.executable, "stack/test_image_queue.py"]),
    ("описание-якорь внешности", [sys.executable, "stack/test_image_anchor.py"]),
    ("описание-якорь на клиенте", ["node", "stack/test_image_anchor.js"]),
    ("опорный портрет героя", [sys.executable, "stack/test_ref_portrait.py"]),
    ("опорный портрет на клиенте", ["node", "stack/test_ref_portrait.js"]),
    ("картинка привязана к ходу", [sys.executable, "stack/test_image_turn.py"]),
    ("фон по ходам в новелле", ["node", "stack/test_vn_turns.js"]),
    ("эндпоинты настроек", [sys.executable, "stack/test_settings_api.py"]),
    ("возможности движка на клиенте", ["node", "stack/test_engine_caps.js"]),
    ("редактор промптов", [sys.executable, "stack/test_prompts.py"]),
    ("главы и тома памяти", [sys.executable, "stack/test_chapters.py"]),
    ("кодекс мира", [sys.executable, "stack/test_codex.py"]),
    ("стоп-темы", [sys.executable, "stack/test_taboos.py"]),
    ("ИИ-игроки", [sys.executable, "stack/test_ai_players.py"]),
    ("наблюдатели и «ваш ход»", [sys.executable, "stack/test_mp_watch.py"]),
    ("наблюдатели и «ваш ход» на клиенте", ["node", "stack/test_mp_watch.js"]),
    ("кампания", [sys.executable, "stack/test_campaign.py"]),
    ("кампания на клиенте", ["node", "stack/test_campaign.js"]),
    ("снаряжение", [sys.executable, "stack/test_equipment.py"]),
    ("находки с подтверждением", [sys.executable, "stack/test_loot_pending.py"]),
    ("человек-мастер", [sys.executable, "stack/test_master_mode.py"]),
    ("сбой хода ничего не теряет", [sys.executable, "stack/test_interrupted.py"]),
    ("сбойный ход на клиенте", ["node", "stack/test_interrupted.js"]),
    ("очередь картинок на клиенте", ["node", "stack/test_image_queue.js"]),
    ("пометки сообщений", ["node", "stack/test_message_marks.js"]),
    ("расходы и потолок на клиенте", ["node", "stack/test_usage.js"]),
    ("отказ без ошибки на клиенте", ["node", "stack/test_refusal.js"]),
    ("статистика веток на клиенте", ["node", "stack/test_stats.js"]),
    ("журнал запросов на клиенте", ["node", "stack/test_llm_log.js"]),
    ("снимок маршрутов (рефакторинг main.py)", [sys.executable, "stack/test_routes.py"]),
    ("фейковый движок для e2e", [sys.executable, "stack/test_e2e_server.py"]),
    ("сторож config.json и usage.json", [sys.executable, "stack/test_config_guard.py"]),
    ("Скорость хода", [sys.executable, "stack/test_pace.py"]),
    ("Скорость хода на клиенте", ["node", "stack/test_pace.js"]),
    ("Дневник", [sys.executable, "stack/test_journal.py"]),
    ("Дневник на клиенте", ["node", "stack/test_journal.js"]),
    ("Персонажи", [sys.executable, "stack/test_realm.py"]),
    ("Персонажи на клиенте", ["node", "stack/test_realm.js"]),
    ("Время и фракции", [sys.executable, "stack/test_world.py"]),
    ("Время и фракции на клиенте", ["node", "stack/test_world.js"]),
    ("Карта земель", [sys.executable, "stack/test_atlas.py"]),
    ("Карта земель на клиенте", ["node", "stack/test_atlas.js"]),
    ("Другие судьбы", [sys.executable, "stack/test_fates.py"]),
    ("Другие судьбы на клиенте", ["node", "stack/test_fates.js"]),
    ("Погружение на клиенте", ["node", "stack/test_immersion.js"]),
    ("Отряд", [sys.executable, "stack/test_team.py"]),
    ("Отряд на клиенте", ["node", "stack/test_team.js"]),
    ("Мастерская", [sys.executable, "stack/test_workshop.py"]),
    ("Мастерская на клиенте", ["node", "stack/test_workshop.js"]),
    ("самопроверка тестов (портит и чинит статику)", ["node", "stack/test_static_selfcheck.js"]),
]


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    # фоновая сверка моделей движка в тестах не нужна: чужие наборы поднимают
    # app через with TestClient (lifespan!), не изолируя pick и адрес движка
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "SKAZITEL_RECONCILE": "0"}
    config_before = _config_state()   # чей файл ни был бы config.json — после прогона он таким и останется
    usage_before = _usage_state()     # то же для расхода и статистики: их пишет каждый вызов модели
    results = []
    print("Сказитель — прогон всех тестов\n" + "=" * 46)
    for name, cmd in COMMANDS:
        t0 = time.time()
        try:
            r = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=300)
            ok, out = r.returncode == 0, (r.stdout or "") + (r.stderr or "")
        except FileNotFoundError:
            ok, out = False, f"не найден исполняемый файл: {cmd[0]}"
        except subprocess.TimeoutExpired:
            ok, out = False, "превышено время (300 с)"
        touched = _config_guard(config_before)
        if touched:
            ok = False   # набор прошёл, но пописал пользовательский файл — это провал набора
            print(f"  СТОРОЖ КОНФИГА: «{name}» {touched}; в наборе не перехвачен save_config")
        touched = _usage_guard(usage_before)
        if touched:
            ok = False
            print(f"  СТОРОЖ РАСХОДА: «{name}» {touched}; в наборе не изолирован saves_dir")
        dt = time.time() - t0
        results.append((name, ok, dt))
        print(f"  {'ok  ' if ok else 'FAIL'}  {name}  ·  {dt:.1f} с")
        if not ok:
            fails = [l for l in out.splitlines() if "FAIL" in l]
            tail = "\n".join(fails[-12:] + ["— хвост —"] + out.strip().splitlines()[-6:])
            print("        " + tail.replace("\n", "\n        "))
    failed = [r for r in results if not r[1]]
    print("=" * 46)
    if failed:
        print(f"ПРОВАЛЕНО: {len(failed)} из {len(results)} — {', '.join(f[0] for f in failed)}")
        return 1
    print(f"Все проверки пройдены: {len(results)} наборов за {sum(r[2] for r in results):.0f} с")
    return 0


if __name__ == "__main__":
    sys.exit(main())
