# -*- coding: utf-8 -*-
"""Сторож настоящего config.json в общем прогоне (stack/run_tests.py).

24.12.2026 набор stack/test_usage.py дошёл до PUT /api/settings без перехвата
save_config и перезаписал пользовательский config.json значениями стенда:
saves_dir указывал на удалённый временный каталог, внешняя ветка — на фейковый
адрес. Резервной копии не было, файл собрали заново по снимку из истории сессий.
Отсюда два правила: набор, способный дойти до save_config, перехватывает его сам
(и уводит CONFIG_PATH), а общий прогон сторожит файл — на случай, когда забыли.

Тот же день, живой прогон: в настоящем saves/usage.json оказались тестовые цифры.
Набор stack/test_providers.py звал модель, не уведя saves_dir, а со сцены 2 каждый
вызов модели пишет в этот файл расход за день и статистику веток. Расход — не конфиг,
потеря его приложение переживёт, но цифры в настройках стали враньём. Сторож
распространён и на usage.json: он лежит в saves_dir настоящего конфига.
Запуск: python stack/test_config_guard.py (настоящие config.json и usage.json не трогает)."""
from __future__ import annotations

import contextlib
import io
import json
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
USAGE_OK = b'{"days": {"2026-12-24": {"text": {"in": 12, "out": 34}}}}'
USAGE_BAD = b'{"days": {"2026-12-24": {"text": {"in": 1482, "out": 2268}}}, "stats": {"text": {}}}'
TMP = Path(tempfile.mkdtemp(prefix="skazitel_guard_"))
REAL_CONFIG = rt.CONFIG          # сторож в стенде смотрит на временные файлы
REAL_STATE = rt._config_state()  # каким настоящий config.json был до стенда (в CI его нет)
REAL_USAGE = rt.USAGE
REAL_USAGE_STATE = rt._usage_state()
REAL_COMMANDS = rt.COMMANDS
# наборы, дотягивающиеся до эндпоинтов, которые пишут конфиг: изоляция проверяется по исходникам
EXPOSED_SETS = ("test_settings_api.py", "test_usage.py", "test_refusal.py", "test_stats.py", "test_llm_log.py")
CFG = TMP / "config.json"
USE = TMP / "saves" / "usage.json"
rt.CONFIG = CFG
rt.USAGE = USE


def put(data: bytes | None) -> None:
    """Состояние файла: данные — записать, None — убрать."""
    if data is None:
        CFG.unlink(missing_ok=True)
    else:
        CFG.write_bytes(data)


def use(data: bytes | None) -> None:
    """Состояние usage.json стенда: данные — записать, None — убрать."""
    if data is None:
        USE.unlink(missing_ok=True)
    else:
        USE.parent.mkdir(parents=True, exist_ok=True)
        USE.write_bytes(data)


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


def t_usage_path():
    """Где лежит настоящий usage.json: в saves_dir конфига — как его читает приложение."""
    default = rt.ROOT / "saves" / "usage.json"
    check("путь расхода: конфига нет — каталог по умолчанию", rt._usage_path(None) == default, str(rt._usage_path(None)))
    check("путь расхода: пустой saves_dir — каталог по умолчанию",
          rt._usage_path(b'{"saves_dir": ""}') == default, str(rt._usage_path(b'{"saves_dir": ""}')))
    check("путь расхода: относительный saves_dir считается от корня проекта — оттуда запускаются наборы",
          rt._usage_path(b'{"saves_dir": "my_saves"}') == rt.ROOT / "my_saves" / "usage.json",
          str(rt._usage_path(b'{"saves_dir": "my_saves"}')))
    elsewhere = json.dumps({"saves_dir": str(TMP / "elsewhere")}).encode()
    check("путь расхода: абсолютный saves_dir берётся как есть",
          rt._usage_path(elsewhere) == TMP / "elsewhere" / "usage.json", str(rt._usage_path(elsewhere)))
    check("путь расхода: битый конфиг — каталог по умолчанию, как у приложения",
          rt._usage_path(b"{\xca}\xee json") == default and rt._usage_path(b"[1, 2]") == default
          and rt._usage_path(b'{"saves_dir": 5}') == default, str(rt._usage_path(b"{\xca}\xee json")))
    check("путь расхода: настоящий USAGE ведёт туда, куда говорит настоящий конфиг",
          REAL_USAGE == rt._usage_path(REAL_STATE), f"{REAL_USAGE}")


def t_usage_untouched():
    use(None)
    check("расход: файла не было и не появилось: сторож молчит", rt._usage_guard(None) == "" and not USE.exists())
    use(USAGE_OK)
    check("расход: файл на месте и не менялся: сторож молчит",
          rt._usage_guard(USAGE_OK) == "" and USE.read_bytes() == USAGE_OK)


def t_usage_broken():
    use(USAGE_OK)
    use(USAGE_BAD)                 # набор звал модель, не уведя saves_dir
    note = rt._usage_guard(USAGE_OK)
    check("расход: тест дописал в usage.json: сторож возвращает файл байт в байт",
          note == ("тест перезаписал настоящий usage.json (расход за день и статистика веток) "
                   "— файл возвращён к состоянию до прогона")
          and USE.read_bytes() == USAGE_OK, f"{note!r} {USE.read_bytes()!r}")
    use(USAGE_OK)
    use(None)
    note = rt._usage_guard(USAGE_OK)
    check("расход: тест стёр usage.json: сторож возвращает файл",
          note and "стер" in note and USE.read_bytes() == USAGE_OK, f"{note!r}")
    shutil.rmtree(USE.parent)
    note = rt._usage_guard(USAGE_OK)
    check("расход: тест стёр usage.json вместе с каталогом сейвов: сторож возвращает файл",
          note and "стер" in note and USE.read_bytes() == USAGE_OK, f"{note!r}")
    use(None)
    use(USAGE_BAD)
    note = rt._usage_guard(None)
    check("расход: тест создал usage.json там, где его не было: сторож убирает за ним",
          note and "создал" in note and not USE.exists(), f"{note!r} {USE.exists()}")
    now = REAL_USAGE.read_bytes() if REAL_USAGE.exists() else None
    check("сторож стенда не трогает настоящий usage.json — каким был, таким и остался",
          REAL_USAGE != USE and now == REAL_USAGE_STATE, str(REAL_USAGE))


def t_whole_run_usage():
    """Настоящий main(): набор звал модель, не уведя saves_dir — статистика потекла в настоящий файл."""
    use(None)
    put(GOOD)
    writer = (rf"import pathlib; p = pathlib.Path(r'{USE}'); p.parent.mkdir(parents=True, exist_ok=True); "
              rf"p.write_bytes({USAGE_BAD!r})")
    rt.COMMANDS = [("пишущий расход", [sys.executable, "-c", writer]),
                   ("чистый набор", [sys.executable, "-c", "pass"])]
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            rc = rt.main()
    finally:
        rt.COMMANDS = REAL_COMMANDS
    text = out.getvalue()
    check("прогон: набор, написавший в usage.json, назван по имени и помечен провалом",
          rc == 1 and ("СТОРОЖ РАСХОДА: «пишущий расход» тест создал настоящий usage.json (расход за день "
                       "и статистика веток) — файл возвращён к состоянию до прогона") in text
          and "ПРОВАЛЕНО: 1 из 2 — пишущий расход" in text, text[-700:])
    check("прогон: после прогона usage.json — каким был до него (не было)", not USE.exists())
    check("прогон: набор, написавший только в usage.json, конфиг не тронул — сторож конфига молчит",
          "СТОРОЖ КОНФИГА" not in text and CFG.read_bytes() == GOOD, text[-500:])
    check("прогон: честный набор зелёный, испорченный — красный",
          re.search(r"^\s+ok\s+чистый набор", text, re.M) is not None
          and re.search(r"^\s+FAIL\s+пишущий расход", text, re.M) is not None, text)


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
    check("прогон: снимок расхода берётся до наборов, сверка — после каждого следом за конфигом",
          src.index("usage_before = _usage_state()") < src.index("for name, cmd in COMMANDS:")
          and loop.count("_usage_guard(usage_before)") == 1
          and loop.index("_config_guard(config_before)") < loop.index("_usage_guard(usage_before)")
          < loop.index("results.append((name, ok, dt))"))
    check("прогон: тронутый расход красит набор, даже если тот вышел с кодом 0",
          loop.index("_usage_guard(usage_before)") < loop.index("ok = False", loop.index("_usage_guard(usage_before)"))
          < loop.index("results.append"))
    providers = (ROOT / "stack" / "test_providers.py").read_text(encoding="utf-8")
    check("набор test_providers.py: saves_dir уведён во временный каталог — вызовы модели пишут статистику на диск",
          "config.saves_dir = TMP" in providers, "")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        t_state_untouched()
        t_state_broken()
        t_whole_run()
        t_usage_path()
        t_usage_untouched()
        t_usage_broken()
        t_whole_run_usage()
        t_sources()
    finally:
        rt.CONFIG, rt.USAGE, rt.COMMANDS = REAL_CONFIG, REAL_USAGE, REAL_COMMANDS
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nСторож config.json и usage.json: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
