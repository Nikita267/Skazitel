"""Настройки приложения и провайдеров LLM/картинок: режимы, флаги,
health-check с откатом, диагностика веток, каталог внешних моделей."""
from __future__ import annotations

import os
import re
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from . import images
from .config import APP_VERSION, config, save_config
from .llmlog import llm_log
from .engine import _sync_engine_load
from .llm import (LLMError, attribution_headers, cap_cut, llm, provider_chain,
                  set_image_provider, set_text_provider)
from .usage import usage
router = APIRouter()


class SettingsReq(BaseModel):
    image_style: str | None = None
    image_width: int | None = None
    image_height: int | None = None
    llm_temperature: float | None = None
    # расход внешней ветки (app/usage.py): цены — в одной валюте, как у сервиса
    external_price_in: float | None = None      # входные токены мастера, за 1 млн
    external_price_out: float | None = None     # выходные токены мастера, за 1 млн
    image_ext_price: float | None = None        # картинка внешнего художника, за штуку
    external_daily_limit: float | None = None   # общий потолок на день; 0 — лимита нет


# ---------- игры ----------
@router.get("/api/settings")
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
            # расход внешней ветки: цены, дневной лимит и сколько уже потрачено
            "external_price_in": config.external_price_in,
            "external_price_out": config.external_price_out,
            "image_ext_price": config.image_ext_price,
            "external_daily_limit": config.external_daily_limit,
            "external_refusal_fallback": config.external_refusal_fallback,
            "llm_log": config.llm_log,
            "usage": usage.snapshot(),
            # статистика веток: кто сколько раз ответил, сбои, отказы, среднее время, запасные
            "stats": usage.stats_view(),
            # художник (картинки)
            "image_provider": config.image_provider, "image_chain": provider_chain("image"),
            "hybrid_image_primary": config.hybrid_image_primary,
            "image_ext_base_url": config.image_ext_base_url,
            "image_ext_model": config.image_ext_model,
            "image_ext_kind": config.image_ext_kind,
            "image_ext_size": config.image_ext_size,
            "has_image_key": bool(os.environ.get(config.image_ext_key_env)),
            "llm_max_context": config.llm_max_context}


@router.put("/api/settings")
async def put_settings(req: SettingsReq) -> dict[str, str]:
    if req.image_style in images.STYLES:
        config.image_style = req.image_style
    if req.image_width:
        config.image_width = min(1536, max(512, req.image_width))
    if req.image_height:
        config.image_height = min(1536, max(512, req.image_height))
    if req.llm_temperature is not None:
        config.llm_temperature = min(1.5, max(0.1, req.llm_temperature))
    for key in ("external_price_in", "external_price_out", "image_ext_price", "external_daily_limit"):
        value = getattr(req, key)
        if value is not None:
            setattr(config, key, min(1_000_000.0, max(0.0, float(value))))
    save_config(config)
    return {"ok": "saved"}


class AppFlagReq(BaseModel):
    auto_npc_portraits: bool | None = None
    external_refusal_fallback: bool | None = None   # отказ внешней модели — запасной ветке
    llm_log: bool | None = None                     # журнал запросов к модели


@router.put("/api/settings/flags")
async def put_flags(req: AppFlagReq) -> dict[str, Any]:
    changed = False
    if req.auto_npc_portraits is not None:
        config.auto_npc_portraits = req.auto_npc_portraits
        changed = True
    if req.external_refusal_fallback is not None:
        config.external_refusal_fallback = req.external_refusal_fallback
        changed = True
    if req.llm_log is not None:
        config.llm_log = req.llm_log
        changed = True
        if not req.llm_log:
            llm_log.clear()   # журнал выключен — текст партии не остаётся в памяти
    if changed:   # пустой запрос ничего не меняет — конфиг не переписываем
        save_config(config)
    return {"auto_npc_portraits": config.auto_npc_portraits,
            "external_refusal_fallback": config.external_refusal_fallback, "llm_log": config.llm_log}


# ---------- журнал запросов к модели ----------
@router.get("/api/llm/log")
async def get_llm_log() -> dict[str, Any]:
    """Последний вызов каждой роли — без текста; промпт и ответ забираются по id."""
    return {"on": config.llm_log, "entries": llm_log.entries()}


@router.get("/api/llm/log/{entry_id}")
async def get_llm_log_entry(entry_id: int) -> dict[str, Any]:
    entry = llm_log.get(entry_id)
    if entry is None:
        raise HTTPException(404, "запись уже вытеснена из журнала или журнал очищен — обновите список")
    return entry


@router.delete("/api/llm/log")
async def clear_llm_log() -> dict[str, Any]:
    llm_log.clear()
    return {"ok": True}


@router.post("/api/settings/stats/reset")
async def reset_stats() -> dict[str, Any]:
    """Статистика веток — с чистого листа (расход за день в том же файле не трогается)."""
    return {"ok": True, "stats": usage.stat_reset()}


@router.get("/api/status")
async def status() -> dict[str, Any]:
    return await llm.health_text("local")


@router.get("/api/settings-list")
async def settings_list() -> dict[str, Any]:
    from .gm import SETTINGS
    return SETTINGS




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
    if cap_cut(kind):
        # режим применён, но внешняя ветка в цепочку не попала: без пояснения
        # «смешанный» в ответе выглядел бы ошибкой — цепочка-то одна локальная
        report["capped"] = True
    return report


@router.put("/api/settings/llm")
async def put_llm_provider(req: ProviderReq) -> dict[str, Any]:
    """Режим мастера: локально / внешний API / смешанный (с фолбэком)."""
    return await _apply_text_provider(req)


@router.put("/api/settings/image")
async def put_image_provider(req: ProviderReq) -> dict[str, Any]:
    """Режим художника: локально / внешний API / смешанный (с фолбэком)."""
    return await _apply_image_provider(req)


@router.get("/api/external/models")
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


@router.post("/api/diag/llm")
async def diag_llm() -> dict[str, Any]:
    """Живая проверка мастера: пробный запрос по всей цепочке, отчёт кто ответил."""
    import time as _time
    t0 = _time.time()
    chain = provider_chain("text")
    try:
        parts: list[str] = []
        # просьба назвать конкретное слово, а не вопрос модели: на «связь есть?»
        # Nemotron-3.5-Bolt отвечал «Нет» — под зелёной галочкой интерфейса (замер 25.12.2026)
        async for tok in llm.chat_stream(
                [{"role": "user", "content": "Это проверка связи. Ответь одним словом: Да"}],
                temperature=0.1, max_tokens=48, role="diag", reasoning=False):   # пробник не думает: живой замер — без поля 3 из 9 пусты
            parts.append(tok)
            if sum(len(x) for x in parts) > 60:
                break
        reply = "".join(parts).strip() or "(пусто)"
        return {"ok": True, "chain": chain, "answered_by": llm.last_provider,
                "reply": reply[:80], "seconds": round(_time.time() - t0, 1)}
    except Exception as exc:
        return {"ok": False, "chain": chain, "error": str(exc)[:200],
                "seconds": round(_time.time() - t0, 1)}


@router.post("/api/diag/sd")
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


