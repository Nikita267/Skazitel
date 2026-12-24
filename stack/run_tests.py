# -*- coding: utf-8 -*-
"""Прогнать все тесты разом. Запуск: python stack/run_tests.py (или stack/run_tests.bat).

Самопроверка мета-теста (test_static_selfcheck) портит и восстанавливает
файлы статики — поэтому он всегда идёт последним.

Настоящий config.json сторожится: в git его нет и резервной копии тоже, а набор,
дошедший до save_config без перехвата, перезаписывает его значениями стенда
(временный saves_dir, фейковый адрес внешней ветки). Сторож снимает файл до
прогона и сверяет после каждого набора: виновник назван по имени, файл возвращён,
прогон красный.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.json"


def _config_state() -> bytes | None:
    try:
        return CONFIG.read_bytes()
    except OSError:
        return None


def _config_guard(before: bytes | None) -> str:
    """Вернуть config.json к состоянию до прогона; непустая строка — что случилось."""
    now = _config_state()
    if now == before:
        return ""
    what = "создал" if before is None else ("стер" if now is None else "перезаписал")
    try:
        if before is None:
            CONFIG.unlink(missing_ok=True)
        else:
            CONFIG.write_bytes(before)
    except OSError as exc:
        return f"тест {what} настоящий config.json и вернуть его не вышло ({exc})"
    return f"тест {what} настоящий config.json — файл возвращён к состоянию до прогона"

COMMANDS = [
    ("целостность UI", ["node", "stack/test_static.js"]),
    ("разметка мастера", ["node", "stack/test_rich.js"]),
    ("ключевые слова лора", [sys.executable, "stack/test_lore.py"]),
    ("подбор знаний мира и кодекса", [sys.executable, "stack/test_lore_match.py"]),
    ("цепочка провайдеров", [sys.executable, "stack/test_providers.py"]),
    ("кто ответил", [sys.executable, "stack/test_who_answered.py"]),
    ("расходы и потолок", [sys.executable, "stack/test_usage.py"]),
    ("отказ без ошибки", [sys.executable, "stack/test_refusal.py"]),
    ("статистика веток", [sys.executable, "stack/test_stats.py"]),
    ("журнал запросов", [sys.executable, "stack/test_llm_log.py"]),
    ("цепочка художника", [sys.executable, "stack/test_images_chain.py"]),
    ("очередь картинок", [sys.executable, "stack/test_image_queue.py"]),
    ("эндпоинты настроек", [sys.executable, "stack/test_settings_api.py"]),
    ("редактор промптов", [sys.executable, "stack/test_prompts.py"]),
    ("главы и тома памяти", [sys.executable, "stack/test_chapters.py"]),
    ("кодекс мира", [sys.executable, "stack/test_codex.py"]),
    ("стоп-темы", [sys.executable, "stack/test_taboos.py"]),
    ("ИИ-игроки", [sys.executable, "stack/test_ai_players.py"]),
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
    ("сторож config.json", [sys.executable, "stack/test_config_guard.py"]),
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
