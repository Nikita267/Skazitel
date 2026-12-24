# -*- coding: utf-8 -*-
"""Опорный портрет героя (сцена 3, пункт 3): любая картинка партии назначается опорной, и новые
ПОРТРЕТЫ героя локальная ветка рисует через /sdapi/v1/img2img с оглядкой на неё.

Сцены опора не трогает: живой замер 24.12.2026 (KoboldCpp 1.125.1, Z-Image и Qwen-Image) —
img2img переносит внешность только вместе с композицией опоры: до силы 0,65 это тот же
портрет, с 0,75 — уже другой человек. Внешний API опору не получает (только промпт).
Здесь же проверка ответа движка: пустая строка вместо картинки — не пустой файл на диске.
Запуск: python stack/test_ref_portrait.py (движок не нужен)."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

from app import config, images, storage  # noqa: E402
import app.games as games_mod  # noqa: E402
import app.main as m  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


TMP = Path(tempfile.mkdtemp(prefix="sf_ref_"))
_SNAP = {"saves_dir": config.config.saves_dir, "image_provider": config.config.image_provider}
config.config.saves_dir = TMP
config.config.image_provider = "local"   # цепочка художника — только локальная ветка

_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
PNG = base64.b64decode(_PNG)
GID = "aaaa1111bbbb"
MODE: dict = {"img2img": "ok", "txt2img": "ok"}   # ok | empty | 404 — как отвечает движок
SEEN: list = []                                   # (путь, тело) запросов к движку
REAL = (images.httpx, images._gen_external, games_mod.translate_scene)
async def fake_translate(text: str) -> str:
    SEEN.append(("/translator", {"text": text}))
    return "TRANSLATED"


games_mod.translate_scene = fake_translate


def handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content or b"{}")
    SEEN.append((request.url.path, body))
    state = MODE["img2img"] if request.url.path.endswith("/img2img") else MODE["txt2img"]
    if state == "404":
        return httpx.Response(404, text="not found")
    if state == "empty":     # как настоящий движок с битой опорной картинкой: 200 и пустая строка
        return httpx.Response(200, json={"images": [""]})
    return httpx.Response(200, json={"images": [_PNG]})


def http_shim(handler_):
    def factory(timeout=None, headers=None, **kw):
        return httpx.AsyncClient(transport=httpx.MockTransport(handler_), headers=headers or {},
                                 timeout=timeout or 10.0)
    return SimpleNamespace(Timeout=httpx.Timeout, AsyncClient=factory)


images.httpx = http_shim(handler)


def reset(**modes):
    SEEN.clear()
    MODE.update({"img2img": "ok", "txt2img": "ok"}, **modes)


def img_dir(gid: str = GID) -> Path:
    return config.config.saves_dir / gid / "images"


def files() -> list[str]:
    return sorted(p.name for p in img_dir().glob("*.png")) if img_dir().is_dir() else []


def paths() -> list[str]:
    return [p for p, _ in SEEN if p != "/translator"]


# ---------- generate(): запросы к движку и устойчивость к сбоям ----------


async def _generate() -> dict:
    out: dict = {}
    reset()
    meta = await images.generate(GID, "a portrait of the hero", "portrait", ref_png=PNG)
    out["ref"] = meta
    out["ref_seen"] = list(SEEN)

    reset()
    meta = await images.generate(GID, "a market street", "scene", ref_png=PNG)
    out["scene"] = (meta.get("ref"), paths())

    reset(img2img="404")
    meta = await images.generate(GID, "a portrait", "portrait", ref_png=PNG)
    out["old_engine"] = (meta.get("ref"), meta.get("note"), paths(), files())

    reset(img2img="empty")
    meta = await images.generate(GID, "a portrait", "portrait", ref_png=PNG)
    out["empty_ref"] = (meta.get("ref"), meta.get("note"), paths(), files())

    reset(txt2img="empty")
    before = files()
    try:
        await images.generate(GID, "a lantern", "scene")
        out["empty_txt"] = "no error"
    except images.ImageGenError as exc:
        out["empty_txt"] = ("ImageGenError", str(exc)[:80], files() == before)
    except Exception as exc:  # noqa: BLE001
        out["empty_txt"] = ("другая ошибка", repr(exc)[:120], files() == before)

    reset()
    # внешняя нога должна быть настроена, иначе гибрид/external вырождаются в локальную
    saved_ext = (config.config.image_ext_base_url, config.config.image_ext_model)
    config.config.image_provider = "external"
    config.config.image_ext_base_url, config.config.image_ext_model = "http://fake/v1", "gpt-image-1"

    async def fake_external(game_id, prompt_en, mode):
        return {"file": f"{mode}_ext.png", "prompt": prompt_en, "mode": mode, "origin": "external", "ts": ""}
    images._gen_external = fake_external
    try:
        meta = await images.generate(GID, "a portrait", "portrait", ref_png=PNG)
    finally:
        config.config.image_provider = "local"
        config.config.image_ext_base_url, config.config.image_ext_model = saved_ext
    out["external"] = (meta.get("origin"), "ref" in meta, paths())
    return out


async def t_generate() -> None:
    out = await _generate()
    meta, seen = out["ref"], out["ref_seen"]
    body = seen[0][1]
    check("опорный портрет: локальная ветка зовёт /sdapi/v1/img2img, txt2img не зовётся",
          [p for p, _ in seen] == ["/sdapi/v1/img2img"], str(seen)[:200])
    check("опорный портрет: опора уходит data:-URL первой в init_images, сила шума — REF_STRENGTH",
          isinstance(body.get("init_images"), list) and len(body["init_images"]) == 1
          and body["init_images"][0] == "data:image/png;base64," + _PNG
          and body["denoising_strength"] == images.REF_STRENGTH, str(body)[:200])
    check("опорный портрет: сила 0,6 — по живому замеру лицо ещё то же, фон уже следует промпту",
          images.REF_STRENGTH == 0.6, str(images.REF_STRENGTH))
    check("опорный портрет: остальные параметры — как у txt2img (стиль, негатив, шаги, размер)",
          {k: v for k, v in body.items() if k not in ("init_images", "denoising_strength")}
          == {"prompt": images.STYLES.get(config.config.image_style, images.STYLES["zimage"])["prefix"] + "a portrait of the hero",
              "negative_prompt": images.STYLES.get(config.config.image_style, images.STYLES["zimage"])["neg"],
              "steps": images.STYLES.get(config.config.image_style, images.STYLES["zimage"])["steps"],
              "cfg_scale": images.STYLES.get(config.config.image_style, images.STYLES["zimage"])["cfg"],
              "width": config.config.image_width, "height": config.config.image_height,
              "sampler_name": images.STYLES.get(config.config.image_style, images.STYLES["zimage"])["sampler"]},
          str(body)[:300])
    check("опорный портрет: картинка сохранена на диск байт в байт, в метаданных пометка «по опоре»",
          (img_dir() / meta["file"]).read_bytes() == PNG and meta["ref"] == "used"
          and meta["origin"] == "local" and meta["mode"] == "portrait" and meta["file"].startswith("portrait_"),
          str(meta))
    check("сцена: опора не используется — обычный txt2img, пометки нет",
          out["scene"] == (None, ["/sdapi/v1/txt2img"]), str(out["scene"]))
    check("старый движок без img2img: обычный портрет с пометкой и пояснением",
          out["old_engine"][0] == "skipped" and "опор" in (out["old_engine"][1] or "")
          and out["old_engine"][2] == ["/sdapi/v1/img2img", "/sdapi/v1/txt2img"] and len(out["old_engine"][3]) == 3,
          str(out["old_engine"]))
    check("движок ответил пустой строкой на img2img: обычный портрет с пометкой, пустого файла нет",
          out["empty_ref"][0] == "skipped" and out["empty_ref"][2][-1] == "/sdapi/v1/txt2img"
          and all((img_dir() / f).stat().st_size == len(PNG) for f in files()), str(out["empty_ref"])[:200])
    check("движок ответил пустой строкой на txt2img: сбой ветки, пустого файла на диске нет",
          out["empty_txt"][0] == "ImageGenError" and out["empty_txt"][2] is True, str(out["empty_txt"]))
    check("внешний API: опора не передаётся — только промпт, как раньше",
          out["external"] == ("external", False, []), str(out["external"]))


# ---------- эндпоинты ----------


async def _api() -> dict:
    out: dict = {}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=m.app), base_url="http://t") as ac:
        g = storage.new_game("Опора", "dark_fantasy", "", "classic", "normal")
        gid = g["id"]
        g["character"] = {"name": "Арина", "race": "человек", "class": "следопыт", "anchor": "young woman, auburn braids",
                          "appearance": "", "personality": "", "stats": {k: 10 for k in ("str", "dex", "con", "int", "wis", "cha")},
                          "hp": 20, "max_hp": 20, "inventory": [], "abilities": [], "gold": 0}
        g["messages"] = [{"role": "assistant", "content": "Арина у костра.", "ts": "1"}]
        g["images"] = [{"file": "portrait_120000_ab12cd.png", "prompt": "p", "mode": "portrait", "origin": "local", "ts": ""}]
        img_dir(gid).mkdir(parents=True, exist_ok=True)
        # опора обязана совпадать с размером картинок: заголовок PNG «растягиваем» до config.image_* (движок её не декодирует)
        import struct
        PNG_OK = PNG[:16] + struct.pack(">II", config.config.image_width, config.config.image_height) + PNG[20:]
        (img_dir(gid) / "portrait_120000_ab12cd.png").write_bytes(PNG_OK)
        storage.save(g)
        gid = g["id"]
        out["gid"] = gid

        r = await ac.put(f"/api/games/{gid}/ref-portrait", json={"file": "portrait_120000_ab12cd.png"})
        out["set"] = (r.status_code, r.json(), storage.load(gid).get("ref_portrait"))
        r = await ac.put(f"/api/games/{gid}/ref-portrait", json={"file": "portrait_999999_zzzzzz.png"})
        out["unknown"] = r.status_code
        r = await ac.put(f"/api/games/{gid}/ref-portrait", json={"file": "../../etc/passwd"})
        out["evil"] = (r.status_code, storage.load(gid).get("ref_portrait"))
        r = await ac.put(f"/api/games/000000000000/ref-portrait", json={"file": ""})
        out["no_game"] = r.status_code

        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "portrait"})
        out["portrait"] = (r.status_code, r.json().get("ref"), r.json().get("notice"), paths())
        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "scene"})
        out["scene"] = (r.status_code, r.json().get("ref"), paths())

        reset(img2img="404")
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "portrait"})
        out["fallback"] = (r.status_code, r.json().get("ref"), r.json().get("notice"), paths())
        out["fallback_saved"] = [im.get("ref") for im in storage.load(gid)["images"]]

        (img_dir(gid) / "portrait_120000_ab12cd.png").unlink()   # файл пропал, а опора в сейве осталась
        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "portrait"})
        out["gone"] = (r.status_code, paths())

        # движок не масштабирует опору (встаёт в центр холста с полями): другой размер — без опоры
        (img_dir(gid) / "portrait_120000_ab12cd.png").write_bytes(PNG[:16] + (2).to_bytes(4, "big") + PNG[20:])
        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "portrait"})
        out["size"] = (r.status_code, paths(), r.json().get("notice"))
        # внешний API может отдать не PNG, хотя файл и назван .png
        (img_dir(gid) / "portrait_120000_ab12cd.png").write_bytes(b"not a png at all, really")
        reset()
        r = await ac.post(f"/api/games/{gid}/image", json={"mode": "portrait"})
        out["notpng"] = (r.status_code, paths(), r.json().get("notice"))

        r = await ac.put(f"/api/games/{gid}/ref-portrait", json={"file": ""})
        out["clear"] = (r.status_code, r.json(), "ref_portrait" in storage.load(gid))
    return out


async def t_api() -> None:
    out = await _api()
    ref = "portrait_120000_ab12cd.png"
    check("назначение: картинка из партии становится опорной и хранится в сейве",
          out["set"] == (200, {"ref_portrait": ref}, ref), str(out["set"]))
    check("назначение: чужого файла и пути за пределами партии не принимаем (404), опора не меняется",
          out["unknown"] == 404 and out["evil"] == (404, ref) and out["no_game"] == 404,
          str((out["unknown"], out["evil"], out["no_game"])))
    check("портрет по кнопке: рисуется через img2img с опорой, без уведомлений",
          out["portrait"] == (200, "used", None, ["/sdapi/v1/img2img"]), str(out["portrait"]))
    check("сцена: назначленная опора не используется",
          out["scene"] == (200, None, ["/sdapi/v1/txt2img"]), str(out["scene"]))
    check("портрет по кнопке: движок не смог по опоре — обычный портрет, игроку понятное уведомление, пометка в сейве",
          out["fallback"][0] == 200 and out["fallback"][1] == "skipped" and "опор" in (out["fallback"][2] or "")
          and out["fallback"][3][-1] == "/sdapi/v1/txt2img" and out["fallback_saved"][-1] == "skipped",
          str(out["fallback"])[:300])
    check("файл опоры пропал с диска: портрет рисуется обычным путём, без ошибки",
          out["gone"] == (200, ["/sdapi/v1/txt2img"]), str(out["gone"]))
    check("опора другого размера: движок её не масштабирует — обычный портрет и уведомление с размерами",
          out["size"][0] == 200 and out["size"][1] == ["/sdapi/v1/txt2img"]
          and "размер" in (out["size"][2] or "") and str(config.config.image_width) in out["size"][2], str(out["size"]))
    check("опора не в PNG (так бывает у внешнего API): обычный портрет и уведомление",
          out["notpng"][0] == 200 and out["notpng"][1] == ["/sdapi/v1/txt2img"] and "PNG" in (out["notpng"][2] or ""),
          str(out["notpng"]))
    check("снятие опоры: пустой файл очищает её",
          out["clear"] == (200, {"ref_portrait": None}, False), str(out["clear"]))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        asyncio.run(t_generate())
        asyncio.run(t_api())
    finally:
        images.httpx, images._gen_external, games_mod.translate_scene = REAL
        config.config.saves_dir = _SNAP["saves_dir"]
        config.config.image_provider = _SNAP["image_provider"]
        shutil.rmtree(TMP, ignore_errors=True)
    print("\n" + ("ПРОВАЛОВ: %d" % FAIL if FAIL else "Все проверки пройдены") + f" (ok={PASS})")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
