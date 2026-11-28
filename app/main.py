"""Локальный StoryForge — FastAPI-сервер игры."""
from __future__ import annotations

import asyncio
import base64
import html as html_esc
import json
import os
import re
import uuid
from contextlib import asynccontextmanager

import httpx
import random
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import images, storage
from .achievements import ACHIEVEMENTS, evaluate as evaluate_achievements
from .config import APP_VERSION, config, save_config
from .gm import (MODES, STAT_RU, build_system_prompt, chapter_title as gm_chapter_title,
                 companion_action, ai_player_action, decide_check, extract_state,
                 generate_character, generate_choices, generate_loot, match_lore,
                 modifier, pc_reply, summarize_chunk, translate_scene)
from .llm import (LLMError, attribution_headers, estimate_tokens, llm, provider_chain,
                  set_image_provider, set_text_provider)
from .templates import TEMPLATES, template_by_id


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


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    task = asyncio.create_task(_engine_reconciler())
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(title="Сказитель", lifespan=_lifespan)


# ---------- модели запросов ----------
class NewGameReq(BaseModel):
    title: str = ""
    setting_key: str = "dark_fantasy"
    custom_desc: str = ""
    mode: str = ""              # classic | novel | hardcore; пусто — режим шаблона или classic
    length: str = "normal"      # short | normal | long
    template_id: str = ""       # готовый мир из библиотеки шаблонов
    master: str = "ai"          # ai | human — кто ведёт партию (human: ИИ играет героя)


class SheetPatchReq(BaseModel):
    hp_delta: int = 0
    gold_delta: int = 0
    inventory_add: list[str] = []
    inventory_remove: list[str] = []


class CharacterReq(BaseModel):
    character: dict[str, Any] | None = None   # вручную заполненный лист
    answers: str = ""                          # или ответы для ИИ-генерации


class TurnReq(BaseModel):
    action: str


class ImageReq(BaseModel):
    mode: str = "scene"        # scene | portrait | custom
    prompt: str = ""


class DiceReq(BaseModel):
    expr: str = "1d20"


class HeroReq(BaseModel):
    character: dict[str, Any]      # лист героя из текущей партии


class CardReq(BaseModel):
    card: dict[str, Any]           # импортируемая карточка мира (JSON)


class SpendStatReq(BaseModel):
    stat: str                      # str|dex|con|int|wis|cha


class QuestsReq(BaseModel):
    quests: list[dict[str, Any]]


class InventoryReq(BaseModel):
    items: list[Any]               # приводим к строкам сами — числа и прочее не роняет


class SettingsReq(BaseModel):
    image_style: str | None = None
    image_width: int | None = None
    image_height: int | None = None
    llm_temperature: float | None = None


class FavoriteReq(BaseModel):
    favorite: bool = False


class FinishReq(BaseModel):
    finished: bool = False


class LootReq(BaseModel):
    hint: str = ""


class CompanionReq(BaseModel):
    companion: dict[str, Any] | None = None   # {name, appearance?, personality?} или null


class EngineModelsReq(BaseModel):
    """Смена локальных моделей движка: пустые поля — автодетект, no_sd — без художника."""
    text: str = ""
    image: str = ""
    no_sd: bool = False


class PromptVariantReq(BaseModel):
    """Создание/обновление именованного варианта промпта."""
    name: str
    parts: dict[str, str] = {}
    activate: bool = True


class PromptActiveReq(BaseModel):
    name: str = ""


class PromptImportReq(BaseModel):
    data: dict[str, Any] = {}


class TtsReq(BaseModel):
    text: str = ""


class SttReq(BaseModel):
    audio: str = ""   # data:-URL или чистый base64 (wav)


# ---------- игры ----------
@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    return {"app_version": APP_VERSION,
            "image_style": config.image_style, "image_width": config.image_width,
            "image_height": config.image_height, "llm_temperature": config.llm_temperature,
            "auto_npc_portraits": config.auto_npc_portraits,
            # мастер (текст)
            "llm_provider": config.llm_provider, "llm_chain": provider_chain("text"),
            "hybrid_text_primary": config.hybrid_text_primary,
            "external_base_url": config.external_base_url,
            "external_model": config.external_model,
            "external_kind": config.external_kind,
            "has_api_key": bool(os.environ.get(config.api_key_env)),
            # художник (картинки)
            "image_provider": config.image_provider, "image_chain": provider_chain("image"),
            "hybrid_image_primary": config.hybrid_image_primary,
            "image_ext_base_url": config.image_ext_base_url,
            "image_ext_model": config.image_ext_model,
            "image_ext_kind": config.image_ext_kind,
            "image_ext_size": config.image_ext_size,
            "has_image_key": bool(os.environ.get(config.image_ext_key_env)),
            "llm_max_context": config.llm_max_context}


@app.put("/api/settings")
async def put_settings(req: SettingsReq) -> dict[str, str]:
    if req.image_style in images.STYLES:
        config.image_style = req.image_style
    if req.image_width:
        config.image_width = min(1536, max(512, req.image_width))
    if req.image_height:
        config.image_height = min(1536, max(512, req.image_height))
    if req.llm_temperature is not None:
        config.llm_temperature = min(1.5, max(0.1, req.llm_temperature))
    save_config(config)
    return {"ok": "saved"}


class AppFlagReq(BaseModel):
    auto_npc_portraits: bool | None = None


@app.put("/api/settings/flags")
async def put_flags(req: AppFlagReq) -> dict[str, Any]:
    if req.auto_npc_portraits is not None:
        config.auto_npc_portraits = req.auto_npc_portraits
        save_config(config)
    return {"auto_npc_portraits": config.auto_npc_portraits}


@app.get("/api/status")
async def status() -> dict[str, Any]:
    return await llm.health_text("local")


@app.get("/api/models-info")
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


@app.get("/api/engine/models/status")
async def engine_models_status() -> dict[str, Any]:
    """Жив ли движок, есть ли админ-API, какая модель мастера загружена, готова ли озвучка.

    Для поллинга в UI после горячей смены моделей: пока новая модель грузится,
    порт движка лежит — это нормальная часть перезагрузки. tts/transcribe —
    голос движка (Qwen3-TTS) и распознавание (Whisper) из /api/extra/version.
    """
    out: dict[str, Any] = {"up": False, "admin": False, "model": None, "tts": False, "stt": False}
    async with httpx.AsyncClient(timeout=5.0) as c:
        try:
            r = await c.get(_engine_root() + "/api/extra/version")
            out["up"] = r.status_code == 200
        except httpx.HTTPError:
            return out
        if not out["up"]:
            return out
        try:
            v = r.json() or {}
            out["tts"] = bool(v.get("tts"))
            out["stt"] = bool(v.get("transcribe"))
        except ValueError:
            pass
        try:
            ra = await c.get(_engine_root() + "/api/admin/list_options")
            out["admin"] = ra.status_code == 200
        except httpx.HTTPError:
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
    return out


@app.post("/api/tts")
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


@app.post("/api/stt")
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
    запрос. Прогресс SD — /sdapi/v1/progress (A1111-совместимый), недописанный
    текст — pending-вывод /api/extra/generate/check. Недоступность движка —
    «не занят»: перезагрузка всё равно не дойдёт.
    """
    try:
        async with httpx.AsyncClient(timeout=5.0) as c:
            try:
                r = await c.get(_engine_root() + "/sdapi/v1/progress")
                prog = (r.json() or {}).get("progress")
                if isinstance(prog, (int, float)) and prog > 0.01:
                    return True
            except (httpx.HTTPError, ValueError):
                pass
            try:
                r = await c.get(_engine_root() + "/api/extra/generate/check")
                for res in (r.json() or {}).get("results") or []:
                    if (res or {}).get("text"):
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


@app.put("/api/engine/models")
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


@app.get("/api/settings-list")
async def settings_list() -> dict[str, Any]:
    from .gm import SETTINGS
    return SETTINGS


# ---------- редактор промптов ----------
@app.get("/api/prompts")
async def get_prompts() -> dict[str, Any]:
    """Реестр промптов одним запросом: роли, пользовательские варианты, активные, текущие тексты."""
    from . import prompts
    ov = prompts.load_overrides()
    roles = [{"id": rid, "name": e["name"], "hint": e["hint"],
              "vars": e["vars"], "parts_default": e["parts"]}
             for rid, e in prompts.ROLES.items()]
    return {"standard": prompts.STANDARD, "roles": roles,
            "variants": {r: sorted(v) for r, v in (ov.get("variants") or {}).items()},
            "active": {r: (ov.get("active") or {}).get(r, prompts.STANDARD) for r in prompts.ROLES},
            "current": {r: prompts.get_parts(r) for r in prompts.ROLES}}


def _check_variant_name(name: str) -> str:
    from . import prompts
    name = (name or "").strip()
    if not name or len(name) > 60 or name == prompts.STANDARD or "/" in name:
        raise HTTPException(400, f"имя варианта: 1–60 символов, не «{prompts.STANDARD}», без слэшей")
    return name


@app.put("/api/prompts/{role}/variant")
async def put_prompt_variant(role: str, req: PromptVariantReq) -> dict[str, Any]:
    """Создать/перезаписать именованный вариант промпта (и сделать активным)."""
    from . import prompts
    entry = prompts.ROLES.get(role)
    if not entry:
        raise HTTPException(404, "неизвестная роль промпта")
    name = _check_variant_name(req.name)
    clean: dict[str, str] = {}
    unknown: list[str] = []
    for part, text in (req.parts or {}).items():
        if part not in entry["parts"]:
            raise HTTPException(400, f"у роли нет части «{part}» (есть: {', '.join(entry['parts'])})")
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, f"часть «{part}» пуста")
        bad = prompts.validate_template(role, part, text)
        if bad:
            unknown.append(f"{part}: {', '.join(bad)}")
        clean[part] = text
    if unknown:
        raise HTTPException(400, "неизвестные переменные — " + "; ".join(unknown))
    ov = prompts.load_overrides()
    variants = ov.setdefault("variants", {}).setdefault(role, {})
    updated = name in variants
    variants[name] = clean if clean else dict(entry["parts"])  # пустые parts = копия стандарта
    if req.activate:
        ov.setdefault("active", {})[role] = name
    prompts.save_overrides(ov)
    return {"ok": True, "updated": updated, "active": req.activate}


@app.delete("/api/prompts/{role}/variant/{name}")
async def delete_prompt_variant(role: str, name: str) -> dict[str, Any]:
    """Удалить пользовательский вариант; активный — сброс на стандартный."""
    from . import prompts
    if role not in prompts.ROLES:
        raise HTTPException(404, "неизвестная роль промпта")
    if name == prompts.STANDARD:
        raise HTTPException(400, "стандартный вариант удалить нельзя")
    ov = prompts.load_overrides()
    variants = (ov.get("variants") or {}).get(role) or {}
    if name not in variants:
        raise HTTPException(404, "нет такого варианта")
    del variants[name]
    if not variants:
        ov["variants"].pop(role, None)
    if (ov.get("active") or {}).get(role) == name:
        ov["active"].pop(role, None)   # вернётся стандартный
    prompts.save_overrides(ov)
    return {"ok": True}


@app.put("/api/prompts/{role}/active")
async def put_prompt_active(role: str, req: PromptActiveReq) -> dict[str, Any]:
    """Переключить активный вариант роли («стандартный» — вернуть встроенный)."""
    from . import prompts
    if role not in prompts.ROLES:
        raise HTTPException(404, "неизвестная роль промпта")
    ov = prompts.load_overrides()
    if req.name and req.name != prompts.STANDARD:
        if req.name not in ((ov.get("variants") or {}).get(role) or {}):
            raise HTTPException(404, "нет такого варианта")
        ov.setdefault("active", {})[role] = req.name
    else:
        (ov.get("active") or {}).pop(role, None)
    prompts.save_overrides(ov)
    return {"ok": True, "active": req.name or prompts.STANDARD}


@app.get("/api/prompts/export")
async def export_prompts():
    """Скачать пользовательские промпты файлом (варианты + активные, без стандартных текстов)."""
    from . import prompts
    body = json.dumps(prompts.snapshot_export(), ensure_ascii=False, indent=1)
    return Response(content=body, media_type="application/json",
                    headers={"Content-Disposition": "attachment; filename=skazitel-prompts.json"})


@app.post("/api/prompts/import")
async def import_prompts(req: PromptImportReq) -> dict[str, Any]:
    """Влить экспорт промптов: совпадающие (роль, имя) перезаписываются."""
    from . import prompts
    data = req.data if isinstance(req.data, dict) else {}
    variants_in = data.get("variants")
    if not isinstance(variants_in, dict):
        raise HTTPException(400, "файл не похож на экспорт промптов: нужен объект с полем variants")
    problems: list[str] = []
    to_merge: dict[str, dict[str, dict[str, str]]] = {}
    for role, variants in variants_in.items():
        if role not in prompts.ROLES:
            problems.append(f"неизвестная роль «{role}»")
            continue
        entry = prompts.ROLES[role]
        for name, parts in (variants or {}).items():
            if name == prompts.STANDARD or not isinstance(parts, dict):
                problems.append(f"{role}: имя «{prompts.STANDARD}» зарезервировано" if name == prompts.STANDARD
                                else f"{role}/{name}: части должны быть объектом")
                continue
            bad_parts = []
            for part, text in parts.items():
                if part not in entry["parts"]:
                    bad_parts.append(part)
                    continue
                bad = prompts.validate_template(role, part, str(text))
                if bad:
                    problems.append(f"{role}/{name}: неизвестные переменные {', '.join(bad)}")
            if bad_parts:
                problems.append(f"{role}/{name}: нет частей {', '.join(bad_parts)}")
            to_merge.setdefault(role, {})[name] = {p: t for p, t in parts.items() if p in entry["parts"]}
    if problems:
        raise HTTPException(400, "; ".join(problems[:8]))
    ov = prompts.load_overrides()
    added = updated = 0
    for role, variants in to_merge.items():
        bucket = ov.setdefault("variants", {}).setdefault(role, {})
        for name, parts in variants.items():
            if name in bucket:
                updated += 1
            else:
                added += 1
            bucket[name] = parts
    activated = 0
    for role, name in (data.get("active") or {}).items():
        if role in prompts.ROLES and name in ((ov.get("variants") or {}).get(role) or {}) \
                and name != prompts.STANDARD:
            ov.setdefault("active", {})[role] = name
            activated += 1
    prompts.save_overrides(ov)
    return {"added": added, "updated": updated, "activated": activated}


@app.post("/api/games")
async def create_game(req: NewGameReq) -> dict[str, Any]:
    template = None
    if req.template_id:
        template = template_by_id(req.template_id)
        if not template:
            raise HTTPException(400, "неизвестный шаблон мира")
    # явный режим важнее; не указан — берём из шаблона (или классика)
    mode = req.mode if req.mode in ("classic", "novel", "hardcore") else (
        template["mode"] if template else "classic")
    game = storage.new_game(req.title, req.setting_key, req.custom_desc, mode, req.length)
    # кто ведёт: нейросеть (по умолчанию) или сам игрок — тогда ИИ отыгрывает героя
    game["master_mode"] = "human" if req.master == "human" else "ai"
    if template:
        # готовый мир: сеттинг и лор из шаблона, название партии — по умолчанию имя мира
        game["setting"] = {"name": template["title"], "description": template["description"]}
        game["lore"] = _clean_card_lore(template.get("lore"))
        game["taboos"] = _clean_taboos(template.get("taboos"))
        if not req.title.strip():
            game["title"] = template["title"]
    storage.save(game)
    return game


@app.get("/api/templates")
async def templates_list() -> list[dict[str, Any]]:
    """Готовые миры: стартовые сценарии с лором для партии в один клик."""
    return [{"id": t["id"], "title": t["title"], "description": t["description"],
             "mode": t["mode"], "lore_count": len(t.get("lore", []))} for t in TEMPLATES]


@app.get("/api/modes")
async def modes() -> dict[str, Any]:
    return MODES


@app.get("/api/games")
async def list_games() -> list[dict[str, Any]]:
    return storage.list_games()


@app.get("/api/games/{game_id}")
async def get_game(game_id: str) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if _backfill_lore_keywords(game):
        storage.save(game)  # старые записи получил недостающие ключи — сохраняем один раз
    # секреты участников не покидают сервер: свой секрет клиент получает один раз при входе
    for p in (game.get("mp") or {}).get("players", []):
        p.pop("secret", None)
    game["ctx"] = _ctx_usage(game)
    return game


def _backfill_lore_keywords(game: dict[str, Any]) -> bool:
    """Дополнить ключи записей знаний, созданных до появления разбора по словам.

    Было: «Лариса, старшая инженер» -> ключ ["лариса, старшая инженер"] (в тексте не найдётся).
    Стало: ["лариса", "инженер", ...]. Портреты и прочие поля не трогаются.
    """
    changed = False
    for e in game.get("lore") or []:
        title = e.get("title", "")
        keys = _lore_keywords(title, list(e.get("keywords") or []))
        # добавляем только новые ключи, существующие не теряем
        merged = list(e.get("keywords") or [])
        for k in keys:
            if k not in merged:
                merged.append(k)
        if merged != e.get("keywords"):
            e["keywords"] = merged[:14]
            changed = True
    return changed


@app.delete("/api/games/{game_id}")
async def delete_game(game_id: str) -> dict[str, bool]:
    if not storage.delete(game_id):
        raise HTTPException(404, "партия не найдена")
    return {"ok": True}


def _int(value: Any, default: int = 0) -> int:
    """Терпимое приведение модельных значений к int: «−4» (типографский минус),
    «25.0» (float из JSON), строки с пробелами, None — не роняют ход после
    готового нарратива и не обнуляют урон/опыт."""
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    try:
        s = str(value).strip()
        for dash in ("−", "–", "—"):
            s = s.replace(dash, "-")
        return int(float(s))
    except (TypeError, ValueError):
        return default


def _norm_hero_sheet(char: dict[str, Any]) -> dict[str, Any]:
    """Клэмп ручного листа героя: статы/здоровье/золото приводятся к числам.

    Золото раньше проходило как есть (строка рендерилась в DOM) — теперь
    клэмпится на входе, как остальные числовые поля."""
    from .gm import STAT_KEYS
    stats = {k: min(18, max(6, int(char.get("stats", {}).get(k, 10)))) for k in STAT_KEYS}
    max_hp = max(10, min(40, int(char.get("max_hp", 15 + stats["con"]))))
    try:
        gold = max(0, min(99999, int(char.get("gold", 10))))
    except (TypeError, ValueError):
        gold = 10
    return {**char, "stats": stats, "max_hp": max_hp, "hp": max_hp, "gold": gold}


@app.post("/api/games/{game_id}/character")
async def set_character(game_id: str, req: CharacterReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if req.character:
        try:
            char = _norm_hero_sheet(req.character)
        except (TypeError, ValueError, AttributeError):
            raise HTTPException(400, "некорректный лист героя: характеристики должны быть числами")
    else:
        char = await generate_character(req.answers, game["setting"])
    game["character"] = char
    storage.save(game)
    return char


# ---------- ход игрока: SSE ----------
def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


CHRONICLE_KEEP = 8       # сколько свежих сообщений остаются вне летописи
CHRONICLE_TRIGGER = 22   # сжинаем, когда неархивированных сообщений больше

LENGTH_TOKENS = {"short": 350, "normal": 650, "long": 1000}


async def maybe_summarize(game: dict[str, Any]) -> None:
    """Сжимает старые сообщения в летопись (для LLM; в сейве остаются целиком)."""
    fresh = [m for m in game["messages"] if not m.get("archived")]
    if len(fresh) <= CHRONICLE_TRIGGER:
        return
    to_archive = fresh[:-CHRONICLE_KEEP]

    def _who(m: dict) -> str:
        if m["role"] == "user":
            return "Герой"
        if m["role"] == "assistant":
            return "Мастер"
        if m["role"] == "companion":
            return m.get("name") or "Спутник"
        return "Кости"

    chunk = "\n".join(f"{_who(m)}: {m['content'][:400]}" for m in to_archive)[:6000]
    new_chronicle = await summarize_chunk(game.get("chronicle", ""), chunk,
                                          game.get("memory_prompt", ""))
    if not new_chronicle:
        return   # летописец сбойнул: не архивируем — иначе события выпадут из памяти мастера
    game["chronicle"] = new_chronicle
    for m in to_archive:
        m["archived"] = True


def _history(game: dict[str, Any], action: str = "") -> list[dict[str, str]]:
    """История для LLM: система + летопись + знания мира + заметка + свежие сообщения.

    action — текущий ход игрока (если есть), тоже участвует в матчинге знаний мира.
    """
    fresh = [m for m in game["messages"] if not m.get("archived")]
    system = build_system_prompt(game)
    if game.get("chronicle"):
        system += f"\n\nЛЕТОПИСЬ (сжатая память прошлых событий):\n{game['chronicle']}"
    # знания мира: ключевые слова ищем в последних сообщениях + текущем действии
    recent = (" ".join(m["content"] for m in fresh[-6:]) + " " + action)[:4000]
    matched = match_lore(game.get("lore"), recent)
    if matched:
        lore_text = "\n".join(f"- {e['title']}: {e['content']}" for e in matched)
        system += f"\n\nЗНАНИЯ МИРА (используй как установленные факты):\n{lore_text}"
    # кодекс: известные места и вещи, упомянутые в последних событиях
    codex_matched = _match_codex(game.get("codex"), recent)
    if codex_matched:
        codex_text = "\n".join(f"- {e['title']}" + (f": {e['text']}" if e.get("text") else "")
                               for e in codex_matched)
        system += f"\n\nКОДЕКС МИРА (известные места и вещи):\n{codex_text}"
    if game.get("authors_note", "").strip():
        system += f"\n\nПРИОРИТЕТНАЯ ЗАМЕТКА АВТОРА (следуй неукоснительно): {game['authors_note'].strip()}"
    msgs: list[dict[str, str]] = [{"role": "system", "content": system}]
    for m in fresh:
        if m["role"] == "user":
            # в мультиплеере действие помечено автором — модель различает игроков
            prefix = f"{m['who']}: " if m.get("who") else ""
            msgs.append({"role": "user", "content": prefix + m["content"]})
        elif m["role"] == "assistant":
            msgs.append({"role": "assistant", "content": m["content"]})
        elif m["role"] == "companion":
            # действие спутника модель видит как факт сцены, а не свои слова
            name = m.get("name") or (game.get("companion") or {}).get("name", "Спутник")
            msgs.append({"role": "user", "content": f"[Спутник {name}]: {m['content']}"})
        elif m["role"] == "system_roll":
            msgs.append({"role": "user", "content": f"[БРОСОК: {m['content']}]"})
    return msgs


def _roll_d20(mod: int) -> dict[str, Any]:
    d = random.randint(1, 20)
    return {"die": d, "modifier": mod, "total": d + mod}


def _merge_messages(fresh: dict[str, Any] | None, base_len: int,
                    game_msgs: list[dict[str, Any]], old_swipes: list[str] | None = None) -> list[dict[str, Any]]:
    """Срез влива сообщений: правки игрока ниже границы генерации побеждают,
    сообщения самой генерации сохраняются. В swipe-режиме не даём вытолкнутому
    ответу вернуться, даже если диск за время генерации укоротили удалением
    (тогда старый ответ съезжает на границу среза)."""
    fm = ((fresh or {}).get("messages") or [])[:base_len]
    if old_swipes is not None and fm:
        last = fm[-1]
        if last.get("content") in old_swipes or (last.get("swipes") or None) == (old_swipes or None):
            fm = fm[:-1]
            return fm + game_msgs[base_len - 1:]
    return fm + game_msgs[base_len:]


@app.post("/api/games/{game_id}/turn")
async def turn(game_id: str, req: TurnReq, _swipe_mode: bool = False) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(400, "это многопользовательская партия — ход идёт раундами через /mp/action")
    if game.get("master_mode") == "human":
        raise HTTPException(400, "вы ведёте эту партию — опишите сцену (мастер-ход)")
    if not game.get("character"):
        raise HTTPException(400, "сначала создайте персонажа")
    action = req.action.strip()[:1000]
    if not action and not _swipe_mode:
        raise HTTPException(400, "пустое действие")
    base_len = len(game["messages"])  # для влива правок, сделанных во время генерации

    async def stream() -> AsyncIterator[str]:
        try:
            mode = game.get("mode", "classic")
            old_swipes: list[str] | None = None
            yield _sse("phase", {"phase": "memory"})
            await maybe_summarize(game)

            if _swipe_mode:
                # свайп: убираем старый ответ из вида модели, его варианты сохраняем;
                # изменения состояния старого варианта откатываем — иначе опыт/урон
                # будут начислены повторно поверх уже применённых
                old = game["messages"].pop()
                _rollback_state(game, old)
                old_swipes = old.get("swipes") or [old["content"]]
                # срез влива считаем ПОСЛЕ выталкивания: иначе свежий сейв вернёт
                # заменённый ответ в историю, и дубликаты накопятся (по одному на свайп)
                nonlocal base_len
                base_len = len(game["messages"])
                history = _history(game)
            else:
                history = _history(game, action)
                roll_info = None

                if mode == "novel":
                    # новелла: без судьи и кубиков — сразу повествование
                    game["messages"].append({"role": "user", "content": action, "ts": _now()})
                    history.append({"role": "user", "content": action})
                else:
                    yield _sse("phase", {"phase": "judge"})
                    decision = await decide_check(history, action)
                    if decision.get("needs_check"):
                        char = game["character"]
                        stat = decision["stat"]
                        mod = modifier(char["stats"][stat]) + _equip_bonus(char, stat)
                        r = _roll_d20(mod)
                        success = r["total"] >= decision["dc"]
                        roll_info = {
                            "stat": STAT_RU[stat], "stat_key": stat, "mod": mod, "dc": decision["dc"],
                            "die": r["die"], "total": r["total"], "success": success,
                            "reason": decision.get("reason", ""),
                        }
                        roll_text = (f"[БРОСОК: {STAT_RU[stat]}, сложность {decision['dc']}. "
                                     f"На кубике {r['die']} {'+' if mod >= 0 else ''}{mod} = {r['total']} — "
                                     f"{'УСПЕХ' if success else 'ПРОВАЛ'}]")
                        game["messages"].append({"role": "user", "content": action, "ts": _now()})
                        game["messages"].append({"role": "system_roll", "content": roll_text,
                                                 "ts": _now(), "roll": roll_info})
                        yield _sse("roll", roll_info)
                        history.append({"role": "user", "content": f"Действие: {action}\n{roll_text}"})
                    else:
                        game["messages"].append({"role": "user", "content": action, "ts": _now()})
                        history.append({"role": "user", "content": action})

            # спутник героя решает, что делает в ответ на происходящее
            # (свайп/перегенерация не запускают новое действие — только пересказ)
            companion = game.get("companion")
            if companion and not _swipe_mode:
                yield _sse("phase", {"phase": "companion"})
                recent = "\n".join(m["content"][:400] for m in game["messages"][-4:])
                act = await companion_action(recent, companion)
                if act:
                    game["messages"].append({"role": "companion", "content": act,
                                             "ts": _now(), "name": companion["name"]})
                    yield _sse("companion", {"name": companion["name"], "action": act})
                    # нарратив строится по той же истории: мастер видит факт сцены
                    history.append({"role": "user",
                                    "content": f"[Спутник {companion['name']}]: {act}"})

            yield _sse("phase", {"phase": "narrate"})
            narrative_parts: list[str] = []
            budget = LENGTH_TOKENS.get(game.get("length", "normal"), 650)
            sampler = game.get("sampler") or {}
            async for chunk in llm.chat_stream(
                    history, max_tokens=budget,
                    temperature=sampler.get("temperature"),
                    top_p=sampler.get("top_p")):
                narrative_parts.append(chunk)
                yield _sse("token", {"text": chunk})

            narrative = "".join(narrative_parts).strip()
            if old_swipes is not None:
                # вернуть сообщение с расширенным списком вариантов
                swipes = old_swipes + [narrative]
                new_msg = {"role": "assistant", "content": narrative, "ts": _now(),
                           "swipes": swipes, "swipe_id": len(swipes) - 1}
            else:
                new_msg = {"role": "assistant", "content": narrative, "ts": _now()}

            # генерация шла долго: влить прямые правки игрока (квесты/инвентарь/
            # очки/заметка/спутник/откат), сделанные во время стрима — ход их не затирает
            fresh = storage.load(game_id)
            if fresh:
                fchar = fresh.get("character") or {}
                # в swipe-режиме состояние с диска НЕ вливаем вовсе: его уже
                # откатил _rollback_state — иначе варианты фармили бы уровень/
                # инвентарь/лут/квесты отвергнутого ответа
                merge_keys: tuple[str, ...] = ()
                if old_swipes is None:
                    merge_keys = ("inventory", "stat_points", "level", "max_hp",
                                  "equipment", "pending_loot")
                for key in merge_keys:
                    if key in fchar:
                        game["character"][key] = fchar[key]
                if old_swipes is None:
                    game["quests"] = fresh.get("quests") or game["quests"]
                if fresh.get("authors_note") is not None:
                    game["authors_note"] = fresh["authors_note"]
                for key in ("companion", "favorite", "status"):
                    if key in fresh:
                        game[key] = fresh[key]
                # правки стоп-тем/памяти, сделанные во время генерации, не затираем
                for key in ("taboos", "memory_prompt", "chapter_size"):
                    if key in fresh:
                        game[key] = fresh[key]
                # правки знаний мира, сделанные во время генерации, не затираем
                if isinstance(fresh.get("lore"), list):
                    known = {str(e.get("title", "")).lower() for e in fresh["lore"] if isinstance(e, dict)}
                    game["lore"] = list(fresh["lore"]) + [e for e in game.get("lore", [])
                                                         if str(e.get("title", "")).lower() not in known]
                game["messages"] = _merge_messages(fresh, base_len, game["messages"], old_swipes)
            game["messages"].append(new_msg)
            # снапшот состояния ДО применения — для отката свайпами/перегенерацией
            new_msg["state_before"] = _state_snapshot(game)

            # извлечение изменений состояния + промпт сцены
            yield _sse("phase", {"phase": "settle"})
            state = await extract_state(narrative)
            died, leveled_to = _apply_state_changes(game, state)
            new_npc_titles = _apply_npc_lore(game, state)
            _apply_codex(game, state)

            # индикатор контекста
            ctx = _ctx_usage(game)

            # выборы: в новелле — всегда; смерть — в боях
            choices: list[str] = []
            if mode == "novel":
                choices = await generate_choices(narrative, mode, game["setting"].get("name", ""))
            _maybe_new_chapter(game, narrative)
            # settle тоже долгий: правки/откаты сообщений за это окно вливаем
            # последним шагом (квесты/лист не трогаем — их только что переписал settle)
            fresh2 = storage.load(game_id)
            if fresh2:
                game["messages"] = _merge_messages(fresh2, base_len, game["messages"], old_swipes)
                if fresh2.get("authors_note") is not None:
                    game["authors_note"] = fresh2["authors_note"]
                for key in ("companion", "taboos", "memory_prompt", "chapter_size"):
                    if key in fresh2:
                        game[key] = fresh2[key]
                if isinstance(fresh2.get("lore"), list):
                    known = {str(e.get("title", "")).lower() for e in fresh2["lore"] if isinstance(e, dict)}
                    game["lore"] = list(fresh2["lore"]) + [e for e in game.get("lore", [])
                                                         if str(e.get("title", "")).lower() not in known]
            storage.save(game)
            # авто-портрет нового НПС (в фоне, без блокировки ответа)
            if new_npc_titles and config.auto_npc_portraits:
                _bg(_npc_portrait(game["id"], new_npc_titles[0]))
            yield _sse("state", _public_state(game, scene_en=state.get("scene_en", ""), ctx=ctx,
                                              new_lore=new_npc_titles))
            if leveled_to:
                yield _sse("levelup", {"level": leveled_to})
            if choices:
                yield _sse("choices", {"choices": choices})
            if died:
                yield _sse("death", {"name": game["character"].get("name", "Герой")})
            for d in await _check_achievements():
                yield _sse("achievement", {"id": d["id"], "title": d["title"], "desc": d["desc"]})
            yield _sse("done", {"messages": len(game["messages"])})
        except LLMError as exc:
            yield _sse("error", {"detail": str(exc)})
        except Exception as exc:  # noqa: BLE001
            yield _sse("error", {"detail": f"непредвиденная ошибка: {exc}"})

    return StreamingResponse(stream(), media_type="text/event-stream")


def _level_for_xp(xp: int) -> int:
    """Уровень по накопленному опыту: переход L→L+1 стоит 100*L xp (100/200/300...)."""
    level, spent = 1, 0
    while xp >= spent + 100 * level:
        spent += 100 * level
        level += 1
    return level


def _ch_id() -> str:
    """Короткий hex-id для глав/томов/записей кодекса/групп стоп-тем."""
    import uuid
    return uuid.uuid4().hex[:8]


def _now_ts() -> int:
    import time
    return int(time.time())


def _ensure_chapters(game: dict[str, Any]) -> list[dict[str, Any]]:
    """Список глав партии; старому сейву без глав создаём «Главу 1» на месте.

    Пустая партия (нет сообщений мастера) главы не имеет. Созданная глава
    попадает в сейв — сохранение делает вызывающий (обычный storage.save хода).
    """
    chapters = game.setdefault("chapters", [])
    game.setdefault("chapter_size", 8)
    has_master = any(m.get("role") == "assistant" for m in game.get("messages", []))
    if not chapters and has_master:
        chapters.append({"id": _ch_id(), "title": "Глава 1", "start": 0, "ts": _now_ts()})
    return chapters


def _maybe_new_chapter(game: dict[str, Any], last_narrative: str) -> None:
    """Закрыть главу при превышении размера и открыть новую на последнем ходе.

    Счётчик — сообщения мастера от начала активной главы. Заголовок — от модели
    (фолбэк «Глава N», имя догенерируется фоном). Вызывается после settle
    ДО storage.save хода — сейв делает вызывающий.
    """
    chapters = _ensure_chapters(game)
    if not chapters:
        return
    size = max(2, int(game.get("chapter_size", 8) or 8))
    last = game["messages"][-1] if game.get("messages") else None
    if not last or last.get("role") != "assistant":
        return
    active = chapters[-1]
    n_master = sum(1 for m in game["messages"][active["start"]:]
                   if m.get("role") == "assistant")
    if n_master < size:
        if not last.get("chapter"):
            last["chapter"] = active["id"]
        return
    new = {"id": _ch_id(), "title": f"Глава {len(chapters) + 1}",
           "start": len(game["messages"]) - 1, "ts": _now_ts()}
    chapters.append(new)
    last["chapter"] = new["id"]
    try:
        _bg(_name_chapter(game["id"], new["id"], last_narrative))
    except RuntimeError:
        pass  # синхронный вызов (тесты) — без петли событий имя остаётся фолбэком


async def _name_chapter(game_id: str, chapter_id: str, narrative: str) -> None:
    """Фоновое имя главы от модели; сбой молчит (останется «Глава N»)."""
    try:
        title = await gm_chapter_title(narrative)
        if not title:
            return
        fresh = storage.load(game_id)
        if not fresh:
            return
        ch = next((c for c in fresh.get("chapters", []) if c["id"] == chapter_id), None)
        if not ch:
            return
        ch["title"] = title
        storage.save(fresh)
    except Exception:
        pass


def _equip_slots(level: int) -> int:
    """Открытых ячеек снаряжения: 3 на первом уровне, +1 за уровень, кап 6."""
    return min(6, 2 + max(1, int(level or 1)))


def _inventory_cap(char: dict[str, Any]) -> int:
    """Вместимость склада: 10 + положительный модификатор Силы."""
    str_val = int((char.get("stats") or {}).get("str", 10) or 10)
    return 10 + max(0, (str_val - 10) // 2)


def _equip_bonus(char: dict[str, Any], stat: str) -> int:
    """Суммарный бонус снаряжения к характеристике (для броска d20)."""
    return sum(int(e.get("mod", 0)) for e in (char.get("equipment") or [])
               if e.get("stat") == stat)


def _state_snapshot(game: dict[str, Any]) -> dict[str, Any]:
    """Снимок изменяемого состоянием игры ДО применения изменений ответа мастера."""
    import copy
    return {"xp": game.get("xp", 0),
            "character": copy.deepcopy(game.get("character")),
            "quests": copy.deepcopy(game.get("quests", []))}


def _rollback_state(game: dict[str, Any], msg: dict[str, Any]) -> None:
    """Откатить изменения состояния, принесённые конкретным ответом мастера.

    Снапшот хранится в самом сообщении (state_before): свайпы и перегенерации
    не должны накапливать опыт/урон от вариантов, которых не было в истории.
    Старые сообщения без снапшота не трогаем.
    """
    snap = msg.get("state_before")
    if not snap:
        return
    game["xp"] = snap.get("xp", 0)
    if snap.get("character") is not None:
        game["character"] = snap["character"]
    game["quests"] = snap.get("quests", [])


def _apply_state_changes(game: dict[str, Any], state: dict[str, Any]) -> tuple[bool, int]:
    """Применить изменения состояния из ответа мастера (одиночный ход и раунд мультиплеера).

    Числовой лист ведётся только у главного героя (хозяина партии). Возвращает
    (герой_умер, новый_уровень_или_0).
    """
    mode = game.get("mode", "classic")
    char = game["character"]
    died, leveled_to = False, 0
    if mode != "novel":
        char["hp"] = max(0, min(char["max_hp"], char["hp"] + _int(state.get("hp_change", 0))))
        died = char["hp"] <= 0  # смерть фиксируем ДО хила уровня
        game["xp"] = game.get("xp", 0) + _int(state.get("xp_award", 0))
        # прокачка: новый уровень даёт +3 к пределу HP и очко характеристики
        new_level = _level_for_xp(game["xp"])
        old_level = int(char.get("level") or 1)
        if new_level > old_level:
            gained = new_level - old_level
            char["level"] = new_level
            char["max_hp"] = min(60, int(char["max_hp"]) + 3 * gained)
            if not died:  # хил уровня не маскирует смерть в тот же ход
                char["hp"] = min(char["max_hp"], int(char["hp"]) + 3 * gained)
            char["stat_points"] = int(char.get("stat_points") or 0) + gained
            leveled_to = new_level
    char["gold"] = max(0, char["gold"] + _int(state.get("gold_change", 0)))
    inv = char.get("inventory", [])
    for raw in state.get("inventory_remove", []):
        item = str(raw).strip()[:60]
        if item in inv:
            inv.remove(item)
        elif item in (char.get("pending_loot") or []):  # не разобран — убираем из находок
            char["pending_loot"] = [x for x in char["pending_loot"] if x != item]
    # новые предметы мастер кладёт в «находки» — герой берёт только то, что
    # игрок решил взять (кнопки в листе героя); дубликаты не копим, имя
    # нормализуем сразу: иначе loot/resolve его не сматчит
    pending = char.setdefault("pending_loot", [])
    for raw in state.get("inventory_add", []):
        item = str(raw).strip()[:60]
        if item and item not in inv and item not in pending and len(pending) < 10:
            pending.append(item)
    for q in state.get("quest_updates", []):
        title = str(q.get("title", "")).strip()
        if not title:
            continue
        found = next((x for x in game["quests"] if x["title"].lower() == title.lower()), None)
        if found:
            found["status"] = q.get("status", found["status"])
            found["note"] = q.get("note", found.get("note", ""))
        else:
            game["quests"].append({"title": title, "status": q.get("status", "active"),
                                   "note": q.get("note", "")})
    return died, leveled_to


def _apply_npc_lore(game: dict[str, Any], state: dict[str, Any]) -> list[str]:
    """НПС из нарратива -> знания мира (авто-лор). Возвращает новых."""
    new_npc_titles: list[str] = []
    hero_name = (game.get("character") or {}).get("name", "").lower()
    guest_names = {(p.get("hero") or {}).get("name", "").lower()
                   for p in (game.get("mp") or {}).get("players", [])}
    for npc in state.get("npc_updates", []) or []:
        name = str(npc.get("name", "")).strip()[:60]
        note = str(npc.get("note", "")).strip()[:300]
        if not name or name.lower() in {hero_name} | guest_names:
            continue
        lore = game.setdefault("lore", [])
        # модель часто пишет «Имя, роль»: заголовком оставляем только имя,
        # роль уходит в описание, а ключами становятся и имя, и роль по словам
        title, role = _split_npc_title(name)
        if note and role and role.lower() not in note.lower():
            note = (role[:1].upper() + role[1:] + ". " + note).strip()[:400]
        found = next((e for e in lore if e["title"].lower() == title.lower()), None)
        if found:
            if note and len(note) > len(found.get("content", "")):
                found["content"] = note
            continue
        lore.append({"title": title, "keywords": _lore_keywords(title, [role] if role else []),
                     "content": note or role, "enabled": True})
        new_npc_titles.append(title)
    return new_npc_titles


def _apply_codex(game: dict[str, Any], state: dict[str, Any]) -> list[str]:
    """Локации и предметы мира из нарратива -> кодекс (авто-энциклопедия).

    НПС остаются в знаниях мира (lore); кодекс хранит места и вещи. Новые
    записи получают first_chapter активной главы. Возвращает новые заголовки.
    """
    new_titles: list[str] = []
    codex = game.setdefault("codex", [])
    if len(codex) >= 40:
        return new_titles
    chapters = game.get("chapters") or []
    active = chapters[-1]["id"] if chapters else ""
    known = {str(e.get("title", "")).lower() for e in codex}
    hero_inv = {str(i).lower() for i in (game.get("character") or {}).get("inventory", [])}
    for key, kind in (("locations", "location"), ("items", "item")):
        for raw in state.get(key) or []:
            title = str(raw).strip()[:60].rstrip(".,;")
            if not title or title.lower() in known or title.lower() in hero_inv:
                continue
            codex.append({"id": _ch_id(), "kind": kind, "title": title,
                          "text": "", "first_chapter": active, "source": "auto"})
            known.add(title.lower())
            new_titles.append(title)
            if len(codex) >= 40:
                return new_titles
    return new_titles


def _match_codex(codex: list[dict] | None, recent_text: str, limit: int = 6) -> list[dict]:
    """Подобрать записи кодекса по вхождению заголовка в последние события."""
    low = recent_text.lower()
    out: list[dict] = []
    for e in codex or []:
        if len(out) >= limit:
            break
        if e.get("title", "").lower() in low:
            out.append(e)
    return out


def _now() -> str:
    import datetime
    return datetime.datetime.now().isoformat(timespec="seconds")


def _public_state(game: dict[str, Any], scene_en: str = "", ctx: dict | None = None,
                   new_lore: list[str] | None = None) -> dict[str, Any]:
    return {
        "character": game["character"], "quests": game.get("quests", []),
        "xp": game.get("xp", 0), "scene_en": scene_en,
        "ctx": ctx or _ctx_usage(game), "lore": game.get("lore", []), "new_lore": new_lore or [],
    }


_BG_TASKS: set = set()


def _bg(coro) -> None:
    """Запустить фоновую задачу, удерживая ссылку (иначе GC её съест)."""
    task = asyncio.create_task(coro)
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)


def _ctx_usage(game: dict[str, Any]) -> dict[str, int]:
    """Оценка заполнения контекста LLM (токены грубо ~3 символа)."""
    hist = _history(game)
    used = sum(estimate_tokens(m["content"]) for m in hist)
    return {"used": used, "max": config.llm_max_context}


async def _npc_portrait(game_id: str, npc_name: str) -> None:
    """Фоновая генерация портрета НПС и прикрепление к записи знаний мира."""
    try:
        game = storage.load(game_id)
        entry = next((e for e in game.get("lore", []) if e["title"] == npc_name), None)
        if not entry or entry.get("portrait"):
            return
        prompt = await translate_scene(
            f"character portrait, {npc_name}: {entry.get('content', '')}")
        meta = await images.generate(game_id, f"fantasy portrait of a character, {prompt}",
                                     mode="npc")
        # генерация шла долго: сейв мог измениться параллельным ходом —
        # перечитываем и вписываем ТОЛЬКО портрет, не затирая чужие изменения
        fresh = storage.load(game_id)
        if not fresh:
            return
        target = next((e for e in fresh.get("lore", []) if e["title"] == npc_name), None)
        if not target or target.get("portrait"):
            return
        target["portrait"] = meta["file"]
        storage.save(fresh)
    except Exception:
        pass  # портрет — не критично


# ---------- кубики (ручной бросок) ----------
@app.post("/api/games/{game_id}/dice")
async def dice(game_id: str, req: DiceReq) -> dict[str, Any]:
    import re
    m = re.fullmatch(r"\s*(\d{1,3})d(4|6|8|10|12|20|100)([+-]\d{1,3})?\s*", req.expr)
    if not m:
        raise HTTPException(400, "формат: NdM+K, например 1d20+3")
    n, sides, mod = int(m[1]), int(m[2]), int(m[3] or 0)
    n = min(n, 20)
    rolls = [random.randint(1, sides) for _ in range(n)]
    return {"expr": req.expr.strip(), "rolls": rolls, "mod": mod,
            "total": sum(rolls) + mod}


# ---------- изображения ----------
@app.post("/api/games/{game_id}/image")
async def image(game_id: str, req: ImageReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if req.mode == "custom":
        prompt_en = await translate_scene(req.prompt)
    else:
        # берём последнюю сцену от экстрактора или просим перевести последний абзац мастера
        last_scene = ""
        if req.mode == "portrait" and game.get("character"):
            ch = game["character"]
            last_scene = (f"{ch.get('appearance', '')}, {ch.get('race')}, {ch.get('class')}, "
                          f"fantasy character portrait, {game['setting'].get('name', '')}")
        else:
            for m in reversed(game["messages"]):
                if m["role"] == "assistant":
                    last_scene = m["content"][-700:]
                    break
        prompt_en = await translate_scene(last_scene)
    try:
        meta = await images.generate(game_id, prompt_en, req.mode)
    except images.ImageGenError as exc:
        raise HTTPException(502, str(exc))  # сводка «ни одна ветка не нарисовала — …»
    # рисунок готовился минуты: перечитываем сейв и дописываем ТОЛЬКО картинку —
    # параллельные ходы/правки, случившиеся за это время, не затираем (правило #11);
    # партию за это время удалили — не воскрешаем её фантомной записью
    fresh = storage.load(game_id)
    if fresh is None:
        return {**meta, "deleted": True}
    fresh.setdefault("images", []).append(meta)
    storage.save(fresh)
    return {**meta, "achievements": _achv_public(await _check_achievements())}


@app.get("/api/games/{game_id}/images")
async def list_images(game_id: str) -> list[dict[str, Any]]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    return game.get("images", [])


# ---------- подсказки действий ----------
@app.post("/api/games/{game_id}/choices")
async def choices_hint(game_id: str) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    last = next((m["content"] for m in reversed(game["messages"]) if m["role"] == "assistant"), "")
    if not last:
        raise HTTPException(400, "мастер ещё ничего не рассказал")
    if game.get("master_mode") == "human":
        # партию ведёт человек: подсказываем, что может сделать ГЕРОЙ в ответ
        last = ("Сцену описал человек-мастер, герой должен отреагировать.\n" + last)
    ch = await generate_choices(last, game.get("mode", "classic"), game["setting"].get("name", ""))
    return {"choices": ch}


# ---------- перегенерация последнего ответа (сохраняет варианты-свайпы) ----------
@app.post("/api/games/{game_id}/regenerate")
async def regenerate(game_id: str) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(400, "в многопользовательской партии свайпы и перегенерации отключены")
    if not game["messages"]:
        raise HTTPException(400, "нечего перегенерировать")
    last = game["messages"][-1]
    if last["role"] == "assistant":
        # свайп: старый текст уйдёт в варианты, сгенерируется альтернатива
        if game.get("master_mode") == "human":
            return await master_turn(game_id, MasterTurnReq(scene=""), _swipe_mode=True)
        return await turn(game_id, TurnReq(action=""), _swipe_mode=True)
    while game["messages"] and game["messages"][-1]["role"] != "user":
        dropped = game["messages"].pop()
        _rollback_state(game, dropped)  # снять изменения состояния убираемых ответов
    if not game["messages"]:
        raise HTTPException(400, "нечего перегенерировать")
    if game.get("master_mode") == "human":
        raise HTTPException(400, "в этой партии отвечает герой — перегенерируется его реплика")
    # ход убираем тоже: turn() добавит его заново — иначе сообщение задвоится
    action_text = game["messages"].pop()["content"]
    return await turn(game_id, TurnReq(action=action_text))


def _last_user_text(game: dict[str, Any]) -> str:
    for m in reversed(game["messages"]):
        if m["role"] == "user":
            return m["content"]
    return ""


@app.post("/api/games/{game_id}/swipe/{n}")
async def swipe(game_id: str, n: int) -> dict[str, Any]:
    """Переключить последний ответ мастера на вариант n (0-based)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(400, "в многопользовательской партии свайпы отключены")
    if not game["messages"]:
        raise HTTPException(404, "партия не найдена")
    last = game["messages"][-1]
    swipes = last.get("swipes") or []
    if last["role"] != "assistant" or not swipes:
        raise HTTPException(400, "нет вариантов — сначала перегенерируйте ответ")
    if not (0 <= n < len(swipes)):
        raise HTTPException(404, f"вариант {n} из {len(swipes)} не существует")
    last["content"] = swipes[n]
    last["swipe_id"] = n
    storage.save(game)
    return {"swipe_id": n, "total": len(swipes), "content": last["content"]}


# ---------- правка листа персонажа ----------
@app.patch("/api/games/{game_id}/character")
async def patch_character(game_id: str, req: SheetPatchReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game or not game.get("character"):
        raise HTTPException(404, "партия или герой не найдены")
    char = game["character"]
    char["hp"] = max(0, min(char["max_hp"], char["hp"] + req.hp_delta))
    char["gold"] = max(0, char["gold"] + req.gold_delta)
    for item in req.inventory_remove:
        if item in char.get("inventory", []):
            char["inventory"].remove(item)
    for item in [str(i).strip()[:60] for i in req.inventory_add if str(i).strip()][:30]:
        if item not in char.get("inventory", []):
            char["inventory"].append(item)
    storage.save(game)
    return char


# ---------- экспорт истории в Markdown ----------
@app.get("/api/games/{game_id}/export")
async def export_story(game_id: str) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character") or {}
    lines = [
        f"# {game['title']}",
        f"*Сеттинг: {game['setting']['name']} · Режим: {MODES.get(game.get('mode', 'classic'), {}).get('name', '')} · {game.get('updated_at', '')}*",
        "",
        f"**Герой:** {char.get('name', '')}, {char.get('race', '')} {char.get('class', '')}",
        "",
        "---", "",
    ]
    for m in game["messages"]:
        if m["role"] == "user":
            author = m.get("who") or char.get("name", "Герой")   # в мультиплеере — кто ходил
            lines += [f"**▶ {author}:** {m['content']}", ""]
        elif m["role"] == "assistant":
            author = m.get("who") or "Мастер"   # в режиме «вы ведёте» — имя героя
            lines += [f"**📖 {author}:**", "", m["content"], ""]
        elif m["role"] == "companion":
            lines += [f"**✦ {m.get('name', 'Спутник')}:** {m['content']}", ""]
        elif m["role"] == "system_roll":
            lines += [f"> 🎲 {m['content']}", ""]
    md = "\n".join(lines)
    return StreamingResponse(
        iter([md.encode("utf-8")]),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=story_{game_id}.md"},
    )


def _story_markup_to_html(text: str) -> str:
    """Разметка мастера (жирный/курсив/списки/цитаты) -> безопасный HTML.

    Всё экранируется ДО преобразований — модельный текст не может внедрить
    разметку (XSS-инвариант распространён и на файлы экспорта).
    """
    t = html_esc.escape(text or "")
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t, flags=re.S)
    t = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<i>\1</i>", t)
    t = re.sub(r"^&gt;\s?(.*)$", r"<blockquote>\1</blockquote>", t, flags=re.M)
    t = re.sub(r"^[-•]\s+(.*)$", r"<li>\1</li>", t, flags=re.M)
    t = t.replace("\n", "<br>")
    return t


_BOOK_THEMES: dict[str, str] = {
    # светлая «кремовая» — изначальный вид книги
    "light": (
        "body{font:16px/1.7 Georgia,serif;max-width:760px;margin:32px auto;padding:0 16px;"
        "color:#222;background:#faf7f0}h1{color:#5a4520}.meta{color:#777;font-style:italic}"
        ".act{color:#3a5a40;font-weight:bold}.gm{margin:12px 0}blockquote{border-left:3px solid #b9a;"
        "margin:8px 0;padding:2px 12px;color:#555}li{margin-left:18px}"
        ".gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px}"
        ".gal img{width:100%;border-radius:6px;border:1px solid #ddd}hr{border:none;border-top:1px solid #ddd}"
    ),
    # тёмная — асфальт и золото, как игровой интерфейс
    "dark": (
        "body{font:16px/1.7 Georgia,serif;max-width:760px;margin:32px auto;padding:0 16px;"
        "color:#d8d4c8;background:#0d0f14}h1{color:#d4b06a}.meta{color:#8b8878;font-style:italic}"
        ".act{color:#7db56d;font-weight:bold}.gm{margin:12px 0}blockquote{border-left:3px solid #8a7343;"
        "margin:8px 0;padding:2px 12px;color:#8b8878}li{margin-left:18px}"
        ".gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px}"
        ".gal img{width:100%;border-radius:6px;border:1px solid #2a2f3d}hr{border:none;border-top:1px solid #2a2f3d}"
    ),
    # неоновая — чёрная бумага и изумрудно-розовые акценты
    "neon": (
        "body{font:16px/1.7 Georgia,serif;max-width:760px;margin:32px auto;padding:0 16px;"
        "color:#cfd6e4;background:#08090d}h1{color:#39e6a3;text-shadow:0 0 14px rgba(57,230,163,.45)}"
        ".meta{color:#6f7a91;font-style:italic}"
        ".act{color:#ff5c8a;font-weight:bold;text-shadow:0 0 8px rgba(255,92,138,.35)}"
        ".gm{margin:12px 0}blockquote{border-left:3px solid #39e6a3;"
        "margin:8px 0;padding:2px 12px;color:#6f7a91}li{margin-left:18px}"
        ".gal{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:10px}"
        ".gal img{width:100%;border-radius:6px;border:1px solid #1c2430}hr{border:none;border-top:1px solid #1c2430}"
    ),
}


@app.get("/api/games/{game_id}/export/html")
async def export_story_html(game_id: str, theme: str = "light") -> Response:
    """История партии одной самодостаточной HTML-книгой (иллюстрации внутри, data-URL).

    theme: light (кремовая) | dark (асфальт и золото) | neon (чёрная с неоном).
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if theme not in _BOOK_THEMES:
        theme = "light"
    char = game.get("character") or {}
    parts: list[str] = [
        "<!doctype html><html lang='ru'><head><meta charset='utf-8'>",
        f"<title>{html_esc.escape(game['title'])}</title>",
        f"<style>{_BOOK_THEMES[theme]}</style>",
        "</head><body>",
        f"<h1>{html_esc.escape(game['title'])}</h1>",
        f"<p class='meta'>Сеттинг: {html_esc.escape((game.get('setting') or {}).get('name', ''))} · "
        f"{MODES.get(game.get('mode', 'classic'), {}).get('name', '')} · {html_esc.escape(str(game.get('updated_at', '')))}</p>",
        f"<p><b>Герой:</b> {html_esc.escape(str(char.get('name', '')))}, "
        f"{html_esc.escape(str(char.get('race', '')))} {html_esc.escape(str(char.get('class', '')))}</p><hr>",
    ]
    for m in game.get("messages", []):
        role, content = m.get("role"), m.get("content") or ""
        if role == "user":
            author = m.get("who") or char.get("name", "Герой")
            parts.append(f"<p class='act'>{html_esc.escape(author)}: {html_esc.escape(content)}</p>")
        elif role == "assistant":
            author = m.get("who") or ""   # режим «вы ведёте»: имя героя над репликой
            head = f"<p><b>{html_esc.escape(author)}:</b></p>" if author else ""
            parts.append(f"<div class='gm'>{head}{_story_markup_to_html(content)}</div>")
        elif role == "companion":
            parts.append(f"<p><i>{html_esc.escape(m.get('name', 'Спутник'))}:</i> "
                         f"{html_esc.escape(content)}</p>")
        elif role == "system_roll":
            parts.append(f"<blockquote>{html_esc.escape(content)}</blockquote>")
    imgs = game.get("images") or []
    if imgs:
        parts.append("<hr><h2>Иллюстрации</h2><div class='gal'>")
        # кап на суммарный размер вшитых картинок: книга длинной партии не
        # раздувает память сервера и сам файл до сотен мегабайт
        budget = 150 * 1024 * 1024
        for im in imgs:
            f = config.saves_dir / game_id / "images" / (im.get("file") or "")
            if not f.is_file():
                continue
            raw = f.read_bytes()
            if len(raw) > budget:
                parts.append(f"<p class='meta'>(остальные иллюстрации не вшиты: "
                             f"книга превысила бы разумный размер)</p>")
                break
            budget -= len(raw)
            b64 = base64.b64encode(raw).decode()
            title = html_esc.escape((im.get("prompt") or "")[:200])
            parts.append(f"<img src='data:image/png;base64,{b64}' alt='{title}' title='{title}'>")
        parts.append("</div>")
    parts.append("</body></html>")
    return Response(content="\n".join(parts).encode("utf-8"), media_type="text/html; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=story_{game_id}.html"})


# ---------- история версий партии (бэкапы) ----------
@app.get("/api/games/{game_id}/backups")
async def get_backups(game_id: str) -> dict[str, Any]:
    """Список сохранённых версий партии (свежие сверху)."""
    if not storage.load(game_id):
        raise HTTPException(404, "партия не найдена")
    return {"backups": storage.list_backups(game_id)}


@app.post("/api/games/{game_id}/backups/{fname}/restore")
async def restore_backup(game_id: str, fname: str) -> dict[str, Any]:
    """Восстановить версию; текущее состояние само становится бэкапом (откат отката возможен)."""
    if not storage.load(game_id):
        raise HTTPException(404, "партия не найдена")
    if not storage.restore_backup(game_id, fname):
        raise HTTPException(404, "нет такой версии")
    return {"ok": True}


class LoreReq(BaseModel):
    lore: list[dict[str, Any]]


class NoteReq(BaseModel):
    text: str = ""


class MsgPatchReq(BaseModel):
    content: str


class SamplerReq(BaseModel):
    temperature: float | None = None
    top_p: float | None = None


@app.put("/api/games/{game_id}/sampler")
async def put_sampler(game_id: str, req: SamplerReq) -> dict[str, Any]:
    """Тон мастера для конкретной партии (температура / top_p)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    s = game.get("sampler") or {}
    if req.temperature is not None:
        s["temperature"] = min(1.6, max(0.1, req.temperature))
    if req.top_p is not None:
        s["top_p"] = min(1.0, max(0.1, req.top_p))
    game["sampler"] = s
    storage.save(game)
    return s


# ---------- Продолжить (нарратив обрезался) ----------
@app.post("/api/games/{game_id}/continue")
async def continue_turn(game_id: str) -> StreamingResponse:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(400, "в многопользовательской партии продолжение отключено")
    if game.get("master_mode") == "human":
        raise HTTPException(400, "в этой партии говорит герой — попросите его иначе через новую сцену или перегенерируйте ответ")
    if not game["messages"] or game["messages"][-1]["role"] != "assistant":
        raise HTTPException(400, "продолжать можно только ответ мастера")

    async def stream() -> AsyncIterator[str]:
        try:
            base_len = len(game["messages"])  # для влива правок, сделанных во время продолжения
            await maybe_summarize(game)
            history = _history(game)  # заканчивается сообщением мастера
            parts: list[str] = []
            budget = max(200, LENGTH_TOKENS.get(game.get("length", "normal"), 650) // 2)
            async for chunk in llm.chat_stream(history, max_tokens=budget):
                parts.append(chunk)
                yield _sse("token", {"text": chunk})
            continuation = "".join(parts).strip()
            if continuation:
                # ПЕРЕД мутациями вливаем правки игрока, сделанные за время стрима:
                # продолжение дописывается в СВЕЖУЮ версию последней реплики (срез
                # сообщений из /turn здесь неприменим — новое сообщение не создаётся,
                # а срез по base_len затирал бы только что дописанный текст)
                fresh = storage.load(game_id)
                if fresh:
                    fchar = fresh.get("character") or {}
                    for key in ("inventory", "stat_points", "level", "max_hp", "equipment", "pending_loot"):
                        if key in fchar:
                            game["character"][key] = fchar[key]
                    game["quests"] = fresh.get("quests") or game["quests"]
                    if fresh.get("authors_note") is not None:
                        game["authors_note"] = fresh["authors_note"]
                    for key in ("companion", "favorite", "status", "taboos", "memory_prompt", "chapter_size"):
                        if key in fresh:
                            game[key] = fresh[key]
                    if isinstance(fresh.get("lore"), list):
                        known = {str(e.get("title", "")).lower() for e in fresh["lore"] if isinstance(e, dict)}
                        game["lore"] = list(fresh["lore"]) + [e for e in game.get("lore", [])
                                                             if str(e.get("title", "")).lower() not in known]
                    fmsgs = fresh.get("messages") or []
                    if fmsgs and fmsgs[-1].get("role") == "assistant":
                        # правки игрока выше + его же правка последней реплики — к ней и допишем
                        game["messages"] = fmsgs
                    # последнюю реплику удалили/заменили за время стрима: остаёмся на своей
                last = game["messages"][-1]
                last["content"] = (last["content"].rstrip() + "\n\n" + continuation)
                state = await extract_state(continuation)
                char = game["character"]
                if game.get("mode", "classic") != "novel":
                    char["hp"] = max(0, min(char["max_hp"], char["hp"] + _int(state.get("hp_change", 0))))
                char["gold"] = max(0, char["gold"] + _int(state.get("gold_change", 0)))
                # находки продолжения — туда же, куда обычного хода: в pending
                pending = char.setdefault("pending_loot", [])
                for item in state.get("inventory_add", []):
                    s = str(item).strip()[:60]
                    if s and s not in char.get("inventory", []) and s not in pending \
                            and len(pending) < 10:
                        pending.append(s)
                died = False
                if game.get("mode", "classic") != "novel":
                    # продолжение тоже приносит опыт и может поднять уровень
                    game["xp"] = game.get("xp", 0) + _int(state.get("xp_award", 0))
                    new_level = _level_for_xp(game["xp"])
                    old_level = int(char.get("level") or 1)
                    died = char["hp"] <= 0     # смерть фиксируем ДО хила уровня
                    if new_level > old_level:
                        gained = new_level - old_level
                        char["level"] = new_level
                        char["max_hp"] = min(60, int(char["max_hp"]) + 3 * gained)
                        if not died:            # мёртвого хил уровня не поднимает (как в ходе)
                            char["hp"] = min(char["max_hp"], int(char["hp"]) + 3 * gained)
                        char["stat_points"] = int(char.get("stat_points") or 0) + gained
                        yield _sse("levelup", {"level": new_level})
                storage.save(game)
                yield _sse("state", _public_state(game))
                if died:
                    yield _sse("death", {"name": char.get("name", "Герой")})
            else:
                storage.save(game)
                yield _sse("state", _public_state(game))
            yield _sse("done", {"continued": True})
        except LLMError as exc:
            yield _sse("error", {"detail": str(exc)})
        except Exception as exc:   # после заголовков HTTP ошибку отдаём только событием
            yield _sse("error", {"detail": f"сбой продолжения: {exc}"})
        except Exception as exc:   # после заголовков HTTP ошибку отдаём только событием
            yield _sse("error", {"detail": f"сбой продолжения: {exc}"})

    return StreamingResponse(stream(), media_type="text/event-stream")


# ---------- Мастер-ход: партию ведёт человек, ИИ отыгрывает героя ----------
class MasterTurnReq(BaseModel):
    scene: str = ""


@app.post("/api/games/{game_id}/master-turn")
async def master_turn(game_id: str, req: MasterTurnReq, _swipe_mode: bool = False) -> StreamingResponse:
    """Ход игрока-мастера: сцена человека -> реакция ИИ-героя -> состояние.

    Роли не меняются, переворачивается их смысл: сцена — user с who=Мастер,
    реплика героя — assistant с who=имя героя (свайпы/регенерация работают).
    _swipe_mode (из /regenerate): сцена уже в истории — только новая реплика.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("master_mode") != "human":
        raise HTTPException(400, "эту партию ведёт нейросеть — обычный ход в поле действия")
    if game.get("mp"):
        raise HTTPException(400, "в мультиплеере мастер-ход пока недоступен")
    if not game.get("character"):
        raise HTTPException(400, "сначала создайте героя — им будет играть ИИ")
    scene = req.scene.strip()
    old_swipes: list[str] | None = None
    if _swipe_mode:
        if not game["messages"] or game["messages"][-1].get("role") != "assistant":
            raise HTTPException(400, "нечего перегенерировать")
        # пролог до первого мастера-хода перегенерировать нечем — нет сцены
        if not any(x.get("role") == "user" and x.get("who") == "Мастер"
                   for x in game["messages"][:-1]):
            raise HTTPException(400, "нечего перегенерировать")
        old = game["messages"].pop()
        _rollback_state(game, old)
        old_swipes = old.get("swipes") or [old["content"]]
    elif not scene:
        raise HTTPException(400, "пустая сцена")
    base_len = len(game["messages"])  # для влива правок, сделанных во время генерации

    def _merge_fresh(g: dict[str, Any]) -> None:
        """Влить прямые правки игрока (находки/квесты/заметка/лор), сделанные,
        пока герой думал — ход их не затирает (паттерн одиночного /turn).
        В swipe-режиме состояние с диска не вливаем: его откатил _rollback_state,
        иначе регенерации реплики фармили бы находки/снаряжение/квесты."""
        fresh = storage.load(game_id)
        if not fresh:
            return
        if not _swipe_mode:
            fchar = fresh.get("character") or {}
            for key in ("inventory", "stat_points", "level", "max_hp", "equipment", "pending_loot"):
                if key in fchar:
                    g["character"][key] = fchar[key]
            g["quests"] = fresh.get("quests") or g["quests"]
        if fresh.get("authors_note") is not None:
            g["authors_note"] = fresh["authors_note"]
        for key in ("companion", "favorite", "status"):
            if key in fresh:
                g[key] = fresh[key]
        for key in ("taboos", "memory_prompt", "chapter_size"):
            if key in fresh:
                g[key] = fresh[key]
        if isinstance(fresh.get("lore"), list):
            known = {str(e.get("title", "")).lower() for e in fresh["lore"] if isinstance(e, dict)}
            g["lore"] = list(fresh["lore"]) + [e for e in g.get("lore", [])
                                               if str(e.get("title", "")).lower() not in known]
        g["messages"] = _merge_messages(fresh, base_len, g["messages"], old_swipes)

    async def stream() -> AsyncIterator[str]:
        try:
            if not _swipe_mode:
                yield _sse("phase", {"phase": "master"})
                game["messages"].append({"role": "user", "content": scene[:4000],
                                         "ts": _now(), "who": "Мастер"})
            # герой отвечает на происходящее: свежая история целиком — он
            # помнит контекст лучше, чем по четырём последним сообщениям
            yield _sse("phase", {"phase": "hero"})
            recent = "\n".join(f"{('Мастер' if x.get('who') == 'Мастер' else x.get('who') or 'Герой') if x.get('role') in ('user', 'assistant') else 'История'}: {x['content'][:400]}"
                               for x in game["messages"][-12:])
            action = await pc_reply(game["character"], recent,
                                    game.get("authors_note", ""))
            if not action:
                # модель промолчала: сцену оставляем (правки не теряем), герой
                # «замер» — можно перегенерировать
                _merge_fresh(game)
                storage.save(game)
                yield _sse("error", {"detail": "герой не ответил — попробуйте ещё раз или переформулируйте сцену"})
                yield _sse("done", {"messages": len(game["messages"])})
                return
            hero_name = game["character"].get("name", "Герой")
            if old_swipes is not None:
                swipes = old_swipes + [action]
                new_msg = {"role": "assistant", "content": action, "ts": _now(),
                           "who": hero_name, "swipes": swipes, "swipe_id": len(swipes) - 1}
            else:
                new_msg = {"role": "assistant", "content": action, "ts": _now(),
                           "who": hero_name}
            game["messages"].append(new_msg)
            yield _sse("hero", {"name": hero_name, "action": action})

            # спутник героя отыгрывает свой ход (если есть) — как в обычном ходу
            companion = game.get("companion")
            if companion and not _swipe_mode:
                yield _sse("phase", {"phase": "companion"})
                comp_recent = "\n".join(m["content"][:400] for m in game["messages"][-4:])
                comp_act = await companion_action(comp_recent, companion)
                if comp_act:
                    game["messages"].append({"role": "companion", "content": comp_act,
                                             "ts": _now(), "name": companion["name"]})
                    yield _sse("companion", {"name": companion["name"], "action": comp_act})

            # состояние из сцены и действия героя (находки/урон/квесты)
            yield _sse("phase", {"phase": "settle"})
            scene_text = scene
            if _swipe_mode:
                # сцена уже в истории — берём последний ход мастера-человека
                scene_text = next((x["content"] for x in reversed(game["messages"])
                                   if x.get("role") == "user" and x.get("who") == "Мастер"), "")
            state = await extract_state(scene_text + "\n" + action)
            _merge_fresh(game)
            new_msg["state_before"] = _state_snapshot(game)
            died, leveled_to = _apply_state_changes(game, state)
            new_npc_titles = _apply_npc_lore(game, state)
            _apply_codex(game, state)
            ctx = _ctx_usage(game)
            _maybe_new_chapter(game, action)
            storage.save(game)
            if new_npc_titles and config.auto_npc_portraits:
                _bg(_npc_portrait(game_id, new_npc_titles[0]))
            yield _sse("state", _public_state(game, scene_en=state.get("scene_en", ""),
                                              ctx=ctx, new_lore=new_npc_titles))
            if leveled_to:
                yield _sse("levelup", {"level": leveled_to})
            if died:
                yield _sse("death", {"name": hero_name})
            for d in await _check_achievements():
                yield _sse("achievement", {"id": d["id"], "title": d["title"], "desc": d["desc"]})
            yield _sse("done", {"messages": len(game["messages"])})
        except LLMError as exc:
            yield _sse("error", {"detail": str(exc)})
        except Exception as exc:  # noqa: BLE001
            yield _sse("error", {"detail": f"непредвиденная ошибка: {exc}"})

    return StreamingResponse(stream(), media_type="text/event-stream")


# ---------- Правка / удаление / откат ----------
def _get_msg(game: dict[str, Any], idx: int) -> dict[str, Any]:
    if not (0 <= idx < len(game["messages"])):
        raise HTTPException(404, "сообщение не найдено")
    return game["messages"][idx]


@app.patch("/api/games/{game_id}/messages/{idx}")
async def edit_message(game_id: str, idx: int, req: MsgPatchReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    m = _get_msg(game, idx)
    new_content = req.content.strip()[:20000]
    if not new_content:
        raise HTTPException(400, "сообщение не может быть пустым")
    if new_content != m["content"]:
        m["content"] = new_content
        m["edited"] = True
        storage.save(game)
    return m


@app.delete("/api/games/{game_id}/messages/{idx}")
async def delete_message(game_id: str, idx: int) -> dict[str, bool]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    _get_msg(game, idx)
    game["messages"].pop(idx)
    # границы глав и томов ссылаются на индексы сообщений — сдвигаем вместе с
    # историей, иначе глава начнёт считать мастер-реплики с чужого места
    for ch in game.get("chapters") or []:
        if ch.get("start", 0) > idx:
            ch["start"] = ch["start"] - 1
    for vol in game.get("volumes") or []:
        rng = vol.get("turns") or [0, 0]
        vol["turns"] = [max(0, t - 1) if t > idx else t for t in rng[:2]]
    storage.save(game)
    return {"ok": True}


@app.post("/api/games/{game_id}/rewind/{idx}")
async def rewind_to(game_id: str, idx: int) -> dict[str, Any]:
    """Откат: удалить всё ПОСЛЕ сообщения idx (само остаётся)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    _get_msg(game, idx)
    dropped = game["messages"][idx + 1:]
    game["messages"] = game["messages"][:idx + 1]
    # вернуть состояние (xp/лист/квесты) к моменту до эффектов первого
    # отброшенного ответа мастера — реплей событий не начислит их повторно
    for m in dropped:
        if m.get("role") == "assistant" and m.get("state_before"):
            _rollback_state(game, m)
            break
    storage.save(game)
    return {"messages": len(game["messages"])}


@app.post("/api/games/{game_id}/rewind-chapter/{chapter_id}")
async def rewind_chapter(game_id: str, chapter_id: str) -> dict[str, Any]:
    """Откат к началу главы: ходы и их последствия после начала главы отменяются.

    Сейв бэкапится механикой storage.save (как у rewind); состояние возвращается
    по state_before первого отбрасываемого ответа мастера. В мультиплеере
    откатывать может только ведущий.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        host = next((p for p in game["mp"].get("players", []) if p.get("is_host")), None)
        if not host:
            raise HTTPException(403, "откатывать главу может только ведущий")
    chapters = _ensure_chapters(game)
    idx = next((i for i, c in enumerate(chapters) if c["id"] == chapter_id), None)
    if idx is None:
        raise HTTPException(404, "глава не найдена")
    start = chapters[idx]["start"]
    dropped = game["messages"][start:]
    game["messages"] = game["messages"][:start]
    for m in dropped:
        if m.get("role") == "assistant" and m.get("state_before"):
            _rollback_state(game, m)
            break
    # сама глава исчезает вместе со своими ходами: предыдущая становится активной
    game["chapters"] = chapters[:idx]
    storage.save(game)
    return {"messages": len(game["messages"]), "chapters": len(game["chapters"])}


class MemoryReq(BaseModel):
    memory_prompt: str = ""


@app.put("/api/games/{game_id}/memory")
async def put_memory(game_id: str, req: MemoryReq) -> dict[str, Any]:
    """Указание «что обязательно сохранить» для сжатия летописи."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["memory_prompt"] = req.memory_prompt.strip()[:600]
    storage.save(game)
    return {"memory_prompt": game["memory_prompt"]}


@app.post("/api/games/{game_id}/memory/volume")
async def create_volume(game_id: str) -> dict[str, Any]:
    """Ручной том памяти: сжать неархивированное сейчас, с текущими указаниями."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    fresh = [m for m in game["messages"] if not m.get("archived")]
    if len(fresh) <= CHRONICLE_KEEP:
        raise HTTPException(400, "свежих событий ещё мало — сжимать нечего")

    def _who(m: dict) -> str:
        if m["role"] == "user":
            return "Герой"
        if m["role"] == "assistant":
            return "Мастер"
        if m["role"] == "companion":
            return m.get("name") or "Спутник"
        return "Кости"

    from_idx = len(game["messages"]) - len(fresh)
    to_archive = fresh[:-CHRONICLE_KEEP]
    chunk = "\n".join(f"{_who(m)}: {m['content'][:400]}" for m in to_archive)[:6000]
    new_chronicle = await summarize_chunk(game.get("chronicle", ""), chunk,
                                          game.get("memory_prompt", ""))
    if not new_chronicle:
        raise HTTPException(502, "летописец не ответил — том не создан, сообщения не архивированы; попробуйте ещё раз")
    game["chronicle"] = new_chronicle
    for m in to_archive:
        m["archived"] = True
    volume = {"id": _ch_id(), "ts": _now_ts(),
              "turns": [from_idx, from_idx + len(to_archive) - 1],
              "prompt": game.get("memory_prompt", "")}
    game.setdefault("volumes", []).append(volume)
    storage.save(game)
    return {"volume": volume, "archived": len(to_archive)}


# ---------- Знания мира (лорбук) ----------
@app.put("/api/games/{game_id}/lore")
async def put_lore(game_id: str, req: LoreReq) -> list[dict[str, Any]]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    clean = []
    for e in req.lore[:50]:
        title = str(e.get("title", "")).strip()[:80]
        extra = [str(k).strip() for k in e.get("keywords", []) if str(k).strip()][:8]
        portrait = str(e.get("portrait") or "")[:200]
        # портрет — имя серверной картинки; строки с кавычками/разметкой не принимаем
        # (значение попадает в src атрибута — инъекции отсекаются на входе)
        if not _IMAGE_NAME_RE.fullmatch(portrait):
            portrait = ""
        clean.append({
            "title": title,
            "keywords": _lore_keywords(title, extra),
            "content": str(e.get("content", "")).strip()[:1200],
            "enabled": bool(e.get("enabled", True)),
            "pinned": bool(e.get("pinned", False)),
            # портрет авто-НПС переживает правку лорбука (иначе картинки осиротеют)
            "portrait": portrait,
        })
    game["lore"] = [e for e in clean if e["title"] and e["content"]]
    storage.save(game)
    return game["lore"]


# ---------- Кодекс мира (локации и предметы) ----------
class CodexReq(BaseModel):
    kind: str = "location"
    title: str = ""
    text: str = ""


def _clean_codex_entry(e: dict, source: str) -> dict | None:
    """Валидация записи кодекса; None — если данные не годятся."""
    kind = str(e.get("kind", "")).strip()
    if kind not in ("location", "item", "npc"):
        return None
    title = str(e.get("title", "")).strip()[:60]
    if not title:
        return None
    return {"id": e.get("id") or _ch_id(), "kind": kind, "title": title,
            "text": str(e.get("text", "")).strip()[:600],
            "first_chapter": e.get("first_chapter", ""), "source": source}


@app.post("/api/games/{game_id}/codex")
async def post_codex(game_id: str, req: CodexReq) -> dict[str, Any]:
    """Ручная запись кодекса (то, что игрок считает нужным помнить о мире)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    entry = _clean_codex_entry({"kind": req.kind, "title": req.title, "text": req.text}, "manual")
    if not entry:
        raise HTTPException(400, "kind должен быть location/item/npc, заголовок не пуст")
    codex = game.setdefault("codex", [])
    if len(codex) >= 60:
        raise HTTPException(400, "в кодексе уже 60 записей")
    codex.append(entry)
    storage.save(game)
    return entry


@app.put("/api/games/{game_id}/codex/{entry_id}")
async def put_codex(game_id: str, entry_id: str, req: CodexReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    entry = next((e for e in game.get("codex", []) if e["id"] == entry_id), None)
    if not entry:
        raise HTTPException(404, "запись не найдена")
    clean = _clean_codex_entry({**entry, "kind": req.kind, "title": req.title,
                                "text": req.text}, entry.get("source", "manual"))
    if not clean:
        raise HTTPException(400, "kind должен быть location/item/npc, заголовок не пуст")
    entry.update(clean)
    storage.save(game)
    return entry


@app.delete("/api/games/{game_id}/codex/{entry_id}")
async def delete_codex(game_id: str, entry_id: str) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["codex"] = [e for e in game.get("codex", []) if e["id"] != entry_id]
    storage.save(game)
    return {"ok": True}


# ---------- Стоп-темы (чего мастер не вплетает в сюжет) ----------
class TaboosReq(BaseModel):
    taboos: list[dict] = []


def _clean_taboos(raw: list) -> list[dict[str, Any]]:
    """Нормализация групп стоп-тем: клэмпы и отсев пустых."""
    clean = []
    for grp in (raw or [])[:6]:
        if not isinstance(grp, dict):
            continue
        title = str(grp.get("title", "")).strip()[:40]
        items = [str(i).strip()[:60] for i in grp.get("items", []) if str(i).strip()][:20]
        if title and items:
            clean.append({"id": grp.get("id") or _ch_id(), "title": title, "items": items})
    return clean


@app.put("/api/games/{game_id}/taboos")
async def put_taboos(game_id: str, req: TaboosReq) -> list[dict[str, Any]]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["taboos"] = _clean_taboos(req.taboos)
    storage.save(game)
    return game["taboos"]


# служебные слова роли: в ключи не идут (слишком частые, вызывают ложные подсветки)
_ROLE_STOPWORDS = {"старшая", "старший", "старший", "младший", "младшая", "главный", "главная",
                   "местный", "местная", "первый", "первый", "последний"}


def _split_npc_title(name: str) -> tuple[str, str]:
    """«Лариса, старшая инженер» -> («Лариса», «старшая инженер»)."""
    for sep in (" — ", " - ", ",", " · "):
        if sep in name:
            title, role = name.split(sep, 1)
            title, role = title.strip(), role.strip()
            if title and role:
                return title[:40], role[:60]
    return name, ""


def _lore_keywords(title: str, extra: list[str], limit: int = 10) -> list[str]:
    """Ключевые слова записи: заголовок целиком, его слова по одному и доп. слова.

    «Лариса, старшая инженер» -> ["лариса, старшая инженер", "лариса", "инженер"]
    Короткие (<3 симв.) и служебные слова отсеиваются.
    """
    out: list[str] = []

    def norm(w: str) -> str:
        return w.strip().strip(".,;:!?()«»\"'").lower()

    def meaningful(w: str) -> bool:
        """Слово может быть ключом: не короткое и не служебное."""
        return len(w) >= 3 and w not in _ROLE_STOPWORDS

    def add(w: str) -> None:
        # ключом может быть только слово или фраза из «значимых» слов:
        # иначе «Я и ОН» подсвечивал бы «и он» в любом тексте
        if all(meaningful(p) for p in w.split(" ")) and w not in out and len(out) < limit:
            out.append(w)

    for phrase in [title, *extra]:
        if not phrase:
            continue
        words = [norm(w) for w in phrase.replace(",", " ").split()]
        words = [w for w in words if w]
        if not words:
            continue
        # фраза целиком — только если это одно слово (составная роль вроде
        # «старшая инженер» остаётся в ключах ниже, как пара слов)
        if len(words) == 1:
            add(words[0])
        for w in words:
            add(w)
        for a, b in zip(words, words[1:]):
            add(a + " " + b)
    return out


# ---------- прокачка / квесты / инвентарь ----------
@app.post("/api/games/{game_id}/spend-stat")
async def spend_stat(game_id: str, req: SpendStatReq) -> dict[str, Any]:
    """Потратить очко характеристики, полученное за уровень."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character")
    if not char:
        raise HTTPException(400, "сначала создайте героя")
    from .gm import STAT_KEYS
    if req.stat not in STAT_KEYS:
        raise HTTPException(400, "неизвестная характеристика")
    points = int(char.get("stat_points") or 0)
    if points < 1:
        raise HTTPException(400, "нет свободных очков — они даются за новые уровни")
    cur = int(char["stats"].get(req.stat, 10))
    if cur >= 20:
        raise HTTPException(400, "характеристика уже на максимуме (20)")
    char["stat_points"] = points - 1
    char["stats"][req.stat] = cur + 1
    storage.save(game)
    return char


@app.put("/api/games/{game_id}/quests")
async def put_quests(game_id: str, req: QuestsReq) -> list[dict[str, Any]]:
    """Заменить список квестов (правка/добавление/статусы из UI)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    clean = []
    for q in req.quests[:30]:
        title = str(q.get("title", "")).strip()[:80]
        if not title:
            continue
        status = q.get("status") if q.get("status") in ("active", "done", "failed") else "active"
        clean.append({"title": title, "status": status,
                      "note": str(q.get("note", "")).strip()[:200]})
    game["quests"] = clean
    storage.save(game)
    return clean


@app.put("/api/games/{game_id}/inventory")
async def put_inventory(game_id: str, req: InventoryReq) -> dict[str, Any]:
    """Заменить инвентарь героя (редактор из UI)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character")
    if not char:
        raise HTTPException(400, "сначала создайте героя")
    items: list[str] = []
    for it in req.items[:30]:
        s = str(it).strip()[:60]
        if s and s not in items:
            items.append(s)
    char["inventory"] = items
    storage.save(game)
    return {"items": items}


class EquipmentSlotReq(BaseModel):
    name: str = ""
    stat: str = ""
    mod: int = 0


class EquipmentReq(BaseModel):
    inventory: list[str] = []
    slots: list[EquipmentSlotReq] = []


@app.put("/api/games/{game_id}/equipment")
async def put_equipment(game_id: str, req: EquipmentReq) -> dict[str, Any]:
    """Атомарно заменить склад и снаряжение героя (одним запросом — без гонки).

    Занятых ячеек не больше открытых (3 + уровень, кап 6); mod клэмпится ±3.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character")
    if not char:
        raise HTTPException(400, "сначала создайте героя")

    items: list[str] = []
    for it in req.inventory[:30]:
        s = str(it).strip()[:60]
        if s and s not in items:
            items.append(s)

    from .gm import STAT_KEYS as _SK
    slots: list[dict[str, Any]] = []
    for s in req.slots[:6]:
        name = str(s.name).strip()[:60]
        if not name:
            continue
        stat = str(s.stat).strip()
        if stat not in _SK:
            raise HTTPException(400, f"неизвестная характеристика: {stat or '—'}")
        slots.append({"name": name, "stat": stat, "mod": max(-3, min(3, int(s.mod or 0)))})

    if len(slots) > _equip_slots(int(char.get("level", 1) or 1)):
        raise HTTPException(400, f"открыто ячеек: {_equip_slots(int(char.get('level', 1) or 1))} — больше нельзя")
    # вместимость склада НЕ проверяем: старые сейвы и ручной редактор могли
    # собрать больше; кап действует только на взятие новых находок (loot/resolve),
    # иначе «Снять» при полном складе навсегда окирпичивает сетку
    char["inventory"] = items
    char["equipment"] = slots
    storage.save(game)
    return {"inventory": items, "equipment": slots}


# ---------- Заметка мастеру ----------
@app.put("/api/games/{game_id}/note")
async def put_note(game_id: str, req: NoteReq) -> dict[str, str]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["authors_note"] = req.text[:500]
    storage.save(game)
    return {"ok": "saved"}


# ---------- избранное и статус партии ----------
@app.put("/api/games/{game_id}/favorite")
async def put_favorite(game_id: str, req: FavoriteReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["favorite"] = bool(req.favorite)
    storage.save(game)
    return {"favorite": game["favorite"]}


@app.put("/api/games/{game_id}/finish")
async def put_finish(game_id: str, req: FinishReq) -> dict[str, Any]:
    """Пометить партию завершённой (или вернуть в игру) — как в StoryForge."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    game["status"] = "finished" if req.finished else "active"
    storage.save(game)
    fresh = await _check_achievements() if req.finished else []
    return {"status": game["status"], "achievements": _achv_public(fresh)}


# ---------- генератор находок ----------
@app.post("/api/games/{game_id}/loot")
async def gen_loot(game_id: str, req: LootReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    try:
        return await generate_loot(game["setting"].get("name", ""), req.hint.strip()[:300])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"генератор находок не ответил: {exc}")


class LootResolveReq(BaseModel):
    take: list[str] = []
    drop: list[str] = []


@app.post("/api/games/{game_id}/loot/resolve")
async def loot_resolve(game_id: str, req: LootResolveReq) -> dict[str, Any]:
    """Разобрать находки: take — взять в инвентарь (по вместимости), drop — бросить.

    Нехватка места не роняет запрос: влезающее берётся, невлезающее остаётся
    в находках и перечисляется в skipped. Не упомянутое остаётся как было.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    char = game.get("character")
    if not char:
        raise HTTPException(400, "сначала создайте героя")
    pending = char.get("pending_loot") or []
    inv = char.get("inventory", [])
    take = {str(s).strip()[:60] for s in req.take[:10]}
    drop = {str(s).strip()[:60] for s in req.drop[:10]}
    skipped: list[str] = []
    stay: list[str] = []
    for name in pending:
        if name in take:
            if len(inv) < _inventory_cap(char) and name not in inv:
                inv.append(name)
            elif name in inv:
                continue  # уже лежит на складе — просто убираем из находок
            else:
                skipped.append(name)
                stay.append(name)
        elif name in drop:
            continue  # бросили — исчезает
        else:
            stay.append(name)
    char["pending_loot"] = stay
    char["inventory"] = inv
    storage.save(game)
    return {"inventory": inv, "pending_loot": stay, "skipped": skipped}


# ---------- достижения ----------
def _achv_public(fresh: list[dict]) -> list[dict[str, str]]:
    return [{"id": d["id"], "title": d["title"], "desc": d["desc"]} for d in fresh]


async def _check_achievements() -> list[dict]:
    """Пересчитать статистику по сейвам и открыть достигнутое. Возвращает новое.

    gather_stats читает и парсит все сейвы (мегабайты у длинных партий) —
    уводим из event loop, чтобы токены активных SSE-ходов не замирали."""
    def _recalc() -> list[dict]:
        unlocked = storage.load_unlocked()
        fresh = evaluate_achievements(storage.gather_stats(), unlocked)
        if fresh:
            for d in fresh:
                unlocked[d["id"]] = _now()
            storage.save_unlocked(unlocked)
        return fresh
    return await asyncio.to_thread(_recalc)


@app.get("/api/achievements")
async def achievements_screen() -> dict[str, Any]:
    unlocked = storage.load_unlocked()
    stats = storage.gather_stats()
    items = [{**{k: d[k] for k in ("id", "title", "desc", "icon", "metric", "goal")},
              "unlocked": unlocked.get(d["id"]),
              "progress": min(stats.get(d["metric"], 0), d["goal"])} for d in ACHIEVEMENTS]
    return {"achievements": items, "stats": stats}


# ---------- спутник героя (нейро-игрок в партии) ----------
@app.put("/api/games/{game_id}/companion")
async def put_companion(game_id: str, req: CompanionReq) -> dict[str, Any]:
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if req.companion is None:
        # не pop, а None: удаление переживёт fresh-merge идущего хода
        game["companion"] = None
    else:
        name = str(req.companion.get("name", "")).strip()[:40]
        if len(name) < 2:
            raise HTTPException(400, "у спутника нужно имя (от 2 символов)")
        game["companion"] = {
            "name": name,
            "appearance": str(req.companion.get("appearance", "")).strip()[:400],
            "personality": str(req.companion.get("personality", "")).strip()[:400],
        }
    storage.save(game)
    return {"companion": game.get("companion")}


# ---------- сетевой мультиплеер: раунды, приглашения, вещание ----------
# Механика StoryForge: хост поднимает партию у себя, друзья заходят по ссылке-
# приглашению, свободные роли может дополнять спутник (нейро-игрок). Ход —
# раундами: каждый игрок присылает действие, когда все готовы (или хост жмёт
# «начать») — мастер рассказывает одну сцену на всех.
#
# Модель доверия: сервер локальный, без аккаунтов. Участник = знание секрета
# приглашения; играть имеет смысл только в доверенной сети или личном туннеле.

MP_MAX_PLAYERS = 5          # ведущий + 4 гостя
_MP_SUBS: dict[str, dict] = {}    # game_id -> {asyncio.Queue: player_id} (SSE-подписки)
_MP_LOCKS: dict[str, asyncio.Lock] = {}
_MP_RUNNING: set[str] = set()     # game_id, на которых прямо сейчас идёт рассказ


def _mp_publish(game_id: str, event: str, data: Any) -> None:
    """Разослать событие всем подписчикам партии (хост и гости)."""
    for q in list(_MP_SUBS.get(game_id, {})):
        q.put_nowait((event, data))


def _mp_player(mp: dict[str, Any], secret: str) -> dict[str, Any] | None:
    """Участник по личному секрету (из приглашения выдают один раз)."""
    if not secret:
        return None
    return next((p for p in mp.get("players", []) if p.get("secret") == secret), None)


def _mp_active_players(game: dict[str, Any]) -> list[dict[str, Any]]:
    """Участники-люди, чьи действия ждём в раунде: все, у кого есть герой.

    ИИ-игроки (ai: true) не ждутся — их действия мастер-цикл генерирует сам
    в момент решения раунда.
    """
    out = []
    for p in (game.get("mp") or {}).get("players", []):
        if p.get("ai"):
            continue
        if p.get("is_host"):
            if game.get("character"):
                out.append(p)
        elif p.get("hero"):
            out.append(p)
    return out


def _mp_waiting_names(game: dict[str, Any]) -> list[str]:
    pending_ids = {a["player_id"] for a in (game.get("mp") or {}).get("pending", [])}
    names = []
    for p in _mp_active_players(game):
        if p["player_id"] not in pending_ids:
            names.append(p.get("name") or "игрок")
    return names


def _mp_roster_public(game: dict[str, Any]) -> list[dict[str, Any]]:
    """Состав партии для интерфейса: без секретов, с готовностью и присутствием."""
    mp = game.get("mp") or {}
    pending_ids = {a["player_id"] for a in mp.get("pending", [])}
    connected = set(_MP_SUBS.get(game.get("id", ""), {}).values())
    out = []
    for p in mp.get("players", []):
        hero = p.get("hero") or (game.get("character") if p.get("is_host") else None) or {}
        out.append({
            "player_id": p["player_id"],
            "name": p.get("name", ""),
            "is_host": bool(p.get("is_host")),
            "ai": bool(p.get("ai")),
            "hero": hero.get("name", ""),
            # ИИ готов всегда: его действие мастер-цикл генерит сам при решении раунда
            "ready": bool(p.get("ai")) or p["player_id"] in pending_ids,
            "connected": p["player_id"] in connected,
        })
    return out


def _mp_creds(player: dict[str, Any]) -> dict[str, str]:
    """Выдача новичку: личный секрет показывается один раз, хранится у клиента."""
    return {"player_id": player["player_id"], "secret": player["secret"], "name": player.get("name", "")}


def _lan_ip() -> str:
    """IPv4 этого компьютера в локальной сети (для ссылки-приглашения)."""
    try:
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def _mp_invite_urls(token: str) -> list[str]:
    return [f"http://{_lan_ip()}:{config.port}/join/{token}",
            f"http://127.0.0.1:{config.port}/join/{token}"]


class MpJoinReq(BaseModel):
    name: str = ""


class MpActionReq(BaseModel):
    secret: str
    action: str


class MpCharacterReq(BaseModel):
    secret: str
    character: dict[str, Any] | None = None
    answers: str = ""


class MpSecretReq(BaseModel):
    secret: str


@app.post("/api/games/{game_id}/mp/enable")
async def mp_enable(game_id: str) -> dict[str, Any]:
    """Включить мультиплеер в партии. Вызвавший становится ведущим (хостом)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    if game.get("mp"):
        raise HTTPException(409, "мультиплеер уже включён — ссылка у ведущего")
    if game.get("master_mode") == "human":
        raise HTTPException(400, "мультиплеер пока не совмещается с режимом «вы ведёте»")
    if not game.get("character"):
        raise HTTPException(400, "сначала создайте героя — ведущий тоже играет")
    host = {"player_id": uuid.uuid4().hex[:8], "secret": uuid.uuid4().hex[:16],
            "name": game["character"].get("name", "Ведущий"), "is_host": True,
            "hero": None, "joined_at": _now()}
    token = uuid.uuid4().hex[:12]
    game["mp"] = {"invite_token": token, "players": [host], "round": 0, "pending": []}
    storage.save(game)
    return {"invite_token": token, "player": _mp_creds(host), "urls": _mp_invite_urls(token)}


@app.get("/api/mp/join/{invite_token}")
async def mp_join_info(invite_token: str) -> dict[str, Any]:
    """Карточка партии по ссылке-приглашению (до собственно входа)."""
    game = await asyncio.to_thread(storage.load_by_invite, invite_token)
    if not game:
        raise HTTPException(404, "приглашение недействительно")
    mp = game["mp"]
    return {"game_id": game["id"], "title": game["title"],
            "setting": game["setting"].get("name", ""), "mode": game.get("mode", "classic"),
            "players": len(mp.get("players", [])), "max_players": MP_MAX_PLAYERS}


@app.post("/api/mp/join/{invite_token}")
async def mp_join(invite_token: str, req: MpJoinReq) -> dict[str, Any]:
    """Занять место в партии по приглашению. Возвращает личные креды."""
    game = await asyncio.to_thread(storage.load_by_invite, invite_token)
    if not game:
        raise HTTPException(404, "приглашение недействительно")
    if game["id"] in _MP_RUNNING:
        raise HTTPException(409, "раунд рассказывается — войдите через несколько секунд")
    mp = game["mp"]
    if len(mp.get("players", [])) >= MP_MAX_PLAYERS:
        raise HTTPException(409, "в партии нет свободных мест")
    name = req.name.strip()[:30] or f"Игрок {len(mp['players']) + 1}"
    player = {"player_id": uuid.uuid4().hex[:8], "secret": uuid.uuid4().hex[:16],
              "name": name, "is_host": False, "hero": None, "joined_at": _now()}
    mp["players"].append(player)
    storage.save(game)
    _mp_publish(game["id"], "roster", {"roster": _mp_roster_public(game)})
    return {"game_id": game["id"], "player": _mp_creds(player)}


@app.post("/api/games/{game_id}/mp/character")
async def mp_character(game_id: str, req: MpCharacterReq) -> dict[str, Any]:
    """Герой гостя: тот же генератор, что у ведущего, но лист живёт в его сиде."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    if game_id in _MP_RUNNING:
        raise HTTPException(409, "раунд рассказывается — герой сохранится, когда рассказ закончится; попробуйте через несколько секунд")
    player = _mp_player(mp, req.secret)
    if not player:
        raise HTTPException(403, "нет такого участника — проверьте приглашение")
    if req.character:
        try:
            char = _norm_hero_sheet(req.character)
        except (TypeError, ValueError, AttributeError):
            raise HTTPException(400, "некорректный лист героя: характеристики должны быть числами")
    else:
        char = await generate_character(req.answers, game["setting"])
        # генерация шла долго: перечитываем сейв и меняем ТОЛЬКО героя гостя
        game = storage.load(game_id) or game
        mp = game.get("mp") or mp
        player = _mp_player(mp, req.secret) or player
    player["hero"] = char
    storage.save(game)
    _mp_publish(game["id"], "roster", {"roster": _mp_roster_public(game)})
    return char


@app.get("/api/games/{game_id}/mp/state")
async def mp_state(game_id: str, request: Request, secret: str = "") -> dict[str, Any]:
    """Состояние раунда для опроса (запасной путь, если SSE недоступен)."""
    secret = request.headers.get("x-mp-secret") or secret   # заголовок не оседает в логах, в отличие от query
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, secret)
    if not player:
        raise HTTPException(403, "нет такого участника")
    return {"roster": _mp_roster_public(game), "round": mp.get("round", 0),
            "narrating": game_id in _MP_RUNNING, "waiting_for": _mp_waiting_names(game),
            # ссылка строится на стороне сервера: у хоста в браузере может быть 127.0.0.1
            "urls": _mp_invite_urls(mp.get("invite_token", "")) if player.get("is_host") else []}


@app.post("/api/games/{game_id}/mp/action")
async def mp_action(game_id: str, req: MpActionReq) -> dict[str, Any]:
    """Действие игрока в текущем раунде. Повторная отправка заменяет прежнее.
    Когда все активные игроки прислали действия — раунд решается сразу."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player:
        raise HTTPException(403, "нет такого участника")
    if game_id in _MP_RUNNING:
        raise HTTPException(409, "мастер рассказывает — дождитесь конца сцены")
    action = req.action.strip()
    if not action:
        raise HTTPException(400, "пустое действие")
    if not player.get("hero") and not player.get("is_host"):
        raise HTTPException(400, "сначала создайте героя")
    mp["pending"] = [a for a in mp.get("pending", []) if a["player_id"] != player["player_id"]]
    mp["pending"].append({"player_id": player["player_id"], "action": action[:1000],
                          "ts": _now()})
    storage.save(game)
    _mp_publish(game_id, "roster", {"roster": _mp_roster_public(game)})
    waiting = _mp_waiting_names(game)
    if not waiting:
        res = await _mp_resolve_round(game_id)
        return {"ok": bool(res.get("ok")), "resolved": True,
                "detail": res.get("detail", ""), "waiting_for": []}
    return {"ok": True, "resolved": False, "waiting_for": waiting}


@app.post("/api/games/{game_id}/mp/start")
async def mp_start(game_id: str, req: MpSecretReq) -> dict[str, Any]:
    """Ведущий решает раунд, не дожидаясь всех (кто не успел — пропускает ход)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player or not player.get("is_host"):
        raise HTTPException(403, "начать раунд может только ведущий")
    res = await _mp_resolve_round(game_id)
    return {"ok": bool(res.get("ok")), "resolved": True, "detail": res.get("detail", "")}


@app.post("/api/games/{game_id}/mp/leave")
async def mp_leave(game_id: str, req: MpSecretReq) -> dict[str, Any]:
    """Гость покидает партию; его сид и герой исчезают, история остаётся."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player:
        raise HTTPException(403, "нет такого участника")
    if player.get("is_host"):
        raise HTTPException(400, "ведущий не уходит — мультиплеер можно только выключить с сервером")
    mp["players"] = [p for p in mp["players"] if p["player_id"] != player["player_id"]]
    mp["pending"] = [a for a in mp.get("pending", []) if a["player_id"] != player["player_id"]]
    storage.save(game)
    _mp_publish(game_id, "roster", {"roster": _mp_roster_public(game)})
    return {"ok": True}


class MpAiReq(BaseModel):
    secret: str
    hint: str = ""


@app.post("/api/games/{game_id}/mp/ai")
async def mp_add_ai(game_id: str, req: MpAiReq) -> dict[str, Any]:
    """ИИ-игрок в свободном слоте: герой генерируется сразу, ходит сам в раундах.

    Только ведущий. hint — вольное описание героя для генератора.
    """
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player or not player.get("is_host"):
        raise HTTPException(403, "добавлять ИИ-игроков может только ведущий")
    if game_id in _MP_RUNNING:
        raise HTTPException(409, "мастер рассказывает — дождитесь конца сцены")
    if len(mp.get("players", [])) >= MP_MAX_PLAYERS:
        raise HTTPException(409, "в партии нет свободных мест")
    try:
        hero = await generate_character(req.hint.strip()[:500], game["setting"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(502, f"генератор героя не ответил: {exc}")
    # генерация шла долго: перечитываем сейв и добавляем игрока в свежий состав
    fresh = storage.load(game_id) or game
    mp = fresh.get("mp") or mp
    if len(mp.get("players", [])) >= MP_MAX_PLAYERS:
        raise HTTPException(409, "в партии нет свободных мест")
    ai = {"player_id": uuid.uuid4().hex[:8], "secret": "",
          "name": hero.get("name", "ИИ-игрок"), "is_host": False, "ai": True,
          "hero": hero, "joined_at": _now()}
    mp.setdefault("players", []).append(ai)
    fresh["mp"] = mp
    storage.save(fresh)
    _mp_publish(game_id, "roster", {"roster": _mp_roster_public(fresh)})
    return {"player_id": ai["player_id"], "name": ai["name"], "ai": True,
            "hero": hero.get("name", "")}


class MpRemoveAiReq(BaseModel):
    secret: str
    player_id: str


@app.post("/api/games/{game_id}/mp/remove-ai")
async def mp_remove_ai(game_id: str, req: MpRemoveAiReq) -> dict[str, Any]:
    """Убрать ИИ-игрока из состава (только ведущий; людей удалять нельзя)."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, req.secret)
    if not player or not player.get("is_host"):
        raise HTTPException(403, "убирать ИИ-игроков может только ведущий")
    if game_id in _MP_RUNNING:
        raise HTTPException(409, "мастер рассказывает — дождитесь конца сцены")
    target = next((p for p in mp.get("players", []) if p["player_id"] == req.player_id), None)
    if not target or not target.get("ai"):
        raise HTTPException(400, "это не ИИ-игрок")
    mp["players"] = [p for p in mp["players"] if p["player_id"] != req.player_id]
    mp["pending"] = [a for a in mp.get("pending", []) if a["player_id"] != req.player_id]
    storage.save(game)
    _mp_publish(game_id, "roster", {"roster": _mp_roster_public(game)})
    return {"ok": True}


@app.get("/api/games/{game_id}/mp/events")
async def mp_events(game_id: str, request: Request, secret: str = "") -> StreamingResponse:
    """Живой поток партии для всех участников: раунды, рассказ мастера, состав."""
    secret = request.headers.get("x-mp-secret") or secret   # секрет в заголовке — не в access-логах
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    mp = game.get("mp")
    if not mp:
        raise HTTPException(400, "это не многопользовательская партия")
    player = _mp_player(mp, secret)
    if not player:
        raise HTTPException(403, "нет такого участника")
    q: asyncio.Queue = asyncio.Queue()
    _MP_SUBS.setdefault(game_id, {})[q] = player["player_id"]

    async def stream() -> AsyncIterator[str]:
        try:
            cur = storage.load(game_id)
            yield _sse("hello", {"round": (cur.get("mp") or {}).get("round", 0),
                                 "roster": _mp_roster_public(cur or game)})
            while True:
                try:
                    event, data = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield _sse(event, data)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"  # держим соединение живым
        finally:
            _MP_SUBS.get(game_id, {}).pop(q, None)
            cur = storage.load(game_id)
            if cur:
                _mp_publish(game_id, "roster", {"roster": _mp_roster_public(cur)})

    return StreamingResponse(stream(), media_type="text/event-stream")


async def _mp_resolve_round(game_id: str) -> dict[str, Any]:
    """Решить раунд: действия всех игроков -> одна сцена мастера -> вещание."""
    lock = _MP_LOCKS.setdefault(game_id, asyncio.Lock())
    async with lock:
        if game_id in _MP_RUNNING:
            return {"ok": False, "detail": "рассказ уже идёт"}
        game = storage.load(game_id)
        mp = (game or {}).get("mp") or {}
        if not game or not mp.get("pending"):
            return {"ok": False, "detail": "нет собранных действий"}
        _MP_RUNNING.add(game_id)
        try:
            mode = game.get("mode", "classic")
            base_len = len(game["messages"])  # для влива правок, сделанных во время рассказа
            _mp_publish(game_id, "phase", {"phase": "memory"})
            await maybe_summarize(game)

            # действия в порядке сидов (кто раньше занял место — тем раньше ход)
            by_id = {p["player_id"]: p for p in mp.get("players", [])}
            order = [pid for pid in by_id if pid in {a["player_id"] for a in mp["pending"]}]
            combined: list[str] = []
            for pid in order:
                act = next(a for a in mp["pending"] if a["player_id"] == pid)
                p = by_id[pid]
                who = (p.get("hero") or (game.get("character") if p.get("is_host") else None) or {}).get("name") \
                    or p.get("name") or "Игрок"
                game["messages"].append({"role": "user", "content": act["action"],
                                         "ts": _now(), "who": who})
                combined.append(f"{who} — {act['action']}")

            # ИИ-игроки решают, что делают их герои (люди уже походили);
            # сбой модели — пустое действие, герой просто пережидает этот раунд
            ai_players = [p for p in mp.get("players", []) if p.get("ai") and p.get("hero")]
            if ai_players:
                _mp_publish(game_id, "phase", {"phase": "ai_players"})
                recent = "\n".join(m["content"][:400] for m in game["messages"][-4:])
                for p in ai_players:
                    act = await ai_player_action(recent, p["hero"])
                    if act:
                        game["messages"].append({"role": "user", "content": act,
                                                 "ts": _now(), "who": p["hero"].get("name", p.get("name", "ИИ"))})
                        combined.append(f"{p['hero'].get('name', p.get('name', 'ИИ'))} — {act}")
            history = _history(game)

            if mode != "novel":
                # судья один на раунд: действия соседей обычно влияют на один исход
                _mp_publish(game_id, "phase", {"phase": "judge"})
                decision = await decide_check(history, " / ".join(combined))
                if decision.get("needs_check"):
                    char = game["character"]
                    stat = decision["stat"]
                    mod = modifier(char["stats"][stat]) + _equip_bonus(char, stat)
                    r = _roll_d20(mod)
                    success = r["total"] >= decision["dc"]
                    roll_info = {"stat": STAT_RU[stat], "stat_key": stat, "mod": mod,
                                 "dc": decision["dc"], "die": r["die"], "total": r["total"],
                                 "success": success, "reason": decision.get("reason", "")}
                    roll_text = (f"[БРОСОК: {STAT_RU[stat]}, сложность {decision['dc']}. "
                                 f"На кубике {r['die']} {'+' if mod >= 0 else ''}{mod} = {r['total']} — "
                                 f"{'УСПЕХ' if success else 'ПРОВАЛ'}]")
                    game["messages"].append({"role": "system_roll", "content": roll_text,
                                             "ts": _now(), "roll": roll_info})
                    _mp_publish(game_id, "roll", roll_info)
                    history.append({"role": "user", "content": f"Действия раунда: {' / '.join(combined)}\n{roll_text}"})

            companion = game.get("companion")
            if companion:
                _mp_publish(game_id, "phase", {"phase": "companion"})
                recent = "\n".join(m["content"][:400] for m in game["messages"][-4:])
                act = await companion_action(recent, companion)
                if act:
                    game["messages"].append({"role": "companion", "content": act,
                                             "ts": _now(), "name": companion["name"]})
                    _mp_publish(game_id, "companion", {"name": companion["name"], "action": act})
                    history.append({"role": "user",
                                    "content": f"[Спутник {companion['name']}]: {act}"})

            _mp_publish(game_id, "phase", {"phase": "narrate"})
            parts: list[str] = []
            sampler = game.get("sampler") or {}
            budget = LENGTH_TOKENS.get(game.get("length", "normal"), 650)
            async for chunk in llm.chat_stream(history, max_tokens=budget,
                                               temperature=sampler.get("temperature"),
                                               top_p=sampler.get("top_p")):
                parts.append(chunk)
                _mp_publish(game_id, "token", {"text": chunk})
            narrative = "".join(parts).strip()
            if not narrative:
                raise LLMError("мастер не ответил")

            new_msg = {"role": "assistant", "content": narrative, "ts": _now()}
            # рассказ шёл долго: влить правки, сделанные участниками в это время
            fresh = storage.load(game_id)
            if fresh:
                fchar = fresh.get("character") or {}
                for key in ("inventory", "stat_points", "level", "max_hp", "equipment", "pending_loot"):
                    if key in fchar:
                        game["character"][key] = fchar[key]
                game["quests"] = fresh.get("quests") or game["quests"]
                if fresh.get("authors_note") is not None:
                    game["authors_note"] = fresh["authors_note"]
                for key in ("companion", "favorite", "status"):
                    if key in fresh:
                        game[key] = fresh[key]
                # правки стоп-тем/памяти, сделанные во время генерации, не затираем
                for key in ("taboos", "memory_prompt", "chapter_size"):
                    if key in fresh:
                        game[key] = fresh[key]
                # состав мог измениться (вход/уход/герой гостя): берём свежий,
                # но потреблённые действия и номер раунда оставляем свои
                fresh_mp = fresh.get("mp") or {}
                if fresh_mp:
                    mp["players"] = fresh_mp.get("players", mp["players"])
                    mp["invite_token"] = fresh_mp.get("invite_token", mp.get("invite_token"))
                # правки знаний мира: правки участников важнее, новых НПС не теряем
                if isinstance(fresh.get("lore"), list):
                    known = {str(e.get("title", "")).lower() for e in fresh["lore"] if isinstance(e, dict)}
                    game["lore"] = list(fresh["lore"]) + [e for e in game.get("lore", [])
                                                         if str(e.get("title", "")).lower() not in known]
                game["messages"] = _merge_messages(fresh, base_len, game["messages"])
            game["messages"].append(new_msg)
            new_msg["state_before"] = _state_snapshot(game)

            _mp_publish(game_id, "phase", {"phase": "settle"})
            state = await extract_state(narrative)
            died, leveled_to = _apply_state_changes(game, state)
            new_npc_titles = _apply_npc_lore(game, state)
            _apply_codex(game, state)
            ctx = _ctx_usage(game)
            choices = (await generate_choices(narrative, mode, game["setting"].get("name", ""))
                       if mode == "novel" else [])
            _maybe_new_chapter(game, narrative)
            # settle раунда тоже долгий: правки/откаты сообщений и свежий состав
            # за это окно вливаем последним шагом (квесты/лист не трогаем — их
            # только что переписал settle)
            fresh2 = storage.load(game_id)
            if fresh2:
                game["messages"] = _merge_messages(fresh2, base_len, game["messages"])
                if fresh2.get("authors_note") is not None:
                    game["authors_note"] = fresh2["authors_note"]
                for key in ("companion", "taboos", "memory_prompt", "chapter_size"):
                    if key in fresh2:
                        game[key] = fresh2[key]
                fmp = fresh2.get("mp") or {}
                if fmp:
                    mp["players"] = fmp.get("players", mp["players"])
            mp["pending"] = []
            mp["round"] = int(mp.get("round", 0)) + 1
            storage.save(game)
            if new_npc_titles and config.auto_npc_portraits:
                _bg(_npc_portrait(game_id, new_npc_titles[0]))
            _mp_publish(game_id, "state", _public_state(game, scene_en=state.get("scene_en", ""),
                                                        ctx=ctx, new_lore=new_npc_titles))
            if leveled_to:
                _mp_publish(game_id, "levelup", {"level": leveled_to})
            if choices:
                _mp_publish(game_id, "choices", {"choices": choices})
            if died:
                _mp_publish(game_id, "death", {"name": game["character"].get("name", "Герой")})
            for d in await _check_achievements():
                _mp_publish(game_id, "achievement",
                            {"id": d["id"], "title": d["title"], "desc": d["desc"]})
            _mp_publish(game_id, "done", {"messages": len(game["messages"])})
            return {"ok": True}
        except LLMError as exc:
            # рассказ не вышел: сообщаем всем, чтобы интерфейс не ждал вечно
            _mp_publish(game_id, "error", {"detail": str(exc)})
            return {"ok": False, "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            _mp_publish(game_id, "error", {"detail": f"непредвиденная ошибка: {exc}"})
            return {"ok": False, "detail": f"непредвиденная ошибка: {exc}"}
        finally:
            _MP_RUNNING.discard(game_id)


class ProviderReq(BaseModel):
    provider: str                       # local | external | hybrid
    base_url: str = ""
    model: str = ""
    api_key: str | None = None          # живёт только в памяти процесса
    hybrid_primary: str | None = None   # local | external (для hybrid)
    size: str | None = None             # только для картинок: "1024x1024"
    ext_kind: str | None = None         # openai | openrouter — диалект внешнего API


async def _apply_text_provider(req: ProviderReq) -> dict[str, Any]:
    """Применить режим мастера с проверкой и откатом (см. _apply_provider)."""
    return await _apply_provider(
        kind="text",
        provider=req.provider, base_url=req.base_url, model=req.model,
        api_key=req.api_key, hybrid_primary=req.hybrid_primary, ext_kind=req.ext_kind,
        setter=set_text_provider,
        health=lambda prov: llm.health_text(prov),
        rollback=set_text_provider,
        key_env=config.api_key_env)


async def _apply_image_provider(req: ProviderReq) -> dict[str, Any]:
    """Применить режим художника с проверкой и откатом (см. _apply_provider)."""
    if req.size is not None:
        import re as _re
        if not _re.fullmatch(r"\d{2,4}x\d{2,4}", req.size.strip()):
            raise HTTPException(400, "размер — в формате ШxВ цифрами, например 1024x1024")
    return await _apply_provider(
        kind="image",
        provider=req.provider, base_url=req.base_url, model=req.model,
        api_key=req.api_key, hybrid_primary=req.hybrid_primary, size=req.size,
        ext_kind=req.ext_kind,
        setter=set_image_provider,
        health=images.health_image,
        rollback=set_image_provider,
        key_env=config.image_ext_key_env)


async def _apply_provider(kind: str, provider: str, base_url: str, model: str,
                          api_key: str | None, hybrid_primary: str | None,
                          setter, health, rollback, key_env: str,
                          size: str | None = None, ext_kind: str | None = None) -> dict[str, Any]:
    """Общий сценарий безопасного применения режима (local | external | hybrid).

    Сначала настраиваем, затем проверяем каждую используемую ветку; если
    внешняя ветка не отвечает — откат к прежнему режиму, чтобы игра не осталась
    без мастера/художника. Проверка картинок у внешнего API — только
    доступность (генерация платная); локальная ветка не проверяется
    (KoboldCpp проверяется кнопкой «Проверить сервер»).
    """
    provider = provider if provider in ("local", "external", "hybrid") else "local"
    prev = dict(llm_provider=config.llm_provider, hybrid_text_primary=config.hybrid_text_primary,
                external_base_url=config.external_base_url, external_model=config.external_model,
                external_kind=config.external_kind,
                image_provider=config.image_provider, hybrid_image_primary=config.hybrid_image_primary,
                image_ext_base_url=config.image_ext_base_url, image_ext_model=config.image_ext_model,
                image_ext_size=config.image_ext_size, image_ext_kind=config.image_ext_kind)
    prev_key = os.environ.get(key_env)

    needs_external = False
    if provider in ("external", "hybrid"):
        effective_base = base_url.rstrip("/") or (config.external_base_url if kind == "text" else config.image_ext_base_url)
        effective_model = model or (config.external_model if kind == "text" else config.image_ext_model)
        if not effective_base or not effective_model:
            what = "внешнего API" if provider == "external" else "смешанного режима (внешняя ветка)"
            raise HTTPException(400, f"для {what} нужны Base URL и модель")
        # ключ из env не должен уезжать на новый адрес без явного повтора:
        # иначе смена base_url «без ключа» молча шлёт старый ключ чужому хосту
        prev_base = (prev["external_base_url"] if kind == "text" else prev["image_ext_base_url"]) or ""
        if (not api_key and os.environ.get(key_env)
                and effective_base and effective_base != prev_base.rstrip("/")):
            raise HTTPException(400, "адрес внешнего API сменился, а ключ не введён: старый ключ "
                                     "на новый адрес не отправляется — введите ключ заново")
        needs_external = True

    if size is not None:
        setter(provider, base_url=base_url, model=model, api_key=api_key,
               hybrid_primary=hybrid_primary, size=size, kind=ext_kind)
    else:
        setter(provider, base_url=base_url, model=model, api_key=api_key,
               hybrid_primary=hybrid_primary, kind=ext_kind)
    await llm.reset_external()

    report: dict[str, Any] = {"provider": provider, "chain": provider_chain(kind), "applied": True}
    if needs_external:
        ext_health = await health("external")
        report["external"] = ext_health
        if not ext_health.get("ok"):
            # откат: прежние значения КОНКРЕТНОЙ ветки и ключа — параллельно
            # применённые настройки другой ветки не затираем
            own = ("llm_provider", "hybrid_text_primary", "external_base_url",
                   "external_model", "external_kind") if kind == "text" else \
                  ("image_provider", "hybrid_image_primary", "image_ext_base_url",
                   "image_ext_model", "image_ext_size", "image_ext_kind")
            for key, value in prev.items():
                if key in own:
                    setattr(config, key, value)
            if api_key:
                if prev_key is None:
                    os.environ.pop(key_env, None)
                else:
                    os.environ[key_env] = prev_key
            await llm.reset_external()
            report["applied"] = False
            report["provider"] = config.llm_provider if kind == "text" else config.image_provider
            report["chain"] = provider_chain(kind)
            report["error"] = "внешняя ветка не прошла проверку: " + _friendly_api_error(ext_health.get("error", ""))
    if report["applied"]:
        save_config(config)  # ключи в файл не попадают: их там просто нет
        try:
            sync = await _sync_engine_load()  # внешняя ветка -> лишние модели выгрузить, вернулись -> грузить
            if sync == "deferred":
                report["engine"] = ("движок ещё догружает модели: сменой ветки займется "
                                    "фоновая сверка в течение пары минут")
        except Exception:
            pass  # управление моделями движка — лучшее усилие, режим это не ломает
    return report


@app.put("/api/settings/llm")
async def put_llm_provider(req: ProviderReq) -> dict[str, Any]:
    """Режим мастера: локально / внешний API / смешанный (с фолбэком)."""
    return await _apply_text_provider(req)


@app.put("/api/settings/image")
async def put_image_provider(req: ProviderReq) -> dict[str, Any]:
    """Режим художника: локально / внешний API / смешанный (с фолбэком)."""
    return await _apply_image_provider(req)


@app.get("/api/external/models")
async def get_external_models(kind: str = "text") -> dict[str, Any]:
    """Каталог моделей внешнего API (GET /models) для выпадающего списка в настройках.

    У OpenRouter каталог публичен и без ключа; у OpenAI требует ключ.
    Для художника (kind=image) у OpenRouter оставляем только модели,
    умеющие генерировать картинки (output_modalities содержит "image").
    """
    if kind == "image":
        base, key_env, ext_kind = config.image_ext_base_url, config.image_ext_key_env, config.image_ext_kind
    else:
        base, key_env, ext_kind = config.external_base_url, config.api_key_env, config.external_kind
    if not base:
        raise HTTPException(400, "сначала укажите Base URL внешнего API и примените режим")
    headers: dict[str, str] = {}
    key = os.environ.get(key_env, "")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    headers.update(attribution_headers(ext_kind))
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(20.0), headers=headers) as http:
            resp = await http.get(f"{base}/models")
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            hint = ("этот провайдер отдаёт каталог моделей только с ключом: "
                    "введите корректный ключ в поле ниже и нажмите «Применить» — "
                    "после этого список откроется (или впишите модель вручную)")
            raise HTTPException(502, f"ключ не принят ({exc.response.status_code}): {hint}")
        raise HTTPException(502, f"каталог моделей недоступен: {_short_err(exc)}")
    except Exception as exc:
        raise HTTPException(502, f"каталог моделей недоступен: {_short_err(exc)}")
    models: list[dict[str, Any]] = []
    for m in (data.get("data") or [])[:300]:
        mid = m.get("id")
        if not mid:
            continue
        modalities = m.get("architecture", {}).get("output_modalities") if isinstance(m.get("architecture"), dict) else None
        can_image = bool(modalities) and "image" in modalities
        if kind == "image" and ext_kind == "openrouter" and modalities and not can_image:
            continue  # у OpenRouter один каталог на всё: художнику — только image-модели
        models.append({"id": mid, "name": m.get("name") or "", "image": can_image})
    return {"ok": True, "kind": kind, "models": models}


def _short_err(exc: Exception) -> str:
    return (str(exc) or type(exc).__name__).replace("\n", " ")[:160]


def _friendly_api_error(err: str) -> str:
    """Человеческое пояснение вместо сырой ошибки httpx."""
    low = (err or "").lower()
    if "401" in low or "403" in low or "unauthorized" in low or "forbidden" in low:
        return "API отклонил ключ (401/403) — проверьте ключ и доступ к модели"
    if "404" in low:
        return "API не нашёл модель или адрес (404) — проверьте Base URL и имя модели"
    if "429" in low:
        return "Превышен лимит запросов (429) — попробуйте позже"
    if "timeout" in low or "timed out" in low:
        return "API не ответил вовремя — проверьте адрес и сеть"
    if "connect" in low or "getaddrinfo" in low or "name or service" in low or "ssl" in low:
        return "Не удалось подключиться — проверьте Base URL и доступ в сеть"
    if "refused" in low:
        return "Сервер недоступен — KoboldCpp не запущен? (start_game.bat)"
    return (err or "нет ответа")[:160]


@app.post("/api/diag/llm")
async def diag_llm() -> dict[str, Any]:
    """Живая проверка мастера: пробный запрос по всей цепочке, отчёт кто ответил."""
    import time as _time
    t0 = _time.time()
    chain = provider_chain("text")
    try:
        parts: list[str] = []
        async for tok in llm.chat_stream(
                [{"role": "user", "content": "Ответь одним словом: связь есть?"}],
                temperature=0.1, max_tokens=48):
            parts.append(tok)
            if sum(len(x) for x in parts) > 60:
                break
        reply = "".join(parts).strip() or "(пусто)"
        return {"ok": True, "chain": chain, "answered_by": llm.last_provider,
                "reply": reply[:80], "seconds": round(_time.time() - t0, 1)}
    except Exception as exc:
        return {"ok": False, "chain": chain, "error": str(exc)[:200],
                "seconds": round(_time.time() - t0, 1)}


@app.post("/api/diag/sd")
async def diag_sd() -> dict[str, Any]:
    """Проверка художника по каждой ветке цепочки.

    Локальная — рисует пробный фонарь (бесплатно) и даёт превью;
    внешняя — только доступность и ключ (генерация стоит денег).
    """
    import time as _time
    t0 = _time.time()
    chain = provider_chain("image")
    legs = [await images.health_image(prov) for prov in chain]
    ok = any(leg.get("ok") for leg in legs)
    out: dict[str, Any] = {"ok": ok, "chain": chain, "legs": legs,
                           "seconds": round(_time.time() - t0, 1)}
    local_leg = next((l for l in legs if l.get("provider") == "local" and l.get("preview")), None)
    if local_leg:
        out["preview"] = local_leg["preview"]
    return out


# ---------- статика ----------
_IMAGE_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\.(png|jpg|jpeg|webp)\Z", re.IGNORECASE)


@app.get("/images/{game_id}/{fname}")
async def serve_image(game_id: str, fname: str) -> FileResponse:
    # раздаём только серверные имена картинок: id партии — 12 hex, файл —
    # простой без путей; %5C-обход (обратный слэш в сегменте) отсекается маской
    if not storage._safe_id(game_id) or not _IMAGE_NAME_RE.fullmatch(fname):
        raise HTTPException(404)
    path = config.saves_dir / game_id / "images" / fname
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


# ---------- библиотека героев ----------
@app.get("/api/heroes")
async def heroes_list() -> list[dict[str, Any]]:
    """Листы героев для новых партий (saves/heroes/)."""
    return storage.list_heroes()


@app.post("/api/heroes")
async def heroes_add(req: HeroReq) -> dict[str, Any]:
    if not req.character.get("name"):
        raise HTTPException(400, "у героя должно быть имя")
    hero = storage.save_hero(req.character)
    return {**hero, "achievements": _achv_public(await _check_achievements())}


@app.delete("/api/heroes/{hero_id}")
async def heroes_delete(hero_id: str) -> dict[str, bool]:
    if not storage.delete_hero(hero_id):
        raise HTTPException(404, "герой не найден")
    return {"ok": True}


# ---------- карточки мира: импорт/экспорт JSON ----------
def _clean_card_lore(lore: Any) -> list[dict[str, Any]]:
    """Нормализовать лор карточки; мусор пропускает, а не падает.

    Понимает и распространённый формат лорбука: {"entries": {...}} — берёт значения.
    """
    if isinstance(lore, dict) and isinstance(lore.get("entries"), (list, dict)):
        entries = lore["entries"]
        lore = list(entries.values()) if isinstance(entries, dict) else entries
    if not isinstance(lore, list):
        return []
    clean = []
    for e in lore[:50]:
        if not isinstance(e, dict):
            continue
        title = str(e.get("title") or "").strip()[:80]
        kw = e.get("keywords")
        if not isinstance(kw, list):
            kw = [kw] if isinstance(kw, str) and kw.strip() else []
        extra = [str(k).strip() for k in kw if str(k).strip()][:8]
        content = str(e.get("content") or "").strip()[:1200]
        if title and content:
            clean.append({
                "title": title,
                "keywords": _lore_keywords(title, extra),
                "content": content,
                "enabled": bool(e.get("enabled", True)),
                "pinned": bool(e.get("pinned", False)),
            })
    return clean


@app.post("/api/import/card")
async def import_card(req: CardReq) -> dict[str, Any]:
    """Создать партию из карточки мира (JSON: title, description, mode?, lore?)."""
    card = req.card
    title = str(card.get("title") or "").strip()[:60]
    desc = str(card.get("description") or "").strip()[:2000]
    if not title or len(desc) < 10:
        raise HTTPException(400, "карточке нужны title и описание мира (от 10 символов)")
    lore_in = card.get("lore")
    st_worldbook = isinstance(lore_in, dict) and isinstance(lore_in.get("entries"), (list, dict))
    if not st_worldbook and lore_in is not None and not isinstance(lore_in, list):
        raise HTTPException(400, "lore должен быть списком записей {title, content, keywords?} "
                                 "или лорбуком во внешнем формате с полем entries")
    mode = card.get("mode") if card.get("mode") in ("classic", "novel", "hardcore") else "classic"
    game = storage.new_game(title, "custom", desc, mode)
    game["setting"]["name"] = title  # имя мира — из заголовка карточки, а не «Свой мир»
    game["lore"] = _clean_card_lore(card.get("lore"))
    game["taboos"] = _clean_taboos(card.get("taboos"))
    storage.save(game)
    return game


@app.get("/api/games/{game_id}/export/card")
async def export_card(game_id: str) -> Response:
    """Карточка мира партии (title/description/lore) для обмена и импорта."""
    game = storage.load(game_id)
    if not game:
        raise HTTPException(404, "партия не найдена")
    card = {
        "format": "skazitel-card-1",
        "title": game["setting"].get("name", game["title"]),
        "description": game["setting"].get("description", ""),
        "mode": game.get("mode", "classic"),
        "lore": _clean_card_lore(game.get("lore")),
        "taboos": _clean_taboos(game.get("taboos")),
    }
    from fastapi.responses import JSONResponse
    fname = _safe_filename(card["title"])
    try:
        fname.encode("latin-1")  # HTTP-заголовки — только latin-1
        cd = f'attachment; filename="card-{fname}.json"'
    except UnicodeEncodeError:
        from urllib.parse import quote
        cd = f"attachment; filename=card.json; filename*=UTF-8''card-{quote(fname)}.json"
    return JSONResponse(card, headers={"Content-Disposition": cd})


def _safe_filename(name: str) -> str:
    import re
    return re.sub(r'[<>:"/\\|?*\s]+', "-", name).strip("-")[:40] or "world"


@app.get("/join/{invite_token}")
async def join_page(invite_token: str) -> FileResponse:
    """Ссылка-приглашение отдаёт тот же SPA — он сам покажет экран входа."""
    return FileResponse("app/static/index.html")


app.mount("/", StaticFiles(directory="app/static", html=True), name="static")
