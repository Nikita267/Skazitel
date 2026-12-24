# -*- coding: utf-8 -*-
"""Сторож настоящего config.json в общем прогоне (stack/run_tests.py).

24.12.2026 набор stack/test_usage.py дошёл до PUT /api/settings без перехвата
save_config и перезаписал пользовательский config.json значениями стенда:
saves_dir указывал на удалённый временный каталог, внешняя ветка — на фейковый
адрес. Резервной копии не было, файл собрали заново по снимку из истории сессий.
Отсюда два правила: набор, способный дойти до save_config, перехватывает его сам
(и уводит CONFIG_PATH), а общий прогон сторожит файл — на случай, когда забыли.
Запуск: python stack/test_config_guard.py (настоящий config.json не трогает)."""
from __future__ import annotations

import contextlib
import io
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "stack"))

import run_tests as rt  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


GOOD = b'{\n  "engine_port": 5001,\n  "saves_dir": "saves"\n}\n'
BAD = b'{"saves_dir": "C:\\\\Temp\\\\sf_usage_dead", "llm_provider": "hybrid"}'
TMP = Path(tempfile.mkdtemp(prefix="skazitel_guard_"))
REAL_CONFIG = rt.CONFIG          # сторож в стенде смотрит на временный файл
REAL_STATE = rt._config_state()  # каким настоящий config.json был до стенда (в CI его нет)
REAL_COMMANDS = rt.COMMANDS
# наборы, дотягивающиеся до эндпоинтов, которые пишут конфиг: изоляция проверяется по исходникам
EXPOSED_SETS = ("test_settings_api.py", "test_usage.py", "test_refusal.py", "test_stats.py", "test_llm_log.py")
CFG = TMP / "config.json"
rt.CONFIG = CFG


def put(data: bytes | None) -> None:
    """Состояние файла: данные — записать, None — убрать."""
    if data is None:
        CFG.unlink(missing_ok=True)
    else:
        CFG.write_bytes(data)


def t_state_untouched():
    put(None)
    check("файла не было и не появилось: сторож молчит", rt._config_guard(None) == "" and not CFG.exists())
    put(GOOD)
    check("файл на месте и не менялся: сторож молчит", rt._config_guard(GOOD) == "" and CFG.read_bytes() == GOOD)
    put(GOOD)                     # тест переписал файл тем же содержимым
    check("переписан тем же содержимым: это не порча, сторож молчит",
          rt._config_guard(GOOD) == "" and CFG.read_bytes() == GOOD)


def t_state_broken():
    put(GOOD)
    put(BAD)                      # тест дошёл до save_config без перехвата
    note = rt._config_guard(GOOD)
    check("тест перезаписал config.json: сторож возвращает файл байт в байт",
          note == "тест перезаписал настоящий config.json — файл возвращён к состоянию до прогона"
          and CFG.read_bytes() == GOOD, f"{note!r} {CFG.read_bytes()!r}")
    put(GOOD)
    put(None)
    note = rt._config_guard(GOOD)
    check("тест стёр config.json: сторож возвращает файл",
          note and "стер" in note and CFG.read_bytes() == GOOD, f"{note!r}")
    put(None)
    put(BAD)
    note = rt._config_guard(None)
    check("тест создал config.json там, где его не было: сторож убирает за ним",
          note and "создал" in note and not CFG.exists(), f"{note!r} {CFG.exists()}")
    now = REAL_CONFIG.read_bytes() if REAL_CONFIG.exists() else None
    check("сторож стенда не трогает настоящий config.json — каким был, таким и остался",
          REAL_CONFIG == ROOT / "config.json" and REAL_CONFIG != CFG and now == REAL_STATE, str(REAL_CONFIG))


def t_whole_run():
    """Настоящий main() с двумя наборами-имитациями: один пишет конфиг, второй честный."""
    put(GOOD)
    writer = (rf"import pathlib; pathlib.Path(r'{CFG}').write_bytes({BAD!r})")
    rt.COMMANDS = [("портящий конфиг", [sys.executable, "-c", writer]),
                   ("чистый набор", [sys.executable, "-c", "pass"])]
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            rc = rt.main()
    finally:
        rt.COMMANDS = REAL_COMMANDS
    text = out.getvalue()
    check("прогон: набор, написавший в config.json, назван по имени и помечен провалом",
          rc == 1 and "СТОРОЖ КОНФИГА: «портящий конфиг» тест перезаписал настоящий config.json — файл возвращён" in text
          and "ПРОВАЛЕНО: 1 из 2 — портящий конфиг" in text, text[-700:])
    check("прогон: после прогона config.json — каким был до него", CFG.read_bytes() == GOOD)
    check("прогон: честный набор зелёный, испорченный — красный",
          re.search(r"^\s+ok\s+чистый набор", text, re.M) is not None
          and re.search(r"^\s+FAIL\s+портящий конфиг", text, re.M) is not None, text)


def t_sources():
    """Правила, которые сторож подстраховывает: перехват в самих наборах."""
    src = (ROOT / "stack" / "run_tests.py").read_text(encoding="utf-8")
    loop = src[src.index("    for name, cmd in COMMANDS:"):src.index("    failed = [r for r in results")]
    check("прогон: снимок конфига берётся до наборов, сверка — после каждого",
          src.index("_config_state()   #") < src.index("for name, cmd in COMMANDS:")
          and loop.count("_config_guard(config_before)") == 1
          and loop.index("_config_guard(config_before)") < loop.index("results.append((name, ok, dt))"))
    check("прогон: тронутый конфиг красит набор, даже если тот вышел с кодом 0",
          "if touched:" in loop and loop.index("if touched:") < loop.index("ok = False") < loop.index("results.append"))
    for name in EXPOSED_SETS:
        tsrc = (ROOT / "stack" / name).read_text(encoding="utf-8")
        check(f"набор {name}: save_config перехвачен в обоих доменах, где его зовут (настройки и движок)",
              re.search(r"import app\.settings\b|from app import .*\bsettings\b", tsrc) is not None
              and re.search(r"import app\.engine\b|from app import .*\bengine\b", tsrc) is not None
              and ".save_config = " in tsrc, name)
    usage = (ROOT / "stack" / "test_usage.py").read_text(encoding="utf-8")
    check("набор test_usage.py: CONFIG_PATH уведён во временный каталог — даже неперехваченная запись мимо",
          "config.CONFIG_PATH = TMP" in usage, "")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t_state_untouched()
        t_state_broken()
        t_whole_run()
        t_sources()
    finally:
        rt.CONFIG, rt.COMMANDS = REAL_CONFIG, REAL_COMMANDS
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nСторож config.json: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
