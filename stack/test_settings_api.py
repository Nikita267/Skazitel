# -*- coding: utf-8 -*-
"""Проверка эндпоинтов настроек провайдеров (app/main.py): применение режима
с health-check и откатом, диагностика по веткам, внешние картинки, ошибки.
Поднимается фейковый OpenAI/A1111-совместимый сервер на 127.0.0.1."""
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # StaticFiles в app.main монтирует "app/static" относительно CWD
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse(self, model):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        deltas = [] if model == "empty-model" else [{"content": "связь есть"}]
        for d in deltas:
            self.wfile.write(f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def do_GET(self):
        self._json(200, {"data": [{"id": "fake-model"}]})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path.endswith("/chat/completions"):
            model = body.get("model", "")
            if model == "fail-model":
                self._json(400, {"error": {"message": "rejected by safety system"}})
                return
            self._sse(model)
        elif self.path.endswith("/images/generations"):
            if body.get("model") == "fail-model":
                self._json(400, {"error": {"message": "Content policy violation"}})
            else:
                self._json(200, json.loads(json.dumps({"data": [{"b64_json": _PNG}]})))
        elif self.path.endswith("/sdapi/v1/txt2img"):
            self._json(200, {"images": [_PNG]})
        else:
            self._json(404, {"error": {"message": "not found"}})


srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
FAKE = f"http://127.0.0.1:{PORT}"
DEAD = "http://127.0.0.1:9"  # порт без слушателя

import app.config as cfg  # noqa: E402
import app.main as main_mod  # noqa: E402
import app.storage as storage  # noqa: E402
from app import images  # noqa: E402
from app.llm import llm, provider_chain  # noqa: E402

# config.json на диске не трогаем: пишем во временную папку
SAVES = Path(tempfile.mkdtemp(prefix="skazitel_api_test_"))
_saved_saves_dir = cfg.config.saves_dir
cfg.config.saves_dir = SAVES

_save_calls = {"n": 0}
_real_save_config = main_mod.save_config
main_mod.save_config = lambda c: _save_calls.update(n=_save_calls["n"] + 1)  # noqa: E731

SNAP_KEYS = ["llm_provider", "hybrid_text_primary", "external_base_url", "external_model",
             "llm_model", "image_provider", "hybrid_image_primary", "image_ext_base_url",
             "image_ext_model", "image_ext_size"]
SNAP = {k: getattr(cfg.config, k) for k in SNAP_KEYS}
SNAP_ENV = {cfg.config.api_key_env: os.environ.get(cfg.config.api_key_env),
            cfg.config.image_ext_key_env: os.environ.get(cfg.config.image_ext_key_env)}
SAVED_LOCAL = llm._local

from fastapi.testclient import TestClient  # noqa: E402

client = TestClient(main_mod.app)

passed, failed = 0, 0


def check(name, cond, extra=""):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ok   {name}")
    else:
        failed += 1
        print(f"  FAIL {name} {extra}")


def restore_cfg():
    for k, v in SNAP.items():
        setattr(cfg.config, k, v)
    for k, v in SNAP_ENV.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


try:
    # локальную ногу мастера направляем на фейк (клиент создан на импорте с реальным адресом)
    llm._local = httpx.AsyncClient(base_url=FAKE + "/v1", timeout=httpx.Timeout(30.0, connect=5.0),
                                   headers={"Content-Type": "application/json"})
    cfg.config.llm_model = "good-model"
    cfg.config.sd_base_url = FAKE

    # ---------- T1. откат при мёртвой внешней ноге (текст) ----------
    print("T1 PUT /api/settings/llm: откат")
    restore_cfg()
    os.environ.pop(cfg.config.api_key_env, None)
    _save_calls.update(n=0)
    r = client.put("/api/settings/llm", json={
        "provider": "external", "base_url": DEAD + "/v1", "model": "x", "api_key": "SECRET"})
    j = r.json()
    check("http 200", r.status_code == 200)
    check("applied=False", j.get("applied") is False, str(j))
    check("конфиг откачен: llm_provider", cfg.config.llm_provider == SNAP["llm_provider"])
    check("конфиг откачен: external_base_url", cfg.config.external_base_url == SNAP["external_base_url"])
    check("ключ из env удалён после отката", os.environ.get(cfg.config.api_key_env) is None)
    check("save_config НЕ вызван при откате", _save_calls["n"] == 0, f"вызовов: {_save_calls['n']}")
    check("report.provider = фактический (прежний) режим", j.get("provider") == SNAP["llm_provider"],
          f"got {j.get('provider')!r}")
    check("дружелюбная ошибка", any(w in j.get("error", "") for w in ("ключ", "подключ", "URL", "модель", "ответ")),
          j.get("error", ""))

    os.environ[cfg.config.api_key_env] = "OLD"
    client.put("/api/settings/llm", json={"provider": "external", "base_url": DEAD + "/v1",
                                          "model": "x", "api_key": "NEW"})
    check("старый ключ восстановлен", os.environ.get(cfg.config.api_key_env), "OLD")
    os.environ.pop(cfg.config.api_key_env, None)

    # ---------- T2. успешное применение external (текст) ----------
    print("T2 PUT /api/settings/llm: успех")
    _save_calls.update(n=0)
    r = client.put("/api/settings/llm", json={
        "provider": "external", "base_url": FAKE + "/v1", "model": "good-model", "api_key": "K1"})
    j = r.json()
    check("applied=True", j.get("applied") is True, str(j))
    check("chain [external]", j.get("chain") == ["external"], str(j.get("chain")))
    check("config применён", cfg.config.llm_provider == "external")
    check("save_config вызван 1 раз", _save_calls["n"] == 1, f"вызовов: {_save_calls['n']}")
    s = client.get("/api/settings").json()
    for f in ["llm_provider", "llm_chain", "hybrid_text_primary", "external_base_url",
              "external_model", "has_api_key", "image_provider", "image_chain",
              "hybrid_image_primary", "image_ext_base_url", "image_ext_model",
              "image_ext_size", "has_image_key"]:
        check(f"GET /api/settings содержит {f}", f in s)
    check("has_api_key=True", s.get("has_api_key") is True)

    # ---------- T3. гибрид: цензура (400) на внешней -> отвечает локальная ----------
    print("T3 фолбэк текста external->local")
    r = client.put("/api/settings/llm", json={
        "provider": "hybrid", "base_url": FAKE + "/v1", "model": "fail-model",
        "hybrid_primary": "external"})
    j = r.json()
    check("hybrid применён", j.get("applied") is True and j.get("chain") == ["external", "local"], str(j))
    d = client.post("/api/diag/llm").json()
    check("diag: ok (фолбэк сработал)", d.get("ok") is True, str(d))
    check("diag: answered_by=local", d.get("answered_by") == "local", str(d))

    # обратное направление: локальная мертва -> внешняя отвечает
    llm_dead = httpx.AsyncClient(base_url=DEAD + "/v1", timeout=httpx.Timeout(5.0, connect=2.0))
    llm._local, cfg.config.hybrid_text_primary = llm_dead, "local"
    cfg.config.external_model = "good-model"
    d = client.post("/api/diag/llm").json()
    check("diag: local->external фолбэк ok", d.get("ok") is True, str(d))
    check("diag: answered_by=external", d.get("answered_by") == "external", str(d))
    llm._local = httpx.AsyncClient(base_url=FAKE + "/v1", timeout=httpx.Timeout(30.0, connect=5.0),
                                   headers={"Content-Type": "application/json"})

    # ---------- T4. картинки: гибрид, внешняя цензурит -> рисует локальная ----------
    print("T4 фолбэк картинок external->local")
    r = client.put("/api/settings/image", json={
        "provider": "hybrid", "base_url": FAKE, "model": "fail-model",
        "hybrid_primary": "external", "size": "1024x1024", "api_key": "IK"})
    j = r.json()
    check("hybrid image применён", j.get("applied") is True and j.get("chain") == ["external", "local"], str(j))
    import asyncio
    meta = asyncio.run(images.generate("apitest000001", "a lantern", "scene"))
    check("нарисовала локальная (origin=local)", meta.get("origin") == "local", str(meta))
    shutil.rmtree(SAVES / "apitest000001", ignore_errors=True)

    # ---------- T5. откат картинок + валидация размера ----------
    print("T5 PUT /api/settings/image: откат и валидация")
    prev_img = cfg.config.image_provider
    os.environ.pop(cfg.config.image_ext_key_env, None)
    _save_calls.update(n=0)
    r = client.put("/api/settings/image", json={
        "provider": "external", "base_url": DEAD, "model": "gpt-image-1", "api_key": "IK2"})
    j = r.json()
    check("applied=False", j.get("applied") is False, str(j))
    check("image_provider откачен", cfg.config.image_provider == prev_img)
    check("ключ картинки удалён", os.environ.get(cfg.config.image_ext_key_env) is None)
    check("report.provider = прежний режим картинок", j.get("provider") == prev_img,
          f"got {j.get('provider')!r}")

    r = client.put("/api/settings/image", json={
        "provider": "external", "base_url": FAKE, "model": "gpt-image-1", "size": "1024х1024"})
    check("кириллическая х в размере -> 400", r.status_code == 400, f"got {r.status_code} {r.text[:120]}")
    r = client.put("/api/settings/image", json={
        "provider": "external", "base_url": FAKE, "model": "gpt-image-1", "size": "huge"})
    check("мусорный размер -> 400", r.status_code == 400, f"got {r.status_code}")

    # ---------- T6. валидация: внешняя нога не настроена ----------
    print("T6 валидация")
    cfg.config.external_base_url, cfg.config.external_model = "", ""
    r = client.put("/api/settings/llm", json={"provider": "external"})
    check("400 когда нет Base URL и модели", r.status_code == 400)
    r = client.put("/api/settings/llm", json={"provider": "hybrid"})
    check("400 для hybrid без внешней ноги", r.status_code == 400)
    cfg.config.external_base_url, cfg.config.external_model = FAKE + "/v1", "good-model"
    r = client.put("/api/settings/llm", json={"provider": "hybrid", "hybrid_primary": "local"})
    check("hybrid по сохранённому конфигу применим", r.json().get("applied") is True, r.text[:200])
    check("chain [local, external]", r.json().get("chain") == ["local", "external"], r.text[:200])

    # ---------- T7. diag/sd по веткам ----------
    print("T7 POST /api/diag/sd")
    cfg.config.image_provider, cfg.config.hybrid_image_primary = "hybrid", "external"
    cfg.config.image_ext_base_url, cfg.config.image_ext_model = FAKE, "gpt-image-1"
    d = client.post("/api/diag/sd").json()
    check("ok", d.get("ok") is True, str(d)[:200])
    check("две ветки в отчёте", len(d.get("legs") or []) == 2, str(d)[:200])
    check("превью локальной ветки", bool(d.get("preview")))

    # ---------- T8. ошибка обеих веток на эндпоинте картинки ----------
    print("T8 POST /api/games/{id}/image: отказ обеих веток")
    gid = "aaaa1111bbbb"
    game = {"id": gid, "title": "t", "setting": {"name": "x", "description": ""},
            "mode": "classic", "length": "normal", "character": None, "messages": [],
            "quests": [], "xp": 0, "chronicle": "", "sampler": {}, "authors_note": "",
            "images": [], "lore": [], "created_at": "", "updated_at": ""}
    storage.save(game)

    async def fake_translate(text):
        return "en"

    async def broken_generate(g, p, m):
        raise images.ImageGenError("ни одна ветка не нарисовала — external: HTTP 400 | local: занят")

    saved_tr, saved_gen = main_mod.translate_scene, images.generate
    main_mod.translate_scene, images.generate = fake_translate, broken_generate
    try:
        try:
            r = client.post(f"/api/games/{gid}/image", json={"mode": "custom", "prompt": "фонарь"})
            check("обе ветки упали -> 502 (не 500)", r.status_code == 502, f"got {r.status_code}")
            check("тело ошибки содержит сводку веток", "ни одна ветка" in r.json().get("detail", ""),
                  r.text[:160])
        except Exception as exc:  # до фикса ImageGenError вылетает как 500
            check("обе ветки упали -> 502 (не 500)", False, f"необработанное {type(exc).__name__}")
    finally:
        main_mod.translate_scene, images.generate = saved_tr, saved_gen

    # ---------- T9. лорбук: пришпиленные записи ----------
    print("T9 PUT /lore: pinned")
    storage.save(game)
    r = client.put(f"/api/games/{gid}/lore", json={"lore": [
        {"title": "Король мёртв", "keywords": ["король"], "content": "трон пуст", "pinned": True,
         "portrait": "npc_123456_abc123.png"},
        {"title": "Таверна", "keywords": ["таверна"], "content": "место встреч"}]})
    j = r.json()
    check("PUT /lore сохраняет pinned", [e.get("pinned") for e in j] == [True, False], str(j)[:160])
    check("PUT /lore не стирает портрет НПС", j[0].get("portrait") == "npc_123456_abc123.png", str(j[0])[:160])
    g = client.get(f"/api/games/{gid}").json()
    check("GET игры отдаёт pinned в лоре", g["lore"][0].get("pinned") is True, str(g.get("lore"))[:160])
    check("GET игры: обе записи на месте", len(g["lore"]) == 2)

    print(f"\nИтог: ok={passed} FAIL={failed}")
finally:
    restore_cfg()
    cfg.config.saves_dir = _saved_saves_dir
    main_mod.save_config = _real_save_config
    llm._local = SAVED_LOCAL
    shutil.rmtree(SAVES, ignore_errors=True)
    srv.shutdown()
sys.exit(1 if failed else 0)
