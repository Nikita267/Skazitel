"""Генерация изображений («художник») по цепочке провайдеров.

Ветки:
  local    — KoboldCpp, A1111-совместимый /sdapi/v1/txt2img (стили zimage|qwen|pony)
  external — OpenAI-совместимый /images/generations (OpenAI gpt-image-1 / dall-e-3),
             диалект OpenRouter (config.image_ext_kind='openrouter') шлёт в их
             собственный POST /images и понимает оба формата ответа. Негатив и
             «стилевые» префиксы Pony внешнему API не отправляются — только промпт.

Режимы config.image_provider: local | external | hybrid (фолбэк при сбое
приоритетной ветки: нет ответа, ошибка, отказ по политике — например, цензура).

Все рисунки ходят через одну очередь (`queue`): движок рисует строго по одной
картинке, второй запрос встречает пустой ответ — а в гибриде это молча уводило
ручную картинку на платный внешний API.
"""
from __future__ import annotations

import asyncio
import base64
import bisect
import itertools
import os
import re
import struct
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from .config import config
from .llm import attribution_headers, provider_chain
from .usage import usage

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

# Опорный портрет героя: портреты локальная ветка рисует через img2img с оглядкой на опору.
# Сцены — нет: движок переносит внешность только вместе с композицией опоры (живой замер
# 24.12.2026, KoboldCpp 1.125.1, Z-Image и Qwen-Image). Сила шума там же: до 0,65 лицо остаётся
# тем же и фон уже следует промпту, с 0,75 — уже другой человек
REF_STRENGTH = 0.6

# ---------- очередь картинок ----------
# Кто ставит картинки в очередь и кто кому уступает (меньше — раньше).
KINDS: dict[str, int] = {"manual": 0, "health": 0, "auto": 1, "npc": 2}
_JOB_ID = re.compile(r"[A-Za-z0-9_-]{6,64}")


class ImageGenError(RuntimeError):
    """Все ветки цепочки не смогли. message — сводка по каждой ветке."""


class ImageQueueCancelled(RuntimeError):
    """Задание сняли из очереди, пока оно ждало."""


class _Job:
    __slots__ = ("id", "kind", "mode", "game_id", "label", "order", "work", "future",
                 "started", "supersede")

    def __init__(self, job_id: str, kind: str, mode: str, game_id: str, label: str,
                 work: Callable[[], Awaitable[Any]], supersede: tuple[Any, ...] | None) -> None:
        self.id, self.kind, self.mode, self.game_id, self.label = job_id, kind, mode, game_id, label
        self.work, self.supersede = work, supersede
        self.order = 0
        self.started = 0.0

    def public(self, now: float | None = None) -> dict[str, Any]:
        """Сведения для индикатора: без промпта и без содержимого."""
        info: dict[str, Any] = {"id": self.id, "kind": self.kind, "mode": self.mode,
                                "game_id": self.game_id, "label": self.label}
        if now is not None:
            info["elapsed"] = int(now - self.started)
        return info


class ImageQueue:
    """Общая очередь картинок: строго по одной, ждущие — по приоритету.

    Идущую картинку движок не прерывает, поэтому приоритет (KINDS) упорядочивает
    только ждущих; внутри уровня — по порядку постановки. Ждущее задание можно
    снять (cancel) — ожидающего результата это будит ImageQueueCancelled.

    Рабочая задача поднимается лениво петлёй, поставившей первое задание, и
    завершается, когда очередь пуста. Расчёт на одну петлю событий (сервер
    uvicorn): future ожидающего нельзя завершать из чужой петли.
    """

    def __init__(self) -> None:
        self._waiting: list[_Job] = []   # всегда отсортирован: (приоритет, порядок)
        self._active: _Job | None = None
        self._order = itertools.count()
        self._worker: asyncio.Task | None = None
        self._worker_exiting = False

    @property
    def pending(self) -> bool:
        """Есть работа — идёт или ждёт: движок занят художником."""
        return self._active is not None or bool(self._waiting)

    async def run(self, work: Callable[[], Awaitable[Any]], *, kind: str, mode: str = "",
                  game_id: str = "", label: str = "", job_id: str = "",
                  supersede: tuple[Any, ...] | None = None) -> Any:
        """Дождаться своей очереди и выполнить work. Возвращает его результат;
        ошибка work (или снятие задания) уходит ожидающему исключением.

        supersede — ключ, по которому новое задание заменяет ЖДУЩЕЕ старое
        (авто-арт быстрой серии ходов: нужна картинка последней сцены, а не все).
        """
        if not job_id or not _JOB_ID.fullmatch(job_id):
            job_id = uuid.uuid4().hex[:12]
        kind = kind if kind in KINDS else "manual"
        job = _Job(job_id, kind, mode, game_id, label, work, supersede)
        job.order = next(self._order)
        job.future = asyncio.get_running_loop().create_future()
        if supersede is not None:
            for old in [j for j in self._waiting if j.supersede == supersede]:
                self._drop(old, "заменено более новой картинкой")
        bisect.insort(self._waiting, job, key=lambda j: (KINDS[j.kind], j.order))
        self._start_worker()
        return await job.future

    def cancel(self, job_id: str) -> str:
        """Снять ждущее задание: 'cancelled' | 'running' (уже рисует — поздно) | 'missing'."""
        job = next((j for j in self._waiting if j.id == job_id), None)
        if job is None:
            return "running" if self._active is not None and self._active.id == job_id else "missing"
        self._drop(job, "задание отменено")
        return "cancelled"

    def snapshot(self, job_id: str = "") -> dict[str, Any]:
        """Что рисует и кто ждёт; position — место задания job_id (0 — уже рисует)."""
        now = time.time()
        position = None
        if self._active is not None and self._active.id == job_id:
            position = 0
        else:
            position = next((i + 1 for i, j in enumerate(self._waiting) if j.id == job_id), None)
        return {"active": self._active.public(now) if self._active else None,
                "waiting": [j.public() for j in self._waiting],
                "position": position}

    def _drop(self, job: _Job, why: str) -> None:
        self._waiting.remove(job)
        if not job.future.done():
            job.future.set_exception(ImageQueueCancelled(why))

    def _start_worker(self) -> None:
        # Рабочий выходит, когда очередь пуста. Флаг выхода ставится в тот же
        # синхронный шаг, что и последняя проверка очереди, а постановка смотрит
        # на него до создания нового рабочего — задание не останется сиротой
        # между его проверкой и завершением.
        if self._worker is not None and not self._worker_exiting and not self._worker.done():
            return
        self._worker_exiting = False
        self._worker = asyncio.get_running_loop().create_task(self._work())

    async def _work(self) -> None:
        while True:
            if not self._waiting:
                self._worker_exiting = True
                return
            job = self._waiting.pop(0)
            self._active = job
            job.started = time.time()
            try:
                result = await job.work()
            except asyncio.CancelledError as exc:
                if not job.future.done():
                    job.future.set_exception(exc)
                raise                     # петля закрывается — рабочего это касается
            except Exception as exc:  # noqa: BLE001 — сбой одной картинки не стопорит очередь
                if not job.future.done():
                    job.future.set_exception(exc)
            else:
                if not job.future.done():
                    job.future.set_result(result)
            finally:
                self._active = None


queue = ImageQueue()


def _save_png(game_id: str, mode: str, raw: bytes, origin: str) -> dict[str, Any]:
    img_dir = config.saves_dir / game_id / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    # суффикс-uid: параллельные портреты НПС в одну секунду не перезаписывают друг друга
    fname = f"{mode}_{time.strftime('%H%M%S')}_{uuid.uuid4().hex[:6]}.png"
    (img_dir / fname).write_bytes(raw)
    return {"file": fname, "prompt": "", "mode": mode, "origin": origin,
            "ts": time.strftime("%Y-%m-%d %H:%M:%S")}


def _style() -> dict[str, Any]:
    return STYLES.get(config.image_style, STYLES["zimage"])


def _txt2img_body(prompt_en: str) -> dict[str, Any]:
    st = _style()
    return {
        "prompt": st["prefix"] + prompt_en,
        "negative_prompt": st["neg"],
        "steps": st["steps"], "cfg_scale": st["cfg"],
        "width": config.image_width, "height": config.image_height,
        "sampler_name": st["sampler"],
    }


async def _post_image(path: str, body: dict[str, Any]) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0)) as http:
        resp = await http.post(f"{config.sd_base_url}{path}", json=body)
        resp.raise_for_status()
        return resp.json()


def _png_size(raw: bytes) -> tuple[int, int] | None:
    """Размеры PNG из заголовка IHDR — без декодирования; это не PNG — None."""
    if len(raw) < 24 or not raw.startswith(b"\x89PNG"):
        return None
    return struct.unpack(">II", raw[16:24])


def _png_from(data: dict[str, Any]) -> bytes:
    """Картинка из ответа движка.

    Настоящий KoboldCpp при битой опоре отвечает 200 и пустой строкой вместо картинки
    (живой замер 24.12.2026): это не картинка, а не справившаяся ветка — иначе на диске
    оказывался пустой файл.
    """
    first = (data.get("images") or [""])[0]
    raw = base64.b64decode(first) if isinstance(first, str) and first else b""
    if not raw.startswith(b"\x89PNG"):
        raise RuntimeError("SD-сервер не вернул изображение (занят другой генерацией?)")
    return raw


async def _gen_local(game_id: str, prompt_en: str, mode: str) -> dict[str, Any]:
    """KoboldCpp: локальная SD-модель. Возвращает метаданные с origin='local'."""
    data = await _post_image("/sdapi/v1/txt2img", _txt2img_body(prompt_en))
    meta = _save_png(game_id, mode, _png_from(data), "local")
    meta["prompt"] = prompt_en
    return meta


async def _gen_local_ref(game_id: str, prompt_en: str, mode: str, ref_png: bytes) -> dict[str, Any]:
    """KoboldCpp: картинка с оглядкой на опору — тот же txt2img плюс init_images и сила шума.

    Опора должна совпадать по размеру с холстом: движок не масштабирует, а встраивает
    её в центр холста с полями (живой замер). Размер и формат сверяет вызывающий
    (games._ref_png) — сюда приходит PNG ровно под config.image_*.
    """
    body = _txt2img_body(prompt_en)
    body["init_images"] = ["data:image/png;base64," + base64.b64encode(ref_png).decode()]
    body["denoising_strength"] = REF_STRENGTH
    data = await _post_image("/sdapi/v1/img2img", body)
    meta = _save_png(game_id, mode, _png_from(data), "local")
    meta.update(prompt=prompt_en, ref="used")
    return meta


def _extract_image_ref(data: dict[str, Any]) -> str:
    """Вытащить из ответа внешнего API картинку: base64, data:-URL или ссылку.

    Поддерживаются оба диалекта:
      OpenAI /images      — data[0].b64_json | data[0].url | data[0].image_url.url
      OpenRouter (chat)   — choices[0].message.images[].image_url.url
    """
    for item in data.get("data") or []:
        for key in ("b64_json", "url"):
            val = item.get(key)
            if isinstance(val, str) and val:
                return val
        ref = item.get("image_url")
        if isinstance(ref, dict) and isinstance(ref.get("url"), str) and ref["url"]:
            return ref["url"]
    for choice in data.get("choices") or []:
        for img in (choice.get("message") or {}).get("images") or []:
            ref = img.get("image_url") if isinstance(img, dict) else None
            if isinstance(ref, dict) and isinstance(ref.get("url"), str) and ref["url"]:
                return ref["url"]
    raise RuntimeError("API не вернул изображение (нет b64_json, url и image_url)")


def _decode_image_ref(ref: str) -> bytes | None:
    """data:-URL или чистый base64 → байты PNG; http(s)-ссылка → None (скачать)."""
    if ref.startswith("data:"):
        payload = ref.split(",", 1)[1] if "," in ref else ""
        try:
            return base64.b64decode(payload)
        except Exception:
            return None
    if ref.startswith("http://") or ref.startswith("https://"):
        return None
    try:  # голый base64 без префикса
        return base64.b64decode(ref)
    except Exception:
        return None


async def _gen_external(game_id: str, prompt_en: str, mode: str) -> dict[str, Any]:
    """Внешний API картинок: OpenAI-совместимый POST /images/generations,
    у OpenRouter — POST /images (их собственный путь) с фолбэком на общий."""
    kind = config.image_ext_kind
    key = os.environ.get(config.image_ext_key_env, "")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    headers.update(attribution_headers(kind))
    body: dict[str, Any] = {
        "model": config.image_ext_model,
        "prompt": prompt_en,
        "n": 1,
        "size": config.image_ext_size,
    }
    # gpt-image-1 всегда возвращает b64; dall-e-3 просит явный формат.
    # OpenRouter свой диалект не обещает — формат определяет парсер.
    if kind != "openrouter" and "gpt-image" not in config.image_ext_model:
        body["response_format"] = "b64_json"
    paths = ["/images"] if kind == "openrouter" else ["/images/generations"]
    if kind == "openrouter":
        paths.append("/images/generations")  # совместимые шлюзы и прокси
    async with httpx.AsyncClient(timeout=httpx.Timeout(config.external_image_timeout, connect=10.0),
                                 headers=headers) as http:
        data: dict[str, Any] | None = None
        last_error = ""
        for path in paths:
            resp = await http.post(f"{config.image_ext_base_url}{path}", json=body)
            if resp.status_code == 200:
                data = resp.json()
                break
            detail = ""
            try:
                detail = str(resp.json().get("error", {}).get("message", ""))[:160]
            except Exception:
                detail = resp.text[:160]
            last_error = f"HTTP {resp.status_code}{': ' + detail if detail else ''}"
            if resp.status_code not in (404, 405):
                break  # настоящая ошибка (ключ, цензура, лимиты) — фолбэк пути не поможет
        if data is None:
            raise RuntimeError(last_error or "нет ответа API")
    ref = _extract_image_ref(data)
    raw = _decode_image_ref(ref)
    if raw is None:  # http(s)-ссылка — скачиваем
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as http:
            r = await http.get(ref)
            r.raise_for_status()
            raw = r.content
    meta = _save_png(game_id, mode, raw, "external")
    meta["prompt"] = prompt_en
    return meta


async def generate(game_id: str, prompt_en: str, mode: str = "scene", *, kind: str = "manual",
                   label: str = "", job_id: str = "", ref_png: bytes | None = None) -> dict[str, Any]:
    """Нарисовать картинку по цепочке провайдеров — через общую очередь.

    Очередь (см. ImageQueue) держит картинки строго по одной; kind задаёт место
    среди ждущих: manual (руками, сразу) | auto (авто-арт после хода) | npc
    (фоновый портрет). Авто-арт одной партии заменяет ждущий авто-арт той же
    партии. label — подпись для индикатора, job_id — свой id задания, чтобы
    клиент мог снять его из очереди.

    ref_png — опорный портрет героя (байты картинки): портрет рисуется с оглядкой
    на него; для прочих режимов и внешнего API игнорируется.
    """
    if mode not in MODES:
        mode = "scene"
    return await queue.run(lambda: _draw(game_id, prompt_en, mode, ref_png), kind=kind, mode=mode,
                           game_id=game_id, label=label, job_id=job_id,
                           supersede=("auto", game_id) if kind == "auto" else None)


async def _draw(game_id: str, prompt_en: str, mode: str, ref_png: bytes | None = None) -> dict[str, Any]:
    """Цепочка из provider_chain('image'): сначала приоритетная ветка, при сбое —
    следующая (например, внешняя отклонила промпт по цензуре → рисует локальная)."""
    chain = provider_chain("image")
    failures: list[str] = []
    failed: list[str] = []   # какие ветки не смогли — по именам, для статистики
    for prov in chain:
        leg_started = time.monotonic()
        try:
            if prov == "external":
                meta = await _gen_external(game_id, prompt_en, mode)
                usage.add_image()   # внешняя картинка оплачена — в дневной счёт расхода
            else:
                meta = await _draw_local(game_id, prompt_en, mode, ref_png)
        except Exception as exc:
            failures.append(f"{prov}: {_short(str(exc))}")
            failed.append(prov)
            continue
        usage.stat_call("image", answered=prov, failed=failed, fallback=prov != chain[0],
                        seconds=round(time.monotonic() - leg_started, 3))
        return meta
    usage.stat_call("image", answered=None, failed=failed)
    raise ImageGenError("ни одна ветка не нарисовала — " + " | ".join(failures))


async def _draw_local(game_id: str, prompt_en: str, mode: str, ref_png: bytes | None) -> dict[str, Any]:
    """Локальная ветка. Портрет с опорой — через img2img; не вышло (старый движок без img2img,
    битая опора) — обычный txt2img с пометкой: портрет без опоры лучше, чем никакого."""
    if not ref_png or mode != "portrait":
        return await _gen_local(game_id, prompt_en, mode)
    try:
        return await _gen_local_ref(game_id, prompt_en, mode, ref_png)
    except Exception as exc:
        meta = await _gen_local(game_id, prompt_en, mode)
        meta["ref"] = "skipped"
        meta["note"] = (f"по опорному портрету нарисовать не вышло ({_short(str(exc)) or type(exc).__name__}) "
                        "— портрет нарисован обычным путём")
        return meta


async def _probe_local() -> dict[str, Any]:
    """Пробный фонарь 384x384 локальной ветки (бесплатно, ~1 с) с превью."""
    st = _style()
    body = {"prompt": "a small glowing lantern on a table, dark fantasy",
            "negative_prompt": st["neg"], "steps": 4, "cfg_scale": st["cfg"],
            "width": 384, "height": 384, "sampler_name": st["sampler"]}
    async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as http:
        resp = await http.post(f"{config.sd_base_url}/sdapi/v1/txt2img", json=body)
        resp.raise_for_status()
        data = resp.json()
    if not data.get("images"):
        raise RuntimeError("пустой ответ SD")
    return {"ok": True, "provider": "local", "model": f"local:{config.image_style}",
            "note": "пробная картинка нарисована",
            "preview": "data:image/png;base64," + data["images"][0][:2_000_000]}


async def health_image(prov: str) -> dict[str, Any]:
    """Проверить ветку художника без лишних затрат.

    local    — рисует крошечный фонарь 384x384 (бесплатно, ~1 с) и возвращает превью;
               ждёт своей очереди наравне с ручной картинкой;
    external — только доступность и ключ: GET /models (генерация стоит денег).
    """
    try:
        if prov == "external":
            key = os.environ.get(config.image_ext_key_env, "")
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            headers.update(attribution_headers(config.image_ext_kind))
            async with httpx.AsyncClient(timeout=httpx.Timeout(20.0, connect=8.0), headers=headers) as http:
                resp = await http.get(f"{config.image_ext_base_url}/models")
                resp.raise_for_status()
            return {"ok": True, "provider": prov, "model": config.image_ext_model,
                    "note": "доступность проверена, генерация не запускалась (платно)"}
        return await queue.run(_probe_local, kind="health", label="проверка художника")
    except Exception as exc:
        return {"ok": False, "provider": prov, "error": _short(str(exc))}


def _short(text: str, limit: int = 160) -> str:
    return (text or "").replace("\n", " ")[:limit]
