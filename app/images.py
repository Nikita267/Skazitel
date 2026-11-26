"""Генерация изображений («художник») по цепочке провайдеров.

Ветки:
  local    — KoboldCpp, A1111-совместимый /sdapi/v1/txt2img (стили zimage|qwen|pony)
  external — OpenAI-совместимый /images/generations (OpenAI gpt-image-1 / dall-e-3,
             OpenRouter и другие шлюзы). Негатив и «стилевые» префиксы Pony
             внешнему API не отправляются — только промпт.

Режимы config.image_provider: local | external | hybrid (фолбэк при сбое
приоритетной ветки: нет ответа, ошибка, отказ по политике — например, цензура).
"""
from __future__ import annotations

import base64
import os
import time
import uuid
from typing import Any

import httpx

from .config import config
from .llm import provider_chain

STYLES: dict[str, dict[str, Any]] = {
    "zimage": {"steps": 8, "cfg": 1.0, "prefix": "", "sampler": "Euler a",
               "neg": "low quality, worst quality, blurry, watermark, text"},
    "qwen":   {"steps": 8, "cfg": 1.0, "prefix": "", "sampler": "Euler a",
               "neg": "low quality, worst quality, blurry, watermark, text"},
    "pony":   {"steps": 25, "cfg": 7.0, "prefix": "score_9, score_8_up, score_7_up, source_anime, ",
               "sampler": "Euler a",
               "neg": "score_6, score_5, score_4, worst quality, blurry, bad anatomy, watermark, text"},
}

# допустимые режимы картинок: значение попадает в имя файла на диске
MODES = ("scene", "portrait", "custom", "npc")


class ImageGenError(RuntimeError):
    """Все ветки цепочки не смогли. message — сводка по каждой ветке."""


def _save_png(game_id: str, mode: str, raw: bytes, origin: str) -> dict[str, Any]:
    img_dir = config.saves_dir / game_id / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    # суффикс-uid: параллельные портреты НПС в одну секунду не перезаписывают друг друга
    fname = f"{mode}_{time.strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}.png"
    (img_dir / fname).write_bytes(raw)
    return {"file": fname, "prompt": "", "mode": mode, "origin": origin,
            "ts": time.strftime("%Y-%m-%d %H:%M:%S")}


async def _gen_local(game_id: str, prompt_en: str, mode: str) -> dict[str, Any]:
    """KoboldCpp: локальная SD-модель. Возвращает метаданные с origin='local'."""
    st = STYLES.get(config.image_style, STYLES["zimage"])
    body = {
        "prompt": st["prefix"] + prompt_en,
        "negative_prompt": st["neg"],
        "steps": st["steps"], "cfg_scale": st["cfg"],
        "width": config.image_width, "height": config.image_height,
        "sampler_name": st["sampler"],
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0)) as http:
        resp = await http.post(f"{config.sd_base_url}/sdapi/v1/txt2img", json=body)
        resp.raise_for_status()
        data = resp.json()
    if not data.get("images"):
        raise RuntimeError("SD-сервер не вернул изображение (занят другой генерацией?)")
    meta = _save_png(game_id, mode, base64.b64decode(data["images"][0]), "local")
    meta["prompt"] = prompt_en
    return meta


async def _gen_external(game_id: str, prompt_en: str, mode: str) -> dict[str, Any]:
    """Внешний OpenAI-совместимый API картинок: POST /images/generations."""
    key = os.environ.get(config.image_ext_key_env, "")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body: dict[str, Any] = {
        "model": config.image_ext_model,
        "prompt": prompt_en,
        "n": 1,
        "size": config.image_ext_size,
    }
    # gpt-image-1 всегда возвращает b64; dall-e-3 просит явный формат
    if "gpt-image" not in config.image_ext_model:
        body["response_format"] = "b64_json"
    async with httpx.AsyncClient(timeout=httpx.Timeout(config.external_image_timeout, connect=10.0),
                                 headers=headers) as http:
        resp = await http.post(f"{config.image_ext_base_url}/images/generations", json=body)
        if resp.status_code != 200:
            detail = ""
            try:
                detail = str(resp.json().get("error", {}).get("message", ""))[:160]
            except Exception:
                detail = resp.text[:160]
            raise RuntimeError(f"HTTP {resp.status_code}{': ' + detail if detail else ''}")
        data = resp.json()
    items = data.get("data") or []
    if not items:
        raise RuntimeError("API не вернул изображение")
    item = items[0]
    if item.get("b64_json"):
        raw = base64.b64decode(item["b64_json"])
    elif item.get("url"):
        async with httpx.AsyncClient(timeout=60.0) as http:
            r = await http.get(item["url"])
            r.raise_for_status()
            raw = r.content
    else:
        raise RuntimeError("в ответе нет ни b64_json, ни url")
    meta = _save_png(game_id, mode, raw, "external")
    meta["prompt"] = prompt_en
    return meta


async def generate(game_id: str, prompt_en: str, mode: str = "scene") -> dict[str, Any]:
    """Нарисовать картинку по цепочке провайдеров.

    Цепочка из provider_chain('image'): сначала приоритетная ветка, при сбое —
    следующая (например, внешняя отклонила промпт по цензуре → рисует локальная).
    """
    if mode not in MODES:
        mode = "scene"
    failures: list[str] = []
    for prov in provider_chain("image"):
        try:
            if prov == "external":
                return await _gen_external(game_id, prompt_en, mode)
            return await _gen_local(game_id, prompt_en, mode)
        except Exception as exc:
            failures.append(f"{prov}: {_short(str(exc))}")
    raise ImageGenError("ни одна ветка не нарисовала — " + " | ".join(failures))


async def health_image(prov: str) -> dict[str, Any]:
    """Проверить ветку художника без лишних затрат.

    local    — рисует крошечный фонарь 384x384 (бесплатно, ~1 с) и возвращает превью;
    external — только доступность и ключ: GET /models (генерация стоит денег).
    """
    try:
        if prov == "external":
            key = os.environ.get(config.image_ext_key_env, "")
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=8.0), headers=headers) as http:
                resp = await http.get(f"{config.image_ext_base_url}/models")
                resp.raise_for_status()
            return {"ok": True, "provider": prov, "model": config.image_ext_model,
                    "note": "доступность проверена, генерация не запускалась (платно)"}
        st = STYLES.get(config.image_style, STYLES["zimage"])
        body = {"prompt": "a small glowing lantern on a table, dark fantasy",
                "negative_prompt": st["neg"], "steps": 4, "cfg_scale": st["cfg"],
                "width": 384, "height": 384, "sampler_name": st["sampler"]}
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as http:
            resp = await http.post(f"{config.sd_base_url}/sdapi/v1/txt2img", json=body)
            resp.raise_for_status()
            data = resp.json()
        if not data.get("images"):
            raise RuntimeError("пустой ответ SD")
        return {"ok": True, "provider": prov, "model": f"local:{config.image_style}",
                "note": "пробная картинка нарисована",
                "preview": "data:image/png;base64," + data["images"][0][:2_000_000]}
    except Exception as exc:
        return {"ok": False, "provider": prov, "error": _short(str(exc))}


def _short(text: str, limit: int = 160) -> str:
    return (text or "").replace("\n", " ")[:limit]
