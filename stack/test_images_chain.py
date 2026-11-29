# -*- coding: utf-8 -*-
"""Проверка цепочки художника (app/images.py): фолбэк веток, внешний
/images/generations, имена файлов, health. Сеть не нужна — MockTransport."""
import asyncio
import base64
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from app import images  # noqa: E402
from app.config import config  # noqa: E402
from app.images import ImageGenError, generate  # noqa: E402

fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += 0 if ok else 1
    print(("  ok  " if ok else " FAIL ") + name + ("" if ok else f"\n        Got:  {got!r}\n        Want: {want!r}"))


# 1x1 PNG
_PNG = base64.b64encode(base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")).decode()

calls = {"local": 0, "external": 0}
seen: dict[str, list] = {"modes": [], "requests": []}


async def fake_local(game_id, prompt_en, mode):
    calls["local"] += 1
    seen["modes"].append(mode)
    return {"file": f"{mode}_local.png", "prompt": prompt_en, "mode": mode, "origin": "local", "ts": ""}


async def fake_external(game_id, prompt_en, mode):
    calls["external"] += 1
    seen["modes"].append(mode)
    return {"file": f"{mode}_ext.png", "prompt": prompt_en, "mode": mode, "origin": "external", "ts": ""}


async def local_busy(game_id, prompt_en, mode):
    calls["local"] += 1
    raise RuntimeError("SD-сервер не вернул изображение (занят другой генерацией?)")


async def ext_censor(game_id, prompt_en, mode):
    calls["external"] += 1
    raise RuntimeError("HTTP 400: Content policy violation")


def http_shim(handler):
    """Подмена images.httpx: AsyncClient уходит в MockTransport, тела пишутся в seen."""
    def factory(timeout=None, headers=None, **kw):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                 headers=headers or {}, timeout=timeout or 10.0)
    return SimpleNamespace(Timeout=httpx.Timeout, AsyncClient=factory)


def ext_api(request):
    seen["requests"].append({"method": request.method, "path": request.url.path,
                             "body": json.loads(request.content) if request.content else {},
                             "auth": request.headers.get("authorization", "")})
    if request.method == "GET" and request.url.path == "/v1/models":
        return httpx.Response(200, json={"data": [{"id": "gpt-image-1"}]})
    if request.method == "GET":
        return httpx.Response(200, content=base64.b64decode(_PNG))  # скачивание по url
    if request.url.path == "/v1/images/generations":
        body = seen["requests"][-1]["body"]
        if body.get("model") == "fail-model":
            return httpx.Response(400, json={"error": {"message": "safety system reject"}})
        if body.get("model") == "empty-model":
            return httpx.Response(200, json={"data": []})
        if body.get("model") == "url-model":
            return httpx.Response(200, json={"data": [{"url": "http://fake/img.png"}]})
        if body.get("model") == "nothing-model":
            return httpx.Response(200, json={"data": [{"revised_prompt": "x"}]})
        return httpx.Response(200, json={"data": [{"b64_json": _PNG}]})
    return httpx.Response(404)


async def main():
    saved_cfg = dict(image_provider=config.image_provider, hybrid_image_primary=config.hybrid_image_primary,
                     image_ext_base_url=config.image_ext_base_url, image_ext_model=config.image_ext_model,
                     image_ext_size=config.image_ext_size, image_ext_key_env=config.image_ext_key_env,
                     image_style=config.image_style, image_width=config.image_width,
                     image_height=config.image_height, saves_dir=config.saves_dir)
    saved_gen_local, saved_gen_ext = images._gen_local, images._gen_external
    saved_httpx = images.httpx
    tmp = Path(tempfile.mkdtemp(prefix="skazitel_img_test_"))
    saved_env = os.environ.get("SKAZITEL_TEST_IMG_KEY")
    try:
        os.environ.pop("SKAZITEL_TEST_IMG_KEY", None)
        config.saves_dir = tmp
        config.image_ext_base_url = "http://fake/v1"
        config.image_ext_model = "gpt-image-1"
        config.image_ext_key_env = "SKAZITEL_TEST_IMG_KEY"

        # ---------- 1. generate(): порядок веток и фолбэк ----------
        config.image_provider, config.hybrid_image_primary = "hybrid", "external"
        images._gen_local, images._gen_external = fake_local, ext_censor
        calls.update(local=0, external=0)
        meta = await generate("game11111111", "a lantern", "scene")
        check("картинки: цензура внешней -> нарисовала локальная", meta["origin"], "local")
        check("картинки: внешняя звалась 1 раз (попытка была)", calls["external"], 1)
        check("картинки: локальная звалась 1 раз", calls["local"], 1)

        images._gen_local, images._gen_external = local_busy, fake_external
        calls.update(local=0, external=0)
        meta = await generate("game11111111", "a lantern", "scene")
        check("картинки: локальная занята -> внешняя", meta["origin"], "external")

        images._gen_local, images._gen_external = fake_local, fake_external
        calls.update(local=0, external=0)
        meta = await generate("game11111111", "a lantern", "scene")
        check("картинки: успех внешней -> локальная не дёргалась", (meta["origin"], calls["local"]), ("external", 0))

        images._gen_local, images._gen_external = local_busy, ext_censor
        try:
            await generate("game11111111", "a lantern", "scene")
            check("картинки: обе ветки упали -> ImageGenError", False, True)
        except ImageGenError as exc:
            check("картинки: сводка ошибок обеих веток",
                  "local" in str(exc) and "external" in str(exc)
                  and "Content policy" in str(exc) and "занят" in str(exc), True)

        # режим local: только локальная ветка
        config.image_provider = "local"
        images._gen_local, images._gen_external = fake_local, ext_censor
        calls.update(local=0, external=0)
        meta = await generate("game11111111", "a lantern", "scene")
        check("картинки: режим local не зовёт внешнюю", (meta["origin"], calls["external"]), ("local", 0))

        # ---------- 2. белый список mode ----------
        config.image_provider = "local"
        seen["modes"].clear()
        await generate("game11111111", "p", "../evil")
        check("mode: неизвестный режим заменён на scene", seen["modes"], ["scene"])

        # ---------- 3. _save_png: уникальные имена ----------
        m1 = images._save_png("uniq00000001", "scene", b"png", "local")
        m2 = images._save_png("uniq00000001", "scene", b"png", "local")
        check("имена файлов: два сохранения подряд различаются", m1["file"] != m2["file"], True)
        check("имена файлов: формат <mode>_<время>_<суффикс>.png",
              (m1["file"].startswith("scene_"), m1["file"].endswith(".png")), (True, True))
        shutil.rmtree(tmp / "uniq00000001", ignore_errors=True)

        # ---------- 4. _gen_external через мок-HTTP ----------
        images._gen_local, images._gen_external = saved_gen_local, saved_gen_ext  # настоящие ветки
        images.httpx = http_shim(ext_api)
        os.environ["SKAZITEL_TEST_IMG_KEY"] = "IMGKEY"

        config.image_ext_model = "dall-e-3"
        config.image_ext_kind = "openai"   # детерминизм: реальный конфиг может хранить openrouter
        seen["requests"].clear()
        meta = await images._gen_external("game11111111", "a lantern", "scene")
        body = next(r["body"] for r in seen["requests"] if r["path"] == "/v1/images/generations")
        check("внешний: origin=external", meta["origin"], "external")
        check("внешний: dall-e-3 просит b64_json", body.get("response_format"), "b64_json")
        check("внешний: Authorization из env",
              any(r["auth"] == "Bearer IMGKEY" for r in seen["requests"]), True)
        check("внешний: без негатива и префиксов Pony",
              ("negative_prompt" in body, "score_9" in body.get("prompt", "")), (False, False))
        check("внешний: n=1 и size из конфига", (body.get("n"), body.get("size")),
              (1, config.image_ext_size))
        check("внешний: файл записан в saves/<id>/images/",
              (tmp / "game11111111" / "images" / meta["file"]).is_file(), True)

        config.image_ext_model = "gpt-image-1"
        seen["requests"].clear()
        await images._gen_external("game11111111", "a lantern", "scene")
        body = next(r["body"] for r in seen["requests"] if r["path"] == "/v1/images/generations")
        check("внешний: gpt-image без response_format", "response_format" in body, False)

        config.image_ext_model = "url-model"
        meta = await images._gen_external("game11111111", "a lantern", "scene")
        check("внешний: ветка url скачивает картинку", (tmp / "game11111111" / "images" / meta["file"]).stat().st_size > 0, True)

        config.image_ext_model = "fail-model"
        try:
            await images._gen_external("game11111111", "a lantern", "scene")
            check("внешний: HTTP 400 -> RuntimeError", False, True)
        except RuntimeError as exc:
            check("внешний: HTTP 400 -> RuntimeError с кодом и текстом",
                  "400" in str(exc) and "safety" in str(exc), True)

        config.image_ext_model = "empty-model"
        try:
            await images._gen_external("game11111111", "a lantern", "scene")
            check("внешний: пустой data -> ошибка", False, True)
        except RuntimeError as exc:
            check("внешний: пустой data -> «API не вернул изображение»", "не вернул" in str(exc), True)

        config.image_ext_model = "nothing-model"
        try:
            await images._gen_external("game11111111", "a lantern", "scene")
            check("внешний: без b64/url -> ошибка", False, True)
        except RuntimeError as exc:
            check("внешний: без b64/url -> понятная ошибка", "b64_json" in str(exc), True)

        # ---------- 5. _gen_local через мок-HTTP ----------
        def a1111(request):
            seen["requests"].append({"method": request.method, "path": request.url.path,
                                     "body": json.loads(request.content) if request.content else {}})
            return httpx.Response(200, json={"images": [_PNG]})
        images.httpx = http_shim(a1111)
        from app.config import config as _c
        _saved_sd = _c.sd_base_url
        _c.sd_base_url = "http://fake"
        config.image_style = "pony"
        meta = await images._gen_local("game11111111", "a girl", "portrait")
        body = seen["requests"][-1]["body"]
        check("локальный: префикс Pony в промпте", body.get("prompt", "").startswith("score_9"), True)
        check("локальный: негатив передан", "negative_prompt" in body, True)
        check("локальный: шаги из STYLES", body.get("steps"), images.STYLES["pony"]["steps"])
        check("локальный: origin=local", meta["origin"], "local")
        _c.sd_base_url = _saved_sd

        def a1111_empty(request):
            return httpx.Response(200, json={"images": []})
        images.httpx = http_shim(a1111_empty)
        try:
            await images._gen_local("game11111111", "x", "scene")
            check("локальный: движок занят -> RuntimeError", False, True)
        except RuntimeError as exc:
            check("локальный: движок занят -> подсказка", "занят" in str(exc), True)

        # ---------- 6. health_image('external') ----------
        images.httpx = http_shim(ext_api)
        config.image_ext_model = "gpt-image-1"
        seen["requests"].clear()
        h = await images.health_image("external")
        check("health: внешняя ветка доступна", h.get("ok"), True)
        check("health: только GET /models, без платной генерации",
              [r["method"] + " " + r["path"] for r in seen["requests"]], ["GET /v1/models"])

        def models_401(request):
            return httpx.Response(401, json={"error": {"message": "bad key"}})
        images.httpx = http_shim(models_401)
        h = await images.health_image("external")
        check("health: 401 -> не ok с ошибкой", (h.get("ok"), bool(h.get("error"))), (False, True))
    finally:
        for k, v in saved_cfg.items():
            setattr(config, k, v)
        if saved_env is None:
            os.environ.pop("SKAZITEL_TEST_IMG_KEY", None)
        else:
            os.environ["SKAZITEL_TEST_IMG_KEY"] = saved_env
        images._gen_local, images._gen_external = saved_gen_local, saved_gen_ext
        images.httpx = saved_httpx
        shutil.rmtree(tmp, ignore_errors=True)


asyncio.run(main())

print("\nПРОВАЛОВ: %d" % fails if fails else "\nВсе проверки пройдены")
sys.exit(1 if fails else 0)
