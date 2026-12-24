"""Домен движка KoboldCpp: автодетект-информация, горячая смена моделей,
выгрузка/возврат по веткам провайдеров, фоновая сверка, TTS/STT-прокси.

Все отправители reload_config (смена настроек, hot-swap, фоновая сверка)
живут здесь и сериализованы `_engine_reload_lock`; метка предохранителя
`_engine_reload_at` ставится до отправки (TOCTOU)."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel

from . import images
from .config import config, save_config
from .llm import provider_chain

router = APIRouter()


# ---------- фон: сверка моделей движка с режимами провайдеров ----------
_RECONCILE_TICK = 60.0        # каденция сверки
_RECONCILE_SETTLE = 360.0     # после любой перезагрузки ждём окончания загрузки моделей (минус смерть движка от второй)


async def _engine_reconcile_once(stale: int) -> int:
    """Один тик сверки; возвращает новое значение счётчика рассогласований.

    Действуем со второго ПОДРЯД замеченного рассогласования и только когда с
    последней перезагрузки прошло время оседания — reload поверх ещё идущей
    загрузки убивает движок (лаунчер KoboldCpp молча умирает от второй
    перезагрузки посреди рестарта). Выделено из цикла, чтобы тестировать
    без таймеров.
    """
    from . import models_detect
    import time as _time
    if _engine_load_plan(models_detect.load_pick() or {}) is None:
        return 0
    stale += 1
    if stale < 2:
        return stale
    if _time.time() - _engine_reload_at["ts"] < _RECONCILE_SETTLE:
        return stale        # недавно была перезагрузка — модели ещё грузятся
    await _sync_engine_load()
    return 0


async def _engine_reconciler() -> None:
    """Фоновая сверка занятости VRAM движка с режимами провайдеров (лучшее усилие).

    Перезапущенная консоль KoboldCpp грузит все модели разом — даже когда мастер
    уже на внешнем API и текстовая модель в VRAM не нужна. Раз в минуту сверяем
    pick с цепочками провайдеров и лишнее выгружаем (_sync_engine_load сам
    понимает, когда менять нечего и когда движок занят). Сбои глотаем —
    следующий тик попробует снова. Отключается переменной окружения
    SKAZITEL_RECONCILE=0 (так делают тесты, чтобы не трогать реальные pick/движок).
    """
    if os.environ.get("SKAZITEL_RECONCILE") == "0":
        return
    stale = 0
    await asyncio.sleep(45)   # стартовый подъём движка не подгоняем
    while True:
        try:
            stale = await _engine_reconcile_once(stale)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(_RECONCILE_TICK)


class EngineModelsReq(BaseModel):
    """Смена локальных моделей движка: пустые поля — автодетект, no_sd — без художника."""
    text: str = ""
    image: str = ""
    no_sd: bool = False


class TtsReq(BaseModel):
    text: str = ""


class SttReq(BaseModel):
    audio: str = ""   # data:-URL или чистый base64 (wav)

@router.get("/api/models-info")
async def models_info() -> dict[str, Any]:
    """Какие модели движка найдены и с чем KoboldCpp запущен (автодетект run_kobold.bat)."""
    from . import models_detect
    picked = models_detect.load_pick()
    style = (picked or {}).get("style")
    # скан может резолвить ярлыки через PowerShell — уводим из event loop,
    # чтобы один запрос настроек не подвешивал всю игру
    available = await asyncio.to_thread(models_detect.scan_models)
    return {"picked": picked,
            "available": available,
            "current_style": config.image_style,
            # стиль приложения должен совпадать с художником движка (steps/cfg/промпты);
            # без художника (не найден/отключён) сверять не с чем
            "style_mismatch": bool(picked and picked.get("image")
                                   and style in images.STYLES and style != config.image_style)}


def _engine_root() -> str:
    """Корень движка для админ-API (админ-маршруты живут вне /v1 и /sdapi)."""
    return (config.sd_base_url or "http://127.0.0.1:5001").rstrip("/")


ENGINE_TESTED = (1, 125, 1)   # на этой версии проверены занятость движка (/api/extra/perf), img2img и админ-API
IMG2IMG_SINCE = (1, 62, 2)    # /sdapi/v1/img2img эмулируется с этой версии (заметки релизов KoboldCpp)


def parse_version(text: Any) -> tuple[int, int, int] | None:
    """«1.125.1» или «v1.62.2» → (1, 125, 1); всё остальное (test, beta, пусто) → None."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(text or "").strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def engine_hint(status: dict[str, Any], supports_admin: bool) -> str:
    """Подсказка по возможностям движка для игрока; пусто — всё на месте (или движок молчит).

    supports_admin — умеет ли сам koboldcpp.exe включать админ-API (--help): от этого
    зависит, что советовать — обновить exe или просто запустить движок лаунчером.
    """
    if not status.get("up"):
        return ""
    notes: list[str] = []
    if not status.get("admin"):
        notes.append(
            "админ-API движка выключен — модели не сменить на лету: запустите движок через start_game.bat "
            "(лаунчер сам передаёт --admin)" if supports_admin else
            "в вашем koboldcpp.exe нет админ-API — модели не сменить на лету: обновите stack/koboldcpp.exe")
    if status.get("img2img") is False:
        if status.get("txt2img"):
            notes.append(f"движок не умеет img2img (нужен KoboldCpp {'.'.join(map(str, IMG2IMG_SINCE))} или новее): "
                         "рисунок по опорной картинке не выйдет — обновите stack/koboldcpp.exe")
        elif status.get("artist_local", True):
            # художник не загружен (запуск без sd, выгрузка, сбой загрузки) — к версии движка
            # отношения не имеет; художник на внешнем API (artist_local=False) — не отсутствие
            notes.append("художник движка не загружен — локальных картинок и рисунка по опорной картинке не будет")
    ver = parse_version(status.get("version"))
    if ver and ver < ENGINE_TESTED:
        notes.append(f"KoboldCpp {status['version']} старше проверенной версии "
                     f"{'.'.join(map(str, ENGINE_TESTED))} — лучше обновить stack/koboldcpp.exe")
    return "; ".join(notes)


# Умеет ли koboldcpp.exe включать админ-API (--help). Исполняемый файл отвечает около
# 15 с (успевает прощупать видеокарты), поэтому запрос статуса его не ждёт: проверка
# идёт в фоне один раз за жизнь процесса, а до её ответа считаем, что exe умеет.
_EXE_ADMIN: dict[str, Any] = {"done": False, "ok": True, "task": None}


async def _probe_exe_admin() -> None:
    from . import models_detect
    try:
        _EXE_ADMIN["ok"] = bool(await asyncio.to_thread(models_detect.engine_supports_admin))
    except Exception:
        _EXE_ADMIN["ok"] = True
    finally:
        _EXE_ADMIN["done"] = True
        _EXE_ADMIN["task"] = None


def _supports_admin() -> bool:
    """Что известно об exe на этот момент; проверки ещё не было и она не запущена — запускаем."""
    if not _EXE_ADMIN["done"] and _EXE_ADMIN["task"] is None:
        try:
            _EXE_ADMIN["task"] = asyncio.get_running_loop().create_task(_probe_exe_admin())
        except RuntimeError:
            pass   # петли событий нет (синхронный вызов) — проверит следующий запрос
    return bool(_EXE_ADMIN["ok"])


@router.get("/api/engine/models/status")
async def engine_models_status() -> dict[str, Any]:
    """Жив ли движок, есть ли админ-API, какая модель мастера загружена, готова ли озвучка.

    Для поллинга в UI после горячей смены моделей: пока новая модель грузится,
    порт движка лежит — это нормальная часть перезагрузки. tts/transcribe —
    голос движка (Qwen3-TTS) и распознавание (Whisper) из /api/extra/version.

    Там же — возможности движка для старта партии (сцена 3): version — как её
    называет движок, img2img — по версии (движок о нём не сообщает: None, если
    версию не разобрать), hint — что отсутствует и что делать; пусто, когда всё
    на месте. txt2img — загружен ли художник, artist_local — нужен ли он локально
    (есть ли локальная нога в цепочке художника): без художника img2img False,
    но советовать обновление тут нечего. Админ-API узнаём по полю admin из
    /api/extra/version: у KoboldCpp 1.125.1 list_options отвечает 200 и с
    выключенным админ-API, так что код ответа там ни о чём не говорит
    (живой замер 24.12.2026).
    """
    out: dict[str, Any] = {"up": False, "admin": False, "model": None, "tts": False, "stt": False,
                           "version": None, "img2img": None, "vision": False,
                           "txt2img": False, "artist_local": "local" in provider_chain("image"), "hint": ""}
    async with httpx.AsyncClient(timeout=5.0) as c:
        try:
            r = await c.get(_engine_root() + "/api/extra/version")
            out["up"] = r.status_code == 200
        except httpx.HTTPError:
            return out
        if not out["up"]:
            return out
        v: dict[str, Any] = {}
        try:
            v = r.json() or {}
            if not isinstance(v, dict):
                v = {}
            out["tts"] = bool(v.get("tts"))
            out["stt"] = bool(v.get("transcribe"))
            out["vision"] = bool(v.get("vision"))
            out["txt2img"] = bool(v.get("txt2img"))
            out["version"] = str(v.get("version") or "") or None
            ver = parse_version(out["version"])
            if ver is None:
                out["img2img"] = None      # версию не разобрать — не выдумываем ни умений, ни их отсутствия
            else:
                out["img2img"] = bool(v.get("txt2img")) and ver >= IMG2IMG_SINCE
        except ValueError:
            pass
        if "admin" in v:
            out["admin"] = bool(v["admin"])
        else:
            # старый движок без поля admin: остаётся запасной путь — список конфигов
            # админ-API (пустой список = админ-API выключен)
            try:
                ra = await c.get(_engine_root() + "/api/admin/list_options")
                out["admin"] = ra.status_code == 200 and bool(ra.json())
            except (httpx.HTTPError, ValueError):
                pass
        try:
            # у KoboldCpp модель отдаётся на /api/v1/model (просто /v1/model — 404)
            rm = await c.get(_engine_root() + "/api/v1/model")
            if rm.status_code == 200:
                # koboldcpp отвечает "koboldcpp/<имя-без-.gguf>"; без моделей — "inactive"
                name = str((rm.json() or {}).get("result") or "").replace("\\", "/").split("/")[-1]
                for ext in (".gguf", ".kcpps", ".kcppt"):
                    if name.lower().endswith(ext):
                        name = name[: -len(ext)]
                        break
                out["model"] = name or None
                if out["model"] == "inactive":
                    out["model"] = None   # nomodel-режим: мастер выгружен, живёт только художник
        except (httpx.HTTPError, ValueError):
            pass
    # чего движку не хватает — по кэшу проверки exe; сам --help здесь не ждём (см. _supports_admin)
    out["hint"] = engine_hint(out, _supports_admin())
    return out


@router.post("/api/tts")
async def api_tts(req: TtsReq) -> Response:
    """Синтез речи движком (Qwen3-TTS): текст -> аудио-байты."""
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(400, "нечего озвучивать")
    try:
        async with httpx.AsyncClient(timeout=180.0) as c:
            r = await c.post(_engine_root() + "/api/extra/tts",
                             json={"input": text[:4000]})
    except httpx.HTTPError as exc:
        raise HTTPException(503, f"движок не отвечает ({type(exc).__name__}) — озвучка недоступна") from exc
    if r.status_code != 200:
        detail = ""
        try:
            detail = str(((r.json() or {}).get("detail") or {}).get("msg", ""))[:160]
        except ValueError:
            pass
        raise HTTPException(502, f"движок не озвучил текст (HTTP {r.status_code}) {detail}".strip())
    return Response(content=r.content,
                    media_type=r.headers.get("content-type", "audio/wav"))


@router.post("/api/stt")
async def api_stt(req: SttReq) -> dict[str, Any]:
    """Распознавание речи движком (Whisper): base64 wav -> текст."""
    audio = req.audio or ""
    if audio[:5].lower() == "data:" and "," in audio:
        audio = audio.split(",", 1)[1]   # срезаем data:audio/wav;base64,
    if len(audio) > 16_000_000:
        raise HTTPException(413, "слишком большое аудио (лимит ~12 МБ бинарных данных)")
    try:
        raw = base64.b64decode(audio, validate=False)
    except Exception as exc:
        raise HTTPException(400, "аудио не похоже на base64") from exc
    if not raw:
        raise HTTPException(400, "пустое аудио")
    try:
        async with httpx.AsyncClient(timeout=180.0) as c:
            r = await c.post(_engine_root() + "/api/extra/transcribe",
                             json={"audio_data": "data:audio/wav;base64," + audio.strip()})
    except httpx.HTTPError as exc:
        raise HTTPException(503, f"движок не отвечает ({type(exc).__name__}) — распознавание недоступно") from exc
    if r.status_code != 200:
        raise HTTPException(502, f"движок не распознал аудио (HTTP {r.status_code})")
    try:
        text = str((r.json() or {}).get("text", ""))
    except ValueError:
        text = ""
    return {"text": text.strip()}

def _engine_load_plan(pick: dict) -> tuple[bool, bool] | None:
    """Какие ветки движка должны быть выгружены: (текст, картинки) по цепочкам
    провайдеров и pick; None — состояние уже правильное, движок трогать не нужно."""
    text_ext = provider_chain("text") == ["external"]
    image_ext = provider_chain("image") == ["external"]
    # nomodel-режим требует sdmodel: без художника текст в отрыве не выгрузить.
    # Полная выгрузка (обе ветки внешние) работает и без художника — она не
    # ограничена. Вырожденный случай «мастер внешний, художник объявлен
    # локальным, но SD-модели нет» оставляем как есть: единственный инструмент
    # unload_model прихватил бы и озвучку движка.
    has_image = bool(pick.get("image")) and not pick.get("image_disabled")
    both_ext = text_ext and image_ext
    want_text = text_ext and (both_ext or has_image)
    want_image = image_ext and (both_ext or has_image)
    cur = pick.get("unloaded")
    cur = "full" if cur is True else (cur or False)   # старые булевы пометки = полная выгрузка
    if (cur in ("text", "full")) == want_text and (cur in ("image", "full")) == want_image:
        return None
    return want_text, want_image


async def _engine_busy() -> bool:
    """Занят ли движок генерацией (текст посреди ответа / SD рисует картинку).

    Незанятость проверяем перед своей перезагрузкой: reload убивает идущий
    запрос. Занят текстом показывает /api/extra/perf: idle = 0, пока модель
    отвечает, queue — ждущие запросы. /api/extra/generate/check для этого
    не годится: он отдаёт текст и во время генерации, и после неё — последняя
    генерация лежит там до следующей (KoboldCpp 1.125.1), и «непустой текст»
    означал «занят» навсегда после первого же ответа. Прогресс SD —
    /sdapi/v1/progress (A1111-совместимый). Недоступность движка или старый
    движок без perf — «не занят»: перезагрузка всё равно не дойдёт (админ-API
    моложе perf), а по художнику прогресс виден и так.
    """
    if images.queue.pending:
        return True   # в очереди картинок есть работа: перезагрузка отнимет у неё художника
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            try:
                r = await c.get(_engine_root() + "/api/extra/perf")
                perf = r.json() if r.status_code == 200 else {}
                if isinstance(perf, dict):
                    idle, queue = perf.get("idle"), perf.get("queue")
                    if idle == 0 or (isinstance(queue, (int, float)) and queue > 0):
                        return True
            except (httpx.HTTPError, ValueError):
                pass
            try:
                r = await c.get(_engine_root() + "/sdapi/v1/progress")
                prog = (r.json() or {}).get("progress")
                if isinstance(prog, (int, float)) and prog > 0.01:
                    return True
            except (httpx.HTTPError, ValueError):
                pass
    except Exception:
        pass
    return False


async def _sync_engine_load() -> None:
    """Выгрузить из движка модели тех ветвей, что ушли на внешние API, и вернуть их при возврате.

    Мастер на внешнем API — текстовая модель не нужна: движок перезагружается
    конфигом с nomodel (художник и голос остаются работать). Художник на
    внешнем API — SD-модель не нужна: конфиг без sd-полей. Обе ветки внешние —
    полная выгрузка спец-целью unload_model (VRAM/RAM свободны, процесс и
    консоль живут, обратное переключение мгновенное). Возврат локальной ветки
    грузит модели обратно тем же kcpps-механизмом. Лучшее усилие: движок
    выключен, без админ-API, занят генерацией или уже перезагружается — молча
    пропускаем (фоновая сверка доберёт), смене провайдера это не мешает.
    """
    from . import models_detect
    pick = models_detect.load_pick() or {}
    if not pick.get("text"):
        return  # движком не пользовались
    plan = _engine_load_plan(pick)
    if plan is None:
        return  # состояние движка уже правильное
    want_text, want_image = plan
    import time as _time
    async with _engine_reload_lock:
        # окно больше горячего обмена: модели грузятся минутами, reload поверх
        # ещё идущей загрузки убивает движок; пропуск доберёт фоновая сверка
        if _time.time() - _engine_reload_at["ts"] < 120.0:
            return "deferred"   # движок в середине другой перезагрузки — вторую он не переживёт
        if await _engine_busy():
            return  # не рвём идущую генерацию — фоновая сверка повторит
        _engine_reload_at["ts"] = _time.time()   # метка ДО отправки: второй отправитель не пройдёт
        ok = False
        try:
            async with httpx.AsyncClient(timeout=15.0) as c:
                if want_text and want_image:
                    r = await c.post(_engine_root() + "/api/admin/reload_config",
                                     json={"filename": "unload_model"})
                else:
                    kcpps_path = models_detect.MODELS_DIR / "skazitel.kcpps"
                    kcpps_path.parent.mkdir(parents=True, exist_ok=True)
                    kcpps_path.write_text(json.dumps(
                        models_detect.build_kcpps(pick, drop_text=want_text, drop_image=want_image),
                        ensure_ascii=False, indent=1), encoding="utf-8")
                    r = await c.post(_engine_root() + "/api/admin/reload_config",
                                     json={"filename": kcpps_path.name})
            ok = r.status_code == 200
            if ok:
                try:
                    ok = bool((r.json() or {}).get("success"))
                except ValueError:
                    ok = False
        except Exception:
            return
        if ok:
            # pick перечитываем и меняем точечно: за окно запроса его мог
            # переписать горячий обмен (CLAUDE.md #11 — load-modify-save)
            fresh = models_detect.load_pick() or pick
            state = ("full" if want_text and want_image
                     else "text" if want_text else "image" if want_image else False)
            models_detect.save_pick({**fresh, "unloaded": state})


_engine_reload_at: dict[str, float] = {"ts": 0.0}   # предохранитель от двойного применения
_engine_reload_lock = asyncio.Lock()   # один reload_config в полёте: pick, kcpps и движок — общие
_engine_models_pending: dict[str, Any] = {"sig": None}   # выбор, застрявший в pending (reload не доехал)


@router.put("/api/engine/models")
async def engine_models(req: EngineModelsReq) -> dict[str, Any]:
    """Горячая смена локальных моделей KoboldCpp без перезапуска консоли.

    Выбранные модели уходят в stack/models/skazitel.kcpps и админ-API движка
    (reload_config): старые выгружаются, новые грузятся в том же процессе —
    ресурсы держат только активные модели. Ветки на внешних API не грузятся
    (конфиг с nomodel / без sd-полей — как их видит _engine_load_plan).
    Неизменный выбор — no-op.
    """
    from . import models_detect
    # скан/подбор могут резолвить ярлыки и читать заголовки GGUF — не в event loop;
    # strict_encoder=False: при горячей смене художнику нужен его энкодер,
    # даже если тот крупнее выбранного мастера (иначе диффузия не поднимется)
    new_pk = await asyncio.to_thread(
        models_detect.pick, prefer_text=req.text,
        prefer_image="" if req.no_sd else req.image, strict_encoder=False)
    if req.no_sd:
        # пустой prefer_image в pick() — это автоподбор, а не «без художника»
        new_pk["image"] = None
        new_pk["image_path"] = None
        new_pk["image_gb"] = 0
    if not new_pk.get("text"):
        raise HTTPException(400, "в папке stack/models не найден GGUF для мастера")
    current = models_detect.load_pick()
    same = bool(current) and current.get("text") == new_pk["text"] \
        and (current.get("image") or None) == (new_pk.get("image") or None)
    if req.no_sd:
        same = same and not current.get("image")
    # прошлый выбор застрял в pending (reload был пропущен из-за предохранителя,
    # pick/kcpps уже переписаны) — повторное «Применить» обязано ДОЕХАТЬ до
    # движка, а не отчитываться «уже загружены»
    pending_sig = _engine_models_pending.get("sig")
    if same and pending_sig is not None:
        same = False
        _engine_models_pending["sig"] = None
    if same:
        # модели те же, но стиль настроек мог разъехаться (например, после ручной
        # смены через консоль) — применяем выбор значит и примиряем стиль
        if new_pk.get("style") in images.STYLES and config.image_style != new_pk["style"]:
            config.image_style = new_pk["style"]  # type: ignore[assignment]
            save_config(config)
        return {"changed": False, "text": new_pk["text"], "image": new_pk.get("image")}

    prev_pick = models_detect.PICK_PATH.read_text(encoding="utf-8") \
        if models_detect.PICK_PATH.exists() else None

    def rollback_pick(reason: str, status: int) -> HTTPException:
        # движок не принял новую конфигурацию — возвращаем прежнюю картину в вебе
        if prev_pick is not None:
            models_detect.PICK_PATH.write_text(prev_pick, encoding="utf-8")
        elif models_detect.PICK_PATH.exists():
            models_detect.PICK_PATH.unlink()
        return HTTPException(status, reason)

    # ветки на внешних API грузить незачем: конфиг и пометка pick — по плану
    # провайдеров (например, внешний мастер -> сразу nomodel, без загрузки
    # текстовой модели, которую фоновая сверка тут же выгрузила бы)
    plan = _engine_load_plan(new_pk)
    drop_text, drop_image = plan if plan is not None else (False, False)
    state = ("full" if drop_text and drop_image
             else "text" if drop_text else "image" if drop_image else False)
    kcpps_path = models_detect.MODELS_DIR / "skazitel.kcpps"
    async with _engine_reload_lock:
        kcpps_path.parent.mkdir(parents=True, exist_ok=True)
        kcpps_path.write_text(json.dumps(
            models_detect.build_kcpps(new_pk, drop_text=drop_text, drop_image=drop_image),
            ensure_ascii=False, indent=1), encoding="utf-8")
        models_detect.save_pick({**new_pk, "unloaded": state})
        import time as _time
        now = _time.time()
        if now - _engine_reload_at["ts"] < 120.0:
            # лаунчер koboldcpp не переживает вторую перезагрузку посреди рестарта
            # от первой (молча умирает; модели грузятся минутами) — повтор не
            # отправляем; выбор записан в pick/kcpps, помечаем pending, чтобы
            # повторное «Применить» точно доставило его в движок
            _engine_models_pending["sig"] = (new_pk.get("text"), new_pk.get("image") or None)
            return {"changed": True, "accepted": True, "pending": True,
                    "text": new_pk["text"], "image": new_pk.get("image"),
                    "style": new_pk.get("style"), "unloaded": state or None}
        _engine_models_pending["sig"] = None
        _engine_reload_at["ts"] = now   # метка ДО отправки: конкурент не пройдёт
        try:
            async with httpx.AsyncClient(timeout=15.0) as c:
                r = await c.post(_engine_root() + "/api/admin/reload_config",
                                 json={"filename": kcpps_path.name})
        except httpx.HTTPError as exc:
            raise rollback_pick(f"движок не запущен или не отвечает ({type(exc).__name__}) — "
                                f"выбор не применён; запустите его run_kobold.bat", 503) from exc
        if r.status_code in (404, 405):
            raise rollback_pick("движок запущен без админ-API смены моделей: закройте и откройте "
                                "консоль движка (run_kobold.bat) один раз — дальше модели можно "
                                "менять отсюда без перезапусков", 409)
        body: dict = {}
        try:
            body = r.json() or {}
        except ValueError:
            pass
        if r.status_code != 200 or not body.get("success"):
            raise rollback_pick(f"движок отклонил перезагрузку (HTTP {r.status_code})", 502)

    # стиль приложения подстраивается под нового художника, чтобы не горел рассинхрон
    if new_pk.get("style") in images.STYLES and config.image_style != new_pk["style"]:
        config.image_style = new_pk["style"]  # type: ignore[assignment]
        save_config(config)
    return {"changed": True, "accepted": True, "text": new_pk["text"],
            "image": new_pk.get("image"), "style": new_pk.get("style"),
            "unloaded": state or None}


# ---------- очередь картинок ----------
@router.get("/api/images/queue")
async def images_queue(job_id: str = "") -> dict[str, Any]:
    """Что рисует художник и кто ждёт — индикатор «в очереди: N».

    position — место задания job_id среди ждущих (0 — уже рисует, null — не в очереди).
    """
    return images.queue.snapshot(job_id)


@router.delete("/api/images/queue/{job_id}")
async def images_queue_cancel(job_id: str) -> dict[str, Any]:
    """Снять ждущую картинку из очереди. Идущую движок не прерывает — поздно."""
    state = images.queue.cancel(job_id)
    if state == "missing":
        raise HTTPException(404, "задание не найдено: картинка уже нарисовалась или снята")
    if state == "running":
        raise HTTPException(409, "эта картинка уже рисует — движок не умеет прерывать рисунок")
    return {"ok": True, "id": job_id}
