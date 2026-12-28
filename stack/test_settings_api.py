# -*- coding: utf-8 -*-
"""Проверка эндпоинтов настроек провайдеров (app/main.py): применение режима
с health-check и откатом, диагностика по веткам, внешние картинки, ошибки.
Поднимается фейковый OpenAI/A1111-совместимый сервер на 127.0.0.1."""
import json
import os
import re
import shutil
import subprocess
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
        if self.path.endswith("/api/extra/version"):
            # как KoboldCpp 1.125.1: возможности движка — версия, художник, админ-API (0|1|2), голос
            caps = {"result": "KoboldCpp", "version": ENG.get("version", "1.125.1"), "llm": True,
                    "txt2img": bool(ENG.get("txt2img", True)), "vision": False,
                    "tts": bool(ENG.get("tts")), "transcribe": bool(ENG.get("stt"))}
            if ENG.get("admin_key", True):   # поле admin появилось не сразу: старые движки его не отдают
                caps["admin"] = 1 if ENG["admin"] else 0
            self._json(200, caps)
            return
        if self.path.endswith("/api/admin/list_options"):
            # как настоящий движок: 200 всегда, без админ-API — просто пустой список
            self._json(200, ["skazitel.kcpps"] if ENG["admin"] else [])
            return
        if self.path.endswith("/api/v1/model"):
            # реальный формат koboldcpp: "koboldcpp/<имя-без-.gguf>"
            self._json(200, {"result": "koboldcpp/" + ENG["model"].rsplit(".", 1)[0]})
            return
        if self.path.endswith("/model"):
            # как настоящий движок: просто /v1/model не существует
            self.send_response(404)
            self.end_headers()
            return
        if self.path.endswith("/api/extra/perf"):
            # как KoboldCpp 1.125.1: idle = 0, пока модель отвечает; queue — ждущие запросы
            if not ENG.get("perf", True):   # старый движок без этого маршрута
                self.send_response(404)
                self.end_headers()
                return
            self._json(200, {"idle": ENG.get("idle", 1), "queue": ENG.get("queue", 0),
                             "total_gens": 1, "total_img_gens": 0})
            return
        if self.path.endswith("/api/extra/generate/check"):
            # как настоящий движок: текст последней генерации лежит здесь до следующей
            self._json(200, {"results": [{"text": ENG.get("last_text", "")}]})
            return
        if self.path.endswith("/sdapi/v1/progress"):
            self._json(200, {"progress": ENG.get("sd_progress", 0.0), "eta_relative": 0.0})
            return
        if self.path.endswith("/models"):
            # каталог в духе OpenRouter: у моделей есть output_modalities
            self._json(200, {"data": [
                {"id": "fake-model", "name": "Fake Model",
                 "architecture": {"output_modalities": ["text"]}},
                {"id": "vendor/img-model", "name": "Vendor Image",
                 "architecture": {"output_modalities": ["text", "image"]}},
            ]})
            return
        self._json(200, {"data": [{"id": "fake-model"}]})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        SEEN["last_headers"] = {k: self.headers.get(k) for k in
                                ("Authorization", "HTTP-Referer", "X-Title")}
        SEEN["last_path"] = self.path
        SEEN["last_body_keys"] = sorted(body.keys())
        if self.path.endswith("/api/admin/reload_config"):
            if not ENG["admin"]:
                self._json(404, {"error": {"message": "admin api disabled"}})
                return
            ENG["reloads"].append(body)
            ENG["model"] = ENG.pop("next_model", ENG["model"])  # имитация загрузки
            self._json(200, {"success": True})
            return
        if self.path.endswith("/api/extra/tts"):
            if not ENG.get("tts"):
                self._json(503, {"detail": {"msg": "no tts model loaded"}})
                return
            wav = b"RIFF-fake-wav-bytes"
            self.send_response(200)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav)))
            self.end_headers()
            self.wfile.write(wav)
            return
        if self.path.endswith("/api/extra/transcribe"):
            SEEN["stt_body_keys"] = sorted(body.keys())
            self._json(200, {"text": "продиктованное действие"})
            return
        if self.path.endswith("/chat/completions"):
            model = body.get("model", "")
            if model == "fail-model":
                self._json(400, {"error": {"message": "rejected by safety system"}})
                return
            self._sse(model)
        elif self.path.endswith("/images"):
            # диалект OpenRouter: собственный POST /images
            if body.get("model") == "path-model":
                self._json(404, {"error": {"message": "no such route"}})
            else:
                self._json(200, {"data": [{"b64_json": _PNG}]})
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
SEEN = {"last_headers": {}, "last_path": "", "last_body_keys": []}  # что фейк получил последним POST-ом
# фейковый «движок»: админ-API koboldcpp (смена моделей без рестарта)
ENG = {"model": "qwen3-30b-a3b-q4_k_m.gguf", "admin": True, "reloads": []}

import app.config as cfg  # noqa: E402
import app.main as main_mod  # noqa: E402
import app.turn as turn_mod   # noqa: E402 — патчи конвейера хода
import app.settings as settings_mod   # noqa: E402 — патч сохранения конфига
import app.mp as mp_mod   # noqa: E402 — раунды решаются здесь
import app.storage as storage  # noqa: E402
from app import anchors as anchors_mod, images  # noqa: E402
from app.llm import llm, provider_chain  # noqa: E402

# config.json на диске не трогаем: пишем во временную папку
SAVES = Path(tempfile.mkdtemp(prefix="skazitel_api_test_"))
_saved_saves_dir = cfg.config.saves_dir
cfg.config.saves_dir = SAVES

# реальные stack/models_pick.json и skazitel.kcpps тоже не трогаем: выгрузка
# моделей по веткам внешних API пишет в оба — уводим на временный остров
import app.models_detect as md_glob  # noqa: E402
_md_island = Path(tempfile.mkdtemp(prefix="skazitel_md_test_"))
_saved_md_glob = (md_glob.MODELS_DIR, md_glob.PICK_PATH)
md_glob.MODELS_DIR = _md_island
md_glob.PICK_PATH = _md_island / "models_pick.json"

_save_calls = {"n": 0}
# патчим save_config во всех доменах, вызывающих его: иначе движок/настройки
# пишут РЕАЛЬНЫЙ config.json во время тестов
import app.engine as _eng_mod  # noqa: E402
# koboldcpp.exe --help исполняется около 15 с (успевает прощупать видеокарты): чтобы первый
# опрос статуса не запускал настоящую проверку в фоне, состояние кэша в наборе задаём явно
_eng_mod._EXE_ADMIN.update(done=True, ok=True)
_real_save_config = settings_mod.save_config
def _fake_save_config(c):  # noqa: E301
    _save_calls.update(n=_save_calls["n"] + 1)
for _mod in (settings_mod, _eng_mod):
    _mod.save_config = _fake_save_config

SNAP_KEYS = ["llm_provider", "hybrid_text_primary", "external_base_url", "external_model",
             "external_kind", "llm_model", "image_provider", "hybrid_image_primary",
             "image_ext_base_url", "image_ext_model", "image_ext_size", "image_ext_kind"]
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
        "hybrid_primary": "external", "size": "1024x1024", "api_key": "IK",
        "ext_kind": "openai"})   # детерминизм: реальный config.json может хранить openrouter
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

    async def broken_generate(g, p, m, **queue_kw):   # kind/label/job_id — параметры очереди картинок
        raise images.ImageGenError("ни одна ветка не нарисовала — external: HTTP 400 | local: занят")

    # эндпоинт /image живёт в app/games.py — патчим его биндинг переводчика
    import app.games as games_mod8
    saved_tr, saved_gen = games_mod8.translate_scene, images.generate
    games_mod8.translate_scene, images.generate = fake_translate, broken_generate
    try:
        try:
            r = client.post(f"/api/games/{gid}/image", json={"mode": "custom", "prompt": "фонарь"})
            check("обе ветки упали -> 502 (не 500)", r.status_code == 502, f"got {r.status_code}")
            check("тело ошибки содержит сводку веток", "ни одна ветка" in r.json().get("detail", ""),
                  r.text[:160])
        except Exception as exc:  # до фикса ImageGenError вылетает как 500
            check("обе ветки упали -> 502 (не 500)", False, f"необработанное {type(exc).__name__}")
    finally:
        games_mod8.translate_scene, images.generate = saved_tr, saved_gen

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

    # ---------- T10. автобэкапы сейвов ----------
    print("T10 автобэкапы сейвов")
    import app.storage as storage_mod
    g1 = dict(game); g1["title"] = "версия-1"; storage.save(g1)
    g2 = dict(game); g2["title"] = "версия-2"; storage.save(g2)
    bdir = SAVES / gid / "backups"
    files = sorted(bdir.glob("save_*.json"))
    check("бэкап прошлой версии появляется", len(files) >= 1, str(list(bdir.iterdir()))[:200])
    backed = json.loads(files[-1].read_text(encoding="utf-8")) if files else {}
    check("в бэкапе — прошлая версия партии", backed.get("title"), "версия-1")
    old_keep = storage_mod.BACKUP_KEEP
    storage_mod.BACKUP_KEEP = 2
    for i in range(3, 8):
        gN = dict(game); gN["title"] = f"версия-{i}"; storage.save(gN)
    n = len(list(bdir.glob("save_*.json")))
    check("хранится не больше BACKUP_KEEP копий", 1 <= n <= 2, f"копий: {n}")
    storage_mod.BACKUP_KEEP = old_keep
    check("текущий файл — последняя версия",
          json.loads((SAVES / f"{gid}.json").read_text(encoding="utf-8"))["title"], "версия-7")

    # ---------- T11. библиотека героев ----------
    print("T11 библиотека героев")
    hero_sheet = {"name": "Лэн", "race": "эльф", "class": "следопыт",
                  "appearance": "тёмные волосы", "stats": {"str": 10, "dex": 16, "con": 12,
                                                           "int": 12, "wis": 14, "cha": 10},
                  "inventory": ["лук"], "abilities": ["стрельба"]}
    r = client.post("/api/heroes", json={"character": hero_sheet})
    j = r.json()
    check("сохранение героя в библиотеку", r.status_code == 200 and len(j.get("id", "")) == 12, str(j)[:160])
    hid = j.get("id", "")
    r = client.get("/api/heroes")
    lst = r.json()
    check("список героев отдаёт лист", any(h.get("id") == hid and h.get("character", {}).get("name") == "Лэн"
                                           for h in lst), str(lst)[:200])
    r = client.post("/api/heroes", json={"character": {}})
    check("пустой лист героя отклонён", r.status_code == 400, f"got {r.status_code}")
    r = client.delete(f"/api/heroes/{hid}")
    check("удаление героя", r.json().get("ok") is True, r.text[:120])
    check("после удаления списка пуст",
          [h for h in client.get("/api/heroes").json() if h["id"] == hid] == [])

    # ---------- T12. импорт/экспорт карточки мира ----------
    print("T12 импорт и экспорт карточки")
    r = client.post("/api/import/card", json={"card": {
        "title": "Аркхейм", "description": "Город на скале над морем туманов, где светят маяки",
        "mode": "novel",
        "lore": [{"title": "Аркхейм", "content": "город на скале", "pinned": True},
                 {"title": "Маяки", "keywords": ["маяк"], "content": "не гаснут никогда"}]}})
    j = r.json()
    check("карточка -> новая партия", r.status_code == 200 and j.get("setting", {}).get("name") == "Аркхейм"
          and j.get("mode") == "novel", str(j)[:200])
    cid = j.get("id", "")
    g = client.get(f"/api/games/{cid}").json()
    check("лор из карточки в партии (2 записи, pinned сохранён)",
          len(g.get("lore", [])) == 2 and g["lore"][0].get("pinned") is True, str(g.get("lore"))[:200])
    r = client.get(f"/api/games/{cid}/export/card")
    card = r.json()
    check("экспорт карточки: title/description/lore",
          card.get("title") == "Аркхейм" and "скале" in card.get("description", "")
          and len(card.get("lore", [])) == 2, str(card)[:200])
    r = client.post("/api/import/card", json={"card": {"title": "x", "description": "мало"}})
    check("карточка без описания -> 400", r.status_code == 400, f"got {r.status_code}")

    # кривые карточки: 400 с объяснением, а не 500
    for bad, why in [
        ({"title": "М", "description": "нормальное описание мира", "lore": "заметки"}, "lore-строка"),
        ({"title": "М", "description": "нормальное описание мира", "lore": {"a": 1}}, "lore-словарь"),
        ({"title": "М", "description": "нормальное описание мира", "lore": 5}, "lore-число"),
        ({"title": None, "description": "нормальное описание мира"}, "title=null"),
    ]:
        r = client.post("/api/import/card", json={"card": bad})
        check(f"кривая карточка ({why}) -> 400 с пояснением",
              r.status_code == 400 and ("lore" in r.json().get("detail", "") or
                                        "title" in r.json().get("detail", "")),
              f"got {r.status_code}: {r.text[:100]}")
    # список строк — валидная форма: мусор пропускается, партия создаётся без лора
    r = client.post("/api/import/card", json={"card": {"title": "М", "description": "нормальное описание мира",
                                                       "lore": ["факт", "ещё"]}})
    check("список строк -> 200, мусор лора пропущен",
          r.status_code == 200 and r.json().get("lore") == [], r.text[:120])
    # keywords=null и мусорная запись не роняют импорт
    r = client.post("/api/import/card", json={"card": {"title": "Мир", "description": "описание мира тут",
        "lore": [{"title": "а", "content": "б", "keywords": None}, "мусор", {"nope": 1}]}})
    check("keywords=null и мусор в списке -> импорт жив, взяты валидные",
          r.status_code == 200 and len(r.json().get("lore", [])) == 1, r.text[:150])
    # лорбук внешнего формата: {"entries": {...}}
    r = client.post("/api/import/card", json={"card": {"title": "Эльдория", "description": "описание мира тут",
        "lore": {"entries": {"0": {"title": "Эльдория", "content": "королевство"},
                             "1": {"title": "Тень", "content": "гильдия"}}}}})
    j = r.json()
    check("ST-ворлдбук entries -> записи импортированы",
          r.status_code == 200 and len(j.get("lore", [])) == 2, str(j.get("lore"))[:150])
    # испорченный сейв не роняет экспорт карточки
    broken = dict(game); broken["lore"] = "испорчено"
    storage.save(broken)
    r = client.get(f"/api/games/{gid}/export/card")
    check("экспорт карточки переживает испорченный lore в сейве",
          r.status_code == 200 and r.json().get("lore") == [], r.text[:120])

    # ---------- T13. атомарная запись и гонка портрета НПС ----------
    print("T13 атомарность сейвов и гонка портрета")
    import asyncio as _aio
    gA = dict(game); gA["title"] = "атомно"; storage.save(gA)
    leftovers = [str(p) for p in SAVES.rglob("*.tmp")]
    check("временных файлов после записи не остаётся", leftovers == [], str(leftovers))
    check("сейв после записи читается", (storage.load(gid) or {}).get("title"), "атомно")

    # гонка: за время рисования портрета партия изменилась —
    # задача должна вписать только портрет в СВЕЖУЮ копию, не воскрешая старую
    def make_portrait_case(mutate_during_gen, expect):
        gP = dict(game)
        gP["messages"] = []
        gP["lore"] = [{"title": "Фугаку", "keywords": ["фугаку"], "content": "существо", "enabled": True}]
        storage.save(gP)

        async def slow_anchor(who):
            # портрет НПС начинается с описания-якоря (мастер сочиняет его дольше всех):
            # параллельный ход случается, пока мастер думает
            fresh = storage.load(gid)
            mutate_during_gen(fresh)
            storage.save(fresh)
            return "en"

        async def fake_gen(g, p, mode="scene", **queue_kw):   # kind/label — очередь портрета НПС
            return {"file": "npc_000000_x.png", "prompt": p, "mode": mode, "origin": "local", "ts": ""}

        saved_anchor, saved_gen = anchors_mod.generate_anchor, images.generate
        anchors_mod.generate_anchor, images.generate = slow_anchor, fake_gen
        try:
            _aio.run(turn_mod._npc_portrait(gid, "Фугаку"))
        finally:
            anchors_mod.generate_anchor, images.generate = saved_anchor, saved_gen
        after = storage.load(gid) or {}
        return expect(after)

    ok_case = make_portrait_case(
        lambda f: f["messages"].append({"role": "user", "content": "параллельный ход", "ts": ""}),
        lambda a: len(a.get("messages", [])) == 1
                  and (a.get("lore") or [{}])[0].get("portrait") == "npc_000000_x.png")
    check("портрет вписан в свежий сейв, параллельный ход не потерян", ok_case, "")

    gone_case = make_portrait_case(
        lambda f: f.update(lore=[]),
        lambda a: a.get("lore", []) == [])
    check("запись, удалённая за время генерации, не воскрешается", gone_case, "")

    # ---------- T14. прокачка: уровни и трата очков ----------
    print("T14 прокачка")
    from app.main import _level_for_xp
    check("уровень 1 при 0 xp", _level_for_xp(0), 1)
    check("уровень 2 ровно на 100", _level_for_xp(100), 2)
    check("граница 299/300", (_level_for_xp(299), _level_for_xp(300)), (2, 3))
    check("уровень 5 на 1000", _level_for_xp(1000), 5)
    r = client.post(f"/api/games/{cid}/character", json={"character": hero_sheet})
    check("герой создан в партии", r.status_code == 200 and r.json().get("name"), "Лэн")
    # мастер придумывал героя минутами, партию за это время удалили — не воскрешаем
    # (24.12.2026 живой smoke нашёл в сейвах партию-призрак с готовым героем после удаления)
    import app.games as games14
    g14 = storage.new_game("Призрак", "dark_fantasy", "", "classic", "normal")
    storage.save(g14)                      # new_game только собирает партию — на диск её кладёт save
    gid14 = g14["id"]
    real_gen14 = games14.generate_character

    async def slow_gen14(answers, setting):
        storage.delete(gid14)              # пользователь удалил партию, пока модель думала
        return dict(hero_sheet)

    games14.generate_character = slow_gen14
    try:
        r = client.post(f"/api/games/{gid14}/character", json={"answers": "бывалый моряк"})
    finally:
        games14.generate_character = real_gen14
    check("партию удалили, пока мастер придумывал героя: 404 и без воскрешения",
          (r.status_code, storage.load(gid14)) == (404, None), f"{r.status_code} {str(storage.load(gid14))[:160]}")
    g = storage.load(cid)
    g["character"]["stat_points"] = 2
    storage.save(g)
    r = client.post(f"/api/games/{cid}/spend-stat", json={"stat": "str"})
    j = r.json()
    check("трата очка: стата выросла, очко списано",
          r.status_code == 200 and j["stats"]["str"] == 11 and j["stat_points"] == 1, str(j)[:160])
    r = client.post(f"/api/games/{cid}/spend-stat", json={"stat": "luck"})
    check("неизвестная стата -> 400", r.status_code == 400, f"got {r.status_code}")
    g = storage.load(cid)
    g["character"]["stat_points"] = 0
    storage.save(g)
    r = client.post(f"/api/games/{cid}/spend-stat", json={"stat": "dex"})
    check("нет очков -> 400", r.status_code == 400, f"got {r.status_code}")

    # ---------- T15. управление квестами ----------
    print("T15 квесты")
    r = client.put(f"/api/games/{cid}/quests", json={"quests": [
        {"title": "Найти маяк", "status": "done", "note": "найден"},
        {"title": "", "status": "active"},
        {"title": "Спастись", "status": "чушь"},
        {"title": "  Спасти кота  ", "note": "x" * 500}]})
    j = r.json()
    check("квесты: пустой заголовок отброшен, статус нормализован, поля обрезаны",
          len(j) == 3 and j[1]["status"] == "active" and j[2]["title"] == "Спасти кота"
          and len(j[2]["note"]) <= 200, str(j)[:200])
    check("квесты в партии после PUT", client.get(f"/api/games/{cid}").json()["quests"], j)

    # ---------- T16. редактор инвентаря ----------
    print("T16 инвентарь")
    r = client.put(f"/api/games/{cid}/inventory", json={"items": [
        "  лук ", "лук", "", "стрелы", "x" * 200, 5]})
    j = r.json()
    check("инвентарь: обрезка/дедуп/чистка",
          j["items"][:3] == ["лук", "стрелы", "x" * 60], str(j)[:160])
    check("инвентарь сохранён в партии",
          (storage.load(cid)["character"]["inventory"] == j["items"]), True)

    # ---------- T17. свайпы/откаты не фармят прогрессию ----------
    print("T17 свайпы и откаты прогрессии")

    def game_shell(gid, mode="classic", hp=10, xp=90):
        return {"id": gid, "title": "t", "setting": {"name": "x", "description": ""},
                "mode": mode, "length": "normal",
                "character": {"name": "Герой", "race": "чел", "class": "воин",
                              "stats": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10},
                              "hp": hp, "max_hp": 15, "gold": 0, "inventory": [], "abilities": []},
                "messages": [], "quests": [], "xp": xp, "chronicle": "", "sampler": {},
                "authors_note": "", "images": [], "lore": [], "created_at": "", "updated_at": ""}

    # сентинели: фейк обязан прорезаться в конвейер — иначе патч промахнулся
    # биндингом, а gm-обёртки молча вернули дефолты (урок расщепления)
    t13_calls = {"stream": 0, "decide": 0, "state": 0}

    async def fake_stream(*a, **kw):
        t13_calls["stream"] += 1
        yield "Мастер отвечает."

    async def fake_decide(history, action):
        t13_calls["decide"] += 1
        return {"needs_check": False, "stat": "dex", "dc": 10, "reason": ""}

    async def fake_choices(*a, **kw):
        return []

    def make_extract(**st):
        async def _ext(narrative):
            t13_calls["state"] += 1
            return dict(st)
        return _ext

    saved = (main_mod.llm.chat_stream, turn_mod.decide_check, turn_mod.extract_state, turn_mod.generate_choices)
    main_mod.llm.chat_stream = fake_stream
    turn_mod.decide_check = fake_decide
    turn_mod.generate_choices = fake_choices
    try:
        # ход через порог уровня
        gid2 = "bbbb2222cccc"
        storage.save(game_shell(gid2))
        turn_mod.extract_state = make_extract(xp_award=50, hp_change=-5)
        r = client.post(f"/api/games/{gid2}/turn", json={"action": "иду вперёд"})
        g = storage.load(gid2)
        check("ход: xp и уровень начислены", (g["xp"], g["character"].get("level"), g["character"]["hp"]),
              (140, 2, 8))
        check("снапшот состояния хранится в сообщении", bool(g["messages"][-1].get("state_before")), True)

        # свайп: старый вариант откатывается, новый начисляется один раз
        turn_mod.extract_state = make_extract(xp_award=50, hp_change=-5)
        client.post(f"/api/games/{gid2}/regenerate")
        g = storage.load(gid2)
        check("свайп не удваивает опыт (140, не 190)", g["xp"], 140)
        check("свайп не удваивает урон/хил уровня",
              (g["character"]["hp"], g["character"].get("level")), (8, 2))

        # rewind возвращает опыт и лист
        client.post(f"/api/games/{gid2}/rewind/0")
        g = storage.load(gid2)
        check("откат истории возвращает xp/уровень/hp",
              (g["xp"], g["character"].get("level"), g["character"]["hp"]), (90, 1, 10))

        # смерть не маскируется хилом уровня
        gid3 = "dddd3333eeee"
        storage.save(game_shell(gid3, hp=2))
        turn_mod.extract_state = make_extract(xp_award=50, hp_change=-10)
        r = client.post(f"/api/games/{gid3}/turn", json={"action": "драться"})
        g = storage.load(gid3)
        check("смерть приходит, несмотря на уровень в тот же ход",
              ("death" in r.text, g["character"]["hp"]), (True, 0))

        # новелла не копит числа
        gid4 = "eeee4444ffff"
        storage.save(game_shell(gid4, mode="novel"))
        turn_mod.extract_state = make_extract(xp_award=50, hp_change=-5)
        client.post(f"/api/games/{gid4}/turn", json={"action": "иду"})
        g = storage.load(gid4)
        check("новелла: опыт не начисляется и уровень не растёт",
              (g["xp"], g["character"].get("level"), g["character"]["hp"]), (90, None, 10))
        check("сентинели: стрим/судья/экстрактор реально вызваны фейками",
              (t13_calls["stream"] >= 4, t13_calls["decide"] >= 4, t13_calls["state"] >= 4),
              str(t13_calls))

        # кап характеристики не съедает очко
        g5 = game_shell("ffff5555aaaa")
        g5["character"]["stats"]["str"] = 20
        g5["character"]["stat_points"] = 1
        storage.save(g5)
        r = client.post("/api/games/ffff5555aaaa/spend-stat", json={"stat": "str"})
        g5 = storage.load("ffff5555aaaa")
        check("кап 20 -> 400, очко не сгорает",
              (r.status_code, g5["character"]["stat_points"], g5["character"]["stats"]["str"]),
              (400, 1, 20))
    finally:
        main_mod.llm.chat_stream, turn_mod.decide_check, turn_mod.extract_state, turn_mod.generate_choices = saved

    # ---------- T18. готовые миры (шаблоны партий) ----------
    print("T18 готовые миры")
    r = client.get("/api/templates")
    tlist = r.json()
    check("шаблоны отдаются списком с полями",
          r.status_code == 200 and len(tlist) >= 5
          and all(("id" in t and "title" in t and "mode" in t and "lore_count" in t) for t in tlist),
          str(tlist)[:160])
    r = client.post("/api/games", json={"template_id": "last_light"})
    j = r.json()
    check("партия из шаблона: сеттинг и лор применены",
          r.status_code == 200 and j["setting"]["name"] == "Последний свет"
          and len(j.get("lore", [])) >= 3, str(j.get("setting"))[:120])
    check("название партии по умолчанию — имя мира", j["title"] == "Последний свет", j["title"])
    check("режим шаблона подставлен (hardcore)", j["mode"] == "hardcore", j["mode"])
    r = client.post("/api/games", json={"template_id": "velvet_court", "mode": "classic",
                                        "title": "Своя партия"})
    j = r.json()
    check("явный режим перекрывает шаблон, своё название живёт",
          (j["mode"], j["title"]) == ("classic", "Своя партия"), str((j["mode"], j["title"]))[:80])
    r = client.post("/api/games", json={"template_id": "no-such"})
    check("неизвестный шаблон -> 400", r.status_code == 400, r.status_code)

    # ---------- T19. избранное и статус партии ----------
    print("T19 избранное и статусы")
    gid = "a1b2c3d4e5f6"
    storage.save(game_shell(gid))
    r = client.put(f"/api/games/{gid}/favorite", json={"favorite": True})
    check("избранное ставится", (r.status_code, r.json().get("favorite")) == (200, True))
    listed = client.get("/api/games").json()
    check("флаг виден в списке партий",
          next((g["favorite"] for g in listed if g["id"] == gid), None), True)
    r = client.put(f"/api/games/{gid}/finish", json={"finished": True})
    j = r.json()
    check("партия завершается, достижение приходит в ответе",
          (r.status_code, j.get("status"),
           any(a["id"] == "first_finish" for a in j.get("achievements", [])))
          == (200, "finished", True), str(j)[:160])
    check("статус виден в списке",
          next((g["status"] for g in client.get("/api/games").json() if g["id"] == gid), None),
          "finished")
    r = client.put(f"/api/games/{gid}/finish", json={"finished": False})
    check("партию можно вернуть в игру", (r.status_code, r.json().get("status")) == (200, "active"))
    r = client.put("/api/games/000000000000/favorite", json={"favorite": True})
    check("несуществующая партия -> 404", r.status_code == 404, r.status_code)

    # ---------- T20. достижения ----------
    print("T20 достижения")
    r = client.get("/api/achievements")
    j = r.json()
    check("экран достижений: 14 вех с прогрессом",
          r.status_code == 200 and len(j["achievements"]) == 14
          and all("progress" in a and "goal" in a for a in j["achievements"]), str(len(j.get("achievements", []))))
    unlocked_before = {a["id"] for a in j["achievements"] if a["unlocked"]}
    check("первая партия уже открыта прошлыми ходами", "first_game" in unlocked_before, True)
    stats = storage.gather_stats()
    check("статистика собирается по сейвам (партии/ходы/герои)",
          stats["games"] >= 5 and stats["turns"] >= 3 and "heroes" in stats, str(stats)[:160])

    # ---------- T21. спутник героя ----------
    print("T21 спутник")
    gidc = "c0ffee123456"
    g = game_shell(gidc)
    g["companion"] = None
    storage.save(g)
    r = client.put(f"/api/games/{gidc}/companion",
                   json={"companion": {"name": "Берта", "appearance": "старая лучница",
                                       "personality": "ворчливая, но верная"}})
    check("спутник сохраняется",
          (r.status_code, r.json().get("companion", {}).get("name")) == (200, "Берта"),
          str(r.json())[:100])
    r = client.get(f"/api/games/{gidc}")
    check("спутник виден в партии", r.json().get("companion", {}).get("name") == "Берта", "")
    r = client.put(f"/api/games/{gidc}/companion", json={"companion": {"name": "я"}})
    check("слишком короткое имя -> 400", r.status_code == 400, r.status_code)
    from app.gm import build_system_prompt, companion_messages
    sys_prompt = build_system_prompt(storage.load(gidc))
    check("системный промпт знает спутника",
          ("СПУТНИК ГЕРОЯ" in sys_prompt and "Берта" in sys_prompt), True)
    msgs = companion_messages("Герой вошёл в таверну", {"name": "Берта", "appearance": "", "personality": ""})
    check("промпт действия спутника собирается",
          len(msgs) == 2 and "Берта" in msgs[1]["content"], True)

    async def fake_comp(recent, companion):
        return "Берта щурится на дверной проём и кладёт руку на лук."

    saved2 = (main_mod.llm.chat_stream, turn_mod.decide_check, turn_mod.extract_state,
              turn_mod.generate_choices, turn_mod.companion_action)
    main_mod.llm.chat_stream = fake_stream
    turn_mod.decide_check = fake_decide
    turn_mod.generate_choices = fake_choices
    turn_mod.extract_state = make_extract()
    turn_mod.companion_action = fake_comp
    try:
        r = client.post(f"/api/games/{gidc}/turn", json={"action": "вхожу в таверну"})
        g = storage.load(gidc)
        roles = [m["role"] for m in g["messages"]]
        check("ход со спутником: событие и сообщение companion",
              ("event: companion" in r.text and "companion" in roles), True)
        check("порядок: игрок -> спутник -> мастер",
              (roles.index("companion"), roles.index("assistant")) == (1, 2), str(roles))
        comp_msg = g["messages"][1]
        check("в сообщении спутника есть имя для подписи", comp_msg.get("name") == "Берта", "")
        hist = main_mod._history(g)
        comp_hist = [m for m in hist if m["content"].startswith("[Спутник")]
        check("история для модели: действие спутника как факт сцены",
              len(comp_hist) == 1 and comp_hist[0]["role"] == "user", str(comp_hist)[:120])
        # свайп не плодит новые действия спутника
        client.post(f"/api/games/{gidc}/regenerate")
        g = storage.load(gidc)
        check("свайп не добавляет второе действие спутника",
              sum(1 for m in g["messages"] if m["role"] == "companion"), 1)
    finally:
        (main_mod.llm.chat_stream, turn_mod.decide_check, turn_mod.extract_state,
         turn_mod.generate_choices, turn_mod.companion_action) = saved2

    r = client.put(f"/api/games/{gidc}/companion", json={"companion": None})
    check("спутника можно отпустить",
          (r.status_code, "companion" in storage.load(gidc)), (200, False))

    # ---------- T22. генератор находок ----------
    print("T22 генератор находок")
    async def fake_chat_json(messages, **kw):
        if "генератор находок" in messages[0]["content"]:
            return {"items": [
                {"name": "Ржавый ключ", "rarity": "обычный", "note": "открывает что-то"},
                {"name": "Слеза дракона", "rarity": "мифический", "note": "кулон"},
                {"name": "", "rarity": "редкий", "note": "мусор"},
                "не словарь",
            ], "gold": 5000}
        return {}
    saved3 = main_mod.llm.chat_json
    main_mod.llm.chat_json = fake_chat_json
    try:
        r = client.post(f"/api/games/{gidc}/loot", json={"hint": "таверна"})
        j = r.json()
        check("находки: нормализация, мусор отброшен, редкость по белому списку",
              (r.status_code, len(j.get("items", [])), j["items"][1]["rarity"], j["gold"])
              == (200, 2, "обычный", 999), str(j)[:160])
        async def boom(*a, **kw):
            raise RuntimeError("движок молчит")
        main_mod.llm.chat_json = boom
        r = client.post(f"/api/games/{gidc}/loot", json={"hint": ""})
        check("сбой генератора -> 502", r.status_code == 502, r.status_code)
        r = client.post("/api/games/000000000000/loot", json={"hint": ""})
        check("несуществующая партия -> 404", r.status_code == 404, r.status_code)
    finally:
        main_mod.llm.chat_json = saved3

    # ---------- T23. сетевой мультиплеер: раунды и приглашения ----------
    print("T23 мультиплеер")
    gidm = "abc123def456"
    # партия без героя: включить мультиплеер нельзя
    g = game_shell(gidm)
    g["character"] = None
    storage.save(g)
    r = client.post(f"/api/games/{gidm}/mp/enable")
    check("без героя мультиплеер не включается", r.status_code == 400, r.status_code)
    storage.save(game_shell(gidm))
    r = client.post(f"/api/games/{gidm}/mp/enable")
    j = r.json()
    check("включение: токен приглашения и креды ведущего",
          r.status_code == 200 and len(j["invite_token"]) == 12
          and j["player"].get("name") == "Герой" and len(j["urls"]) == 2, str(j)[:160])
    host = j["player"]
    token = j["invite_token"]
    check("повторное включение -> 409", client.post(f"/api/games/{gidm}/mp/enable").status_code == 409, "")
    # одиночный ход в мультиплеере закрыт
    r = client.post(f"/api/games/{gidm}/turn", json={"action": "иду"})
    check("одиночный ход в мультиплеере -> 400", r.status_code == 400, r.status_code)
    r = client.post(f"/api/games/{gidm}/regenerate")
    check("перегенерация в мультиплеере -> 400", r.status_code == 400, r.status_code)
    r = client.post(f"/api/games/{gidm}/swipe/0")
    check("свайп в мультиплеере -> 400", r.status_code == 400, r.status_code)
    # секреты не утекают через GET
    r = client.get(f"/api/games/{gidm}").json()
    check("секреты игроков не выдаются GET'ом партии",
          all("secret" not in p for p in r["mp"]["players"]) is True, "")
    check("без ключа ведущего приглашение скрыто", "invite_token" not in r["mp"], "")
    r = client.get(f"/api/games/{gidm}", headers={"X-Mp-Secret":host["secret"]}).json()
    check("токен приглашения остаётся ведущему для ссылки",
          r["mp"].get("invite_token") == token, "")

    r = client.get(f"/api/mp/join/{token}")
    check("карточка приглашения отдаётся",
          (r.status_code, r.json().get("title"), r.json().get("players")) == (200, "t", 1), "")
    check("битое приглашение -> 404", client.get("/api/mp/join/000000000000").status_code == 404, "")
    r = client.post(f"/api/mp/join/{token}", json={"name": "Вася"})
    guest = r.json()["player"]
    check("гость занял место",
          (r.status_code, r.json()["game_id"], len(guest["secret"]) >= 8) == (200, gidm, True),
          str(r.json())[:120])
    r = client.post(f"/api/mp/join/{token}", json={"name": "Лена"})
    guest2 = r.json()["player"]
    # герой гостя
    r = client.post(f"/api/games/{gidm}/mp/character",
                    json={"secret": guest["secret"], "character": hero_sheet})
    check("герой гостя создаётся в его сиде",
          (r.status_code == 200
           and storage.load(gidm)["mp"]["players"][1]["hero"]["name"] == "Лэн") is True,
          str(r.json())[:120])
    r = client.post(f"/api/games/{gidm}/mp/character", json={"secret": "nope", "character": hero_sheet})
    check("чужой секрет -> 403", r.status_code == 403, r.status_code)
    r = client.get(f"/api/games/{gidm}/mp/state", params={"secret": guest["secret"]})
    check("состояние раунда отдаётся",
          (r.status_code, len(r.json()["roster"]), r.json()["round"]) == (200, 3, 0), "")

    # раунд: двое присылают действия, третий не готов — автозапуска нет
    # раунд решает app/mp.py — патчим его биндинги (синглтон llm общий)
    t23_base = dict(t13_calls)   # сентинели: раунд обязан звать фейки, не gm-дефолты
    saved4 = (mp_mod.llm.chat_stream, mp_mod.decide_check, mp_mod.extract_state,
              mp_mod.generate_choices)
    mp_mod.llm.chat_stream = fake_stream
    mp_mod.decide_check = fake_decide
    mp_mod.generate_choices = fake_choices
    mp_mod.extract_state = make_extract()
    try:
        r = client.post(f"/api/games/{gidm}/mp/action",
                        json={"secret": host["secret"], "action": "открываю дверь"})
        j = r.json()
        check("действие ведущего принято, ждём гостей",
              (r.status_code, j["resolved"], j["waiting_for"]) == (200, False, ["Вася"]),
              str(j)[:120])
        # повторная отправка заменяет, а не дублирует
        client.post(f"/api/games/{gidm}/mp/action",
                    json={"secret": host["secret"], "action": "открываю дверь настежь"})
        pend = storage.load(gidm)["mp"]["pending"]
        check("повторная отправка заменяет действие", len(pend) == 1, str(pend)[:120])
        # гость без героя не ходит
        r = client.post(f"/api/games/{gidm}/mp/action",
                        json={"secret": guest2["secret"], "action": "смотрю"})
        check("гость без героя -> 400", r.status_code == 400, r.status_code)
        # последний активный игрок присылает действие — раунд решается сам
        r = client.post(f"/api/games/{gidm}/mp/action",
                        json={"secret": guest["secret"], "action": "прикрываю спину"})
        j = r.json()
        check("раунд решился автоматически",
              (r.status_code, j["resolved"]) == (200, True), str(j)[:120])
        g = storage.load(gidm)
        check("ходы легли в историю с авторами в порядке сидов",
              [(m["role"], m.get("who")) for m in g["messages"] if m["role"] == "user"]
              == [("user", "Герой"), ("user", "Лэн")], str(g["messages"])[:200])
        check("рассказ мастера и очистка pending",
              (g["messages"][-1]["role"], g["mp"]["pending"], g["mp"]["round"])
              == ("assistant", [], 1), "")
        check("сентинели: раунд прорезался через фейки (mp-биндинги)",
              (t13_calls["stream"] > t23_base["stream"],
               t13_calls["decide"] > t23_base["decide"],
               t13_calls["state"] > t23_base["state"]), str(t13_calls))
        hist = main_mod._history(g)
        check("промпт модели различает игроков по префиксу",
              any(m["content"].startswith("Лэн: ") for m in hist if m["role"] == "user") is True, "")
        sys_prompt = main_mod.build_system_prompt(g)
        check("в системном промпте есть блок игроков-людей",
              ("ДРУГИЕ ИГРОКИ" in sys_prompt and "за него играет Вася" in sys_prompt) is True, "")
        # ведущий форсирует раунд с частичной готовностью
        client.post(f"/api/games/{gidm}/mp/action", json={"secret": host["secret"], "action": "иду дальше"})
        r = client.post(f"/api/games/{gidm}/mp/start", json={"secret": guest["secret"]})
        check("форсировать раунд может только ведущий", r.status_code == 403, r.status_code)
        r = client.post(f"/api/games/{gidm}/mp/start", json={"secret": host["secret"]})
        g = storage.load(gidm)
        check("ведущий форсирует раунд с одним действием",
              (r.status_code, r.json()["ok"], g["mp"]["round"], g["mp"]["pending"])
              == (200, True, 2, []), str(r.json())[:120])
        # без действий стартовать нечего
        r = client.post(f"/api/games/{gidm}/mp/start", json={"secret": host["secret"]})
        check("старт без действий отклонён", r.json()["ok"] is False, "")
        # уход гостя освобождает сид и его pending
        client.post(f"/api/games/{gidm}/mp/leave", json={"secret": guest2["secret"]})
        g = storage.load(gidm)
        check("гость покинул партию",
              [p["name"] for p in g["mp"]["players"]] == ["Герой", "Вася"], "")
        r = client.post(f"/api/games/{gidm}/mp/leave", json={"secret": host["secret"]})
        check("ведущий не уходит", r.status_code == 400, r.status_code)
    finally:
        mp_mod.llm.chat_stream, mp_mod.decide_check, mp_mod.extract_state, mp_mod.generate_choices = saved4

    # ---------- T24. автодетект моделей движка ----------
    print("T24 автодетект моделей")
    from app import models_detect as md
    mdir = Path(tempfile.mkdtemp(prefix="sk_models_"))
    try:
        def fake(name, size):
            (mdir / name).write_bytes(b"\0" * size)
        # размеры условные: мастер крупнее энкодеров, художникам всё равно
        fake("qwen3-30b-a3b-q4_k_m.gguf", 3000)
        fake("qwen3-4b-instruct-2507-q4_k_m.gguf", 400)
        fake("z-image-Q8_0.gguf", 500)
        fake("pony-diffusion-v6-xl-Q8_0.gguf", 600)
        fake("Qwen3VL-8B-Instruct-Q4_K_M.gguf", 800)
        fake("qwen-image-2.1-base-Q8_0.gguf", 700)
        fake("z_image_vae.safetensors", 100)
        fake("qwen_image_2.1_vae_bf16.safetensors", 100)

        # не-текстовая модель с честной метой: arch 'wan' — видеоконвейер,
        # движок не грузит ни мастером, ни художником (репро MiniMax-H3-Image)
        def gguf_with_arch(path, arch):
            import struct as _st
            kv = b"general.architecture"
            data = (b"GGUF" + _st.pack("<I", 3) + _st.pack("<Q", 0) + _st.pack("<Q", 1)
                    + _st.pack("<Q", len(kv)) + kv + _st.pack("<I", 8)
                    + _st.pack("<Q", len(arch)) + arch.encode())
            path.write_bytes(data)
        gguf_with_arch(mdir / "MiniMax-H3-Image-Pruned-Q5_K_M.gguf", "wan")

        scan = md.scan_models(mdir)
        check("скан: 6 gguf, из них 3 диффузионных",
              (len(scan["ggufs"]), sum(1 for g in scan["ggufs"] if g["image"]), len(scan["vaes"]))
              == (6, 3, 2), str(scan)[:160])
        check("скан: wan-модель ушла в skipped (не текст и не художник)",
              scan.get("skipped") == ["MiniMax-H3-Image-Pruned-Q5_K_M.gguf"]
              and all(g["name"] != "MiniMax-H3-Image-Pruned-Q5_K_M.gguf" for g in scan["ggufs"]),
              str(scan.get("skipped")))
        pk = md.pick(mdir)
        check("мастер — крупнейший текстовый GGUF",
              pk["text"] == "qwen3-30b-a3b-q4_k_m.gguf", str(pk)[:160])
        check("художник по приоритету семейств — z_image, стиль zimage",
              (pk["image"], pk["style"]) == ("z-image-Q8_0.gguf", "zimage"), "")
        check("энкодер и VAE подобраны по семейству",
              (pk["encoder"], pk["vae"]) == ("qwen3-4b-instruct-2507-q4_k_m.gguf", "z_image_vae.safetensors"), "")
        check("пресет zimage: gpul/steps как в прежнем батнике",
              (pk["gpul"], pk["steps"]) == (12, 8), "")
        pk2 = md.pick(mdir, prefer_image="pony-diffusion-v6-xl-Q8_0.gguf")
        check("переопределение художника: пони без энкодера, свой пресет",
              (pk2["style"], pk2["encoder"], pk2["gpul"], pk2["steps"]) == ("pony", None, 26, 25),
              str(pk2)[:160])
        args = md.build_args(pk)
        check("командная строка: абсолютные пути модели/художника/vae/энкодера и порт",
              (args[args.index("--model") + 1], args[args.index("--sdmodel") + 1],
               args[args.index("--sdvae") + 1], args[args.index("--sdllm") + 1],
               args[args.index("--port") + 1])
              == (str((mdir / "qwen3-30b-a3b-q4_k_m.gguf").resolve()),
                  str((mdir / "z-image-Q8_0.gguf").resolve()),
                  str((mdir / "z_image_vae.safetensors").resolve()),
                  str((mdir / "qwen3-4b-instruct-2507-q4_k_m.gguf").resolve()), "5001"),
              str(args)[:260])
        check("пони получает --sdvaeauto вместо файла",
              "--sdvaeauto" in md.build_args(pk2), "")

        # флаги запуска: произвольная модель мастера не должна ничем быть связана
        bare = md.build_args(pk)
        check("KV-квантование и flashattention включены по умолчанию",
              ("--quantkv" in bare, "--sdflashattention" in bare) == (True, True), "")
        nosd = md.build_args(pk, no_sd=True)
        check("--no-sd: без художника, энкодера и flashattention",
              ("--sdmodel" in nosd, "--sdllm" in nosd, "--sdflashattention" in nosd,
               "--quantkv" in nosd) == (False, False, False, True), str(nosd)[:160])
        noq = md.build_args(pk, no_quantkv=True, ctx=8192)
        check("--no-quantkv/--ctx: квант выключен, контекст подменён",
              ("--quantkv" in noq, noq[noq.index("--contextsize") + 1]) == (False, "8192"), "")
        # мелкий мастер через --text: энкодер крупнее не подключается
        fake("llama-mini.gguf", 100)
        small = md.pick(mdir, prefer_text="llama-mini.gguf")
        check("мелкий мастер: энкодер крупнее него не подключается",
              (small["text"], small["encoder"]) == ("llama-mini.gguf", None), str(small)[:140])
        # но горячей смене энкодер нужен художнику независимо от размера мастера
        loose = md.pick(mdir, prefer_text="llama-mini.gguf", strict_encoder=False)
        check("горячая смена: энкодер включается и крупнее мастера",
              (loose["text"], loose["encoder"]) == ("llama-mini.gguf", "qwen3-4b-instruct-2507-q4_k_m.gguf"),
              str(loose)[:140])
        # мастер сам является нужным художнику энкодером (Qwen3VL + qwen-image):
        # при запуске не грузим файл дважды, горячей смене — разрешаем
        vl_pick = md.pick(mdir, prefer_text="Qwen3VL-8B-Instruct-Q4_K_M.gguf",
                          prefer_image="qwen-image-2.1-base-Q8_0.gguf")
        check("мастер-энкодер: при запуске файл не грузится дважды",
              vl_pick["encoder"] is None, str(vl_pick.get("encoder")))
        vl_loose = md.pick(mdir, prefer_text="Qwen3VL-8B-Instruct-Q4_K_M.gguf",
                           prefer_image="qwen-image-2.1-base-Q8_0.gguf", strict_encoder=False)
        check("мастер-энкодер: горячая смена совмещает роли",
              vl_loose["encoder"] == "Qwen3VL-8B-Instruct-Q4_K_M.gguf", str(vl_loose.get("encoder")))

        # разбор заголовка GGUF (число слоёв) без загрузки весов
        import struct

        def build_gguf(kvs):
            buf = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kvs))
            for k, v in kvs:
                kb = k.encode()
                buf += struct.pack("<Q", len(kb)) + kb
                if isinstance(v, str):
                    vb = v.encode()
                    buf += struct.pack("<I", 8) + struct.pack("<Q", len(vb)) + vb
                else:
                    buf += struct.pack("<I", 4) + struct.pack("<I", v)
            return buf

        fake_gguf = mdir / "meta-test.gguf"
        fake_gguf.write_bytes(build_gguf([("general.architecture", "llama"),
                                          ("general.block_count", 48)]))
        meta = md.gguf_meta(fake_gguf)
        check("gguf-заголовок: архитектура и число слоёв читаются",
              meta == {"general.architecture": "llama", "general.block_count": 48}, str(meta))
        (mdir / "not-gguf.gguf").write_bytes(b"not a gguf at all")
        check("битый gguf даёт пустой разбор", md.gguf_meta(mdir / "not-gguf.gguf") == {}, "")
        arch_gguf = mdir / "meta-arch.gguf"
        arch_gguf.write_bytes(build_gguf([("general.architecture", "qwen3moe"),
                                          ("qwen3moe.block_count", 48)]))
        check("число слоёв и в виде {архитектура}.block_count",
              md.gguf_meta(arch_gguf) == {"general.architecture": "qwen3moe",
                                          "general.block_count": 48}, "")

        # автотюн слоёв: якорь 16 ГБ VRAM + модель 17.3 ГБ
        check("нет данных о VRAM -> пресет как был",
              md.autotune_gpul(12, 17.28, {"vram_gb": None}, 48) == 12, "")
        check("якорная машина воспроизводит пресет",
              md.autotune_gpul(12, 17.28, {"vram_gb": 16.0}, 48) == 12, "")
        check("вдвое больше VRAM -> вдвое больше слоёв",
              md.autotune_gpul(12, 17.28, {"vram_gb": 32.0}, 48) == 24, "")
        check("вдвое меньше VRAM -> вдвое меньше слоёв",
              md.autotune_gpul(12, 17.28, {"vram_gb": 8.0}, 48) == 6, "")
        check("вдвое тяжелее модель -> вдвое меньше слоёв",
              md.autotune_gpul(12, 34.56, {"vram_gb": 16.0}, 64) == 6, "")
        check("ограничение общим числом слоёв модели",
              md.autotune_gpul(26, 17.28, {"vram_gb": 64.0}, 20) == 20, "")
        check("без данных о слоях потолок 64",
              md.autotune_gpul(12, 17.28, {"vram_gb": 128.0}, None) == 64, "")
        hw_real = md.detect_hardware(refresh=True)
        # RAM читается через Windows GlobalMemoryStatusEx; на Linux-CI её нет —
        # там достаточно что вызов не упал и вернул ожидаемую форму
        check("железо определяется без падений (RAM — на Windows)",
              isinstance(hw_real, dict) and (sys.platform != "win32" or hw_real.get("ram_gb", 0) > 0),
              str(hw_real)[:120])
        check("в выборе есть блок железа", isinstance(pk.get("hw"), dict), "")
        # prefer_* терпим к регистру и пути
        up = md.pick(mdir, prefer_text="LLAMA-MINI.GGUF")
        check("prefer без учёта регистра находит модель", up["text"] == "llama-mini.gguf", str(up)[:120])
        pathed = md.pick(mdir, prefer_text="C:/any/dir/llama-mini.gguf")
        check("prefer с путём берёт базовое имя", pathed["text"] == "llama-mini.gguf", "")
        # VAE-подсказка понимает написание «zimage» (без классического z_image_vae рядом)
        mdir2 = Path(tempfile.mkdtemp(prefix="sk_models_zv_"))
        try:
            (mdir2 / "qwen3-30b.gguf").write_bytes(b"\0" * 3000)
            (mdir2 / "zimage-model.gguf").write_bytes(b"\0" * 550)
            (mdir2 / "zimage_vae.safetensors").write_bytes(b"\0" * 90)
            zv = md.pick(mdir2, prefer_image="zimage-model.gguf")
            check("vae подбирается и по написанию zimage", zv["vae"] == "zimage_vae.safetensors", str(zv)[:140])
        finally:
            shutil.rmtree(mdir2, ignore_errors=True)


        # лестница автоперебора конфигураций запуска
        ladder = md.retry_ladder({})
        check("лестница от дефолта к CPU-минимуму, без дублей",
              (len(ladder), ladder[0] == {}, ladder[-1].get("gpul_zero") is True,
               ladder[-1].get("no_sd") is True, ladder[-1].get("ctx")) == (6, True, True, True, 8192),
              str(ladder)[:160])
        ladder2 = md.retry_ladder({"no_sd": True})
        check("флаги пользователя — стартовая точка, назад не откатываемся",
              (all(st.get("no_sd") for st in ladder2), ladder2[0] == {"no_sd": True}) == (True, True),
              str(ladder2)[:160])
        check("фатальная ошибка архитектуры распознаётся (перебор бессмыслен)",
              md._looks_fatal(["blah", "ERROR: unknown model architecture: foo"]) is not None
              and md._looks_fatal(["out of memory"]) is None, "")

        # живой прогон механики ожидания: фейковый «движок» поднимает порт
        import socket as _sock
        s_probe = _sock.socket()
        s_probe.bind(("127.0.0.1", 0))
        free_port = s_probe.getsockname()[1]
        s_probe.close()
        fake_ok = (f"import socket,time,sys\n"
                   f"s=socket.socket(); s.bind(('127.0.0.1',{free_port})); s.listen()\n"
                   f"print('loaded', flush=True)\n"
                   f"time.sleep(30)\n")
        saved_stack = md.STACK_DIR
        md.STACK_DIR = Path(tempfile.mkdtemp(prefix="sk_fake_stack_"))
        try:
            lf = (md.STACK_DIR / "t.log").open("a", encoding="utf-8")
            try:
                proc, rc, tail = md._run_until_ready([sys.executable, "-c", fake_ok],
                                                     free_port, lf, [False])
            finally:
                lf.close()
            check("движок поднял порт — процесс жив, кода выхода нет",
                  (proc is not None, rc is None, "loaded" in "".join(tail)) == (True, True, True), "")
            if proc:
                proc.kill(); proc.wait()
            fake_fail = "import sys\nprint('ERROR: unknown model architecture: x', flush=True)\nsys.exit(3)\n"
            lf2 = (md.STACK_DIR / "t.log").open("a", encoding="utf-8")
            try:
                proc2, rc2, tail2 = md._run_until_ready([sys.executable, "-c", fake_fail],
                                                        free_port, lf2, [False])
            finally:
                lf2.close()
            check("упавший движок: процесс None, код и хвост лога на месте",
                  (proc2 is None, rc2, "unknown model architecture" in "".join(tail2)) == (True, 3, True), "")
            # «порт поднялся и сразу умер» -> hold не залипает, следующая попытка видит вывод
            NL = chr(92) + 'n'
            fake_die = ('import socket,time,sys' + NL +
                        f"s=socket.socket(); s.bind(('127.0.0.1',{free_port})); s.listen()" + NL +
                        "print('PORTUP', flush=True)" + NL +
                        'time.sleep(2.5)' + NL + 'sys.exit(1)' + NL)
            shared_hold = [False]
            lf3 = (md.STACK_DIR / "t.log").open("a", encoding="utf-8")
            try:
                p1, r1, t1 = md._run_until_ready([sys.executable, "-c", fake_die],
                                                 free_port, lf3, shared_hold)
                if p1 is not None:
                    p1.kill(); p1.wait()
                lf4 = (md.STACK_DIR / "t.log").open("a", encoding="utf-8")
                try:
                    p2, r2, t2 = md._run_until_ready([sys.executable, "-c", fake_fail],
                                                     free_port, lf4, shared_hold)
                    if p2 is not None:
                        p2.kill(); p2.wait()
                finally:
                    pass
                check("после неудачи с портом следующая попытка не слепа",
                      ("unknown model architecture" in "".join(t2)
                       and md._looks_fatal(t2) is not None) is True, str(t2)[:120])
            finally:
                lf3.close()
        finally:
            md.STACK_DIR = saved_stack

        # ярлыки Windows на модели в другом месте
        elsewhere = Path(tempfile.mkdtemp(prefix="sk_models_elsewhere_"))
        try:
            (elsewhere / "qwen-image-2.1-turbo-Q4_K_S.gguf").write_bytes(b"\0" * 700)
            (elsewhere / "qwen_image_2.1_vae_bf16.safetensors").write_bytes(b"\0" * 100)
            (elsewhere / "Qwen3VL-8B-Instruct-Q4_K_M.gguf").write_bytes(b"\0" * 800)
            try:
                made = subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     "$s=(New-Object -ComObject WScript.Shell).CreateShortcut("
                     f"'{mdir}\\qwen-image-2.1-turbo-Q4_K_S.gguf.lnk');"
                     f"$s.TargetPath='{elsewhere}\\qwen-image-2.1-turbo-Q4_K_S.gguf';$s.Save()"],
                    capture_output=True, timeout=30).returncode == 0
            except (FileNotFoundError, subprocess.TimeoutExpired):
                made = False   # не Windows (CI на Linux) — ярлыки не проверяем
            check("ярлык на модель создан (на Windows — PowerShell доступен)" if made
                  else "ярлыки: не Windows — проверка пропущена", True, "")
            if made:
                scan3 = md.scan_models(mdir)
                link = next((g for g in scan3["ggufs"]
                             if g["name"] == "qwen-image-2.1-turbo-Q4_K_S.gguf"), None)
                check("ярлык распознан: размер цели и абсолютный путь",
                      (link is not None, link and link["size_gb"] == md._gb(700),
                       link and str(Path(link["target"])) == str((elsewhere / "qwen-image-2.1-turbo-Q4_K_S.gguf").resolve()))
                      == (True, True, True), str(link)[:160])
            # битый ярлык (не .lnk формат) не ломает скан и отсеивается
            (mdir / "broken-model.gguf.lnk").write_text("not a shortcut")
            scan4 = md.scan_models(mdir)
            check("битый ярлык пропускается",
                  any(g["name"] == "broken-model.gguf" for g in scan4["ggufs"]) is False, "")
        finally:
            shutil.rmtree(elsewhere, ignore_errors=True)

        # эндпоинт: доступные файлы + выбор + рассинхрон стиля
        pick_file = mdir / "models_pick.json"
        md.save_pick(pk, pick_file)
        saved_md = (md.MODELS_DIR, md.PICK_PATH)
        md.MODELS_DIR = mdir
        md.PICK_PATH = pick_file
        try:
            r = client.get("/api/models-info")
            j = r.json()
            check("models-info: выбор и папка отдаются",
                  (r.status_code, j["picked"]["style"], j["available"]["exists"]) == (200, "zimage", True),
                  str(j)[:160])
            cfg.config.image_style = "pony"
            j = client.get("/api/models-info").json()
            check("рассинхрон стиля движка и настроек виден в вебе",
                  j["style_mismatch"] is True and j["current_style"] == "pony", "")
            cfg.config.image_style = "zimage"
            j = client.get("/api/models-info").json()
            check("совпавший стиль не ругается", j["style_mismatch"] is False, "")
            # без художника (не найден/--no-sd) сверять стиль не с чем
            noimg = dict(j["picked"]); noimg["image"] = None; noimg["image_disabled"] = True
            md.PICK_PATH = mdir / "pick_noimg.json"
            md.save_pick(noimg, md.PICK_PATH)
            j2 = client.get("/api/models-info").json()
            check("художник отключён -> style_mismatch не горит",
                  j2["style_mismatch"] is False and j2["picked"].get("image_disabled") is True, "")
            md.PICK_PATH = pick_file

            # интерактивный выбор моделей (--choose в run_kobold.bat)
            def scripted(*answers):
                it = iter(answers)
                return lambda prompt="": next(it)

            def quiet(*a, **k):
                return None  # меню в лог теста не пишем

            def boom(prompt=""):
                raise EOFError

            sel = md.choose_models(scan, input_fn=scripted("3", "3"), say=quiet)
            check("меню: выбраны конкретный мастер и конкретный художник",
                  (sel["text"], sel["image"], sel["no_sd"])
                  == ("qwen3-4b-instruct-2507-q4_k_m.gguf", "z-image-Q8_0.gguf", False),
                  str(sel)[:160])
            sel = md.choose_models(scan, input_fn=scripted("", "4"), say=quiet)
            check("меню: Enter — автодетект мастера, «без художника» — no_sd",
                  (sel["text"], sel["image"], sel["no_sd"]) == ("", "", True), str(sel)[:160])
            sel = md.choose_models(scan, input_fn=scripted("", ""), say=quiet)
            check("меню: Enter везде — чистый автодетект",
                  (sel["text"], sel["image"], sel["no_sd"]) == ("", "", False), "")
            sel = md.choose_models(scan, input_fn=boom, say=quiet)
            check("меню: EOF (неинтерактивный запуск) — автодетект, без исключения",
                  (sel["text"], sel["image"], sel["no_sd"]) == ("", "", False), str(sel)[:120])
            sel = md.choose_models(scan, input_fn=scripted("abc", "7", "1", "2"), say=quiet)
            check("меню: неверный ввод переспрашивает, затем принимает",
                  (sel["text"], sel["image"]) == ("qwen3-30b-a3b-q4_k_m.gguf",
                                                  "pony-diffusion-v6-xl-Q8_0.gguf"),
                  str(sel)[:160])
            sel = md.choose_models(scan, input_fn=scripted("2"), say=quiet, ask_text=False)
            check("меню: ask_text=False — про мастера не спрашивают",
                  (sel["text"], sel["image"]) == ("", "pony-diffusion-v6-xl-Q8_0.gguf"), str(sel)[:160])
            asks = {"n": 0}

            def counting(prompt=""):
                asks["n"] += 1
                return "1"

            scan_one = {"ggufs": [g for g in scan["ggufs"]
                                  if g["name"] in ("qwen3-30b-a3b-q4_k_m.gguf",
                                                   "pony-diffusion-v6-xl-Q8_0.gguf")],
                        "vaes": [], "dir": scan["dir"], "exists": True}
            sel = md.choose_models(scan_one, input_fn=counting, say=quiet)
            check("меню: единственный кандидат мастера — вопрос не задаётся",
                  (asks["n"], sel["text"], sel["image"])
                  == (1, "", "pony-diffusion-v6-xl-Q8_0.gguf"), str(sel)[:160])

            root = Path(__file__).resolve().parent.parent
            rk = (root / "stack" / "run_kobold.bat").read_text(encoding="utf-8", errors="replace")
            check("run_kobold.bat вызывает --choose", "--choose" in rk, "")
            for bname in ("start_game.bat", "start_game_lan.bat",
                          "start_game_proxy.bat", "start_game_lan_proxy.bat"):
                btxt = (root / bname).read_text(encoding="utf-8", errors="replace")
                check(f"{bname}: без --auto — меню выбора показывается и из полного стека",
                      'cmd /c "stack\\run_kobold.bat"' in btxt and "--auto" not in btxt, "")
                check(f"{bname}: порты читаются из config.json, не хардкод",
                      "%ENGINE_PORT%" in btxt and "%APP_PORT%" in btxt
                      and "-Port 5001" not in btxt and "--port 8431" not in btxt
                      and ":8431" not in btxt, btxt[:80])
            check("мёртвый _patch_settings_ui.py удалён",
                  not (root / "stack" / "_patch_settings_ui.py").exists(), "")
        finally:
            md.MODELS_DIR, md.PICK_PATH = saved_md
    finally:
        shutil.rmtree(mdir, ignore_errors=True)

    # ---------- T26. OpenRouter: диалект внешнего API ----------
    print("T26 OpenRouter")
    # каталог моделей: всем и только image-модели художнику
    cfg.config.external_base_url, cfg.config.external_model = FAKE + "/v1", "good-model"
    cfg.config.external_kind = "openrouter"
    cfg.config.llm_provider = "external"
    r_cat = client.get("/api/external/models?kind=text")
    jm = r_cat.json()
    check("каталог: ok", r_cat.status_code == 200 and jm.get("ok") is True, str(jm)[:160])
    check("каталог текста: обе модели",
          sorted(m["id"] for m in jm.get("models", [])) == ["fake-model", "vendor/img-model"],
          str(jm.get("models"))[:160])
    cfg.config.image_ext_base_url, cfg.config.image_ext_model = FAKE, "vendor/img-model"
    cfg.config.image_ext_kind = "openrouter"
    ji = client.get("/api/external/models?kind=image").json()
    check("каталог художника: только image-модели",
          [m["id"] for m in ji.get("models", [])] == ["vendor/img-model"], str(ji)[:160])
    cfg.config.external_base_url = ""
    r = client.get("/api/external/models")
    check("без Base URL -> 400", r.status_code == 400, f"got {r.status_code}")

    # сеттер: kind доезжает и сохраняется в конфиге
    r = client.put("/api/settings/llm", json={
        "provider": "external", "base_url": FAKE + "/v1", "model": "good-model",
        "api_key": "OR1", "ext_kind": "openrouter"})
    j = r.json()
    check("llm: applied с ext_kind=openrouter", j.get("applied") is True, str(j)[:160])
    check("llm: диалект сохранён", cfg.config.external_kind == "openrouter")
    s = client.get("/api/settings").json()
    check("GET /api/settings отдаёт external_kind", s.get("external_kind") == "openrouter")
    d = client.post("/api/diag/llm").json()
    check("diag по-прежнему отвечает", d.get("ok") is True, str(d)[:160])
    hdr = SEEN["last_headers"]
    check("заголовки атрибуции HTTP-Referer/X-Title уходят в API",
          hdr.get("HTTP-Referer") == "http://127.0.0.1:8431" and hdr.get("X-Title") == "Skazitel",
          str(hdr))
    check("ключ уходит как Bearer", hdr.get("Authorization") == "Bearer OR1", str(hdr))

    # картинки: POST идёт на /images (диалект openrouter), не на /images/generations
    r = client.put("/api/settings/image", json={
        "provider": "external", "base_url": FAKE, "model": "vendor/img-model",
        "size": "1024x1024", "ext_kind": "openrouter"})
    j = r.json()
    check("image: applied с ext_kind=openrouter", j.get("applied") is True, str(j)[:160])
    check("image: диалект сохранён", cfg.config.image_ext_kind == "openrouter")
    meta = asyncio.run(images.generate("apitest000026", "a lantern", "scene"))
    check("картинка от OpenRouter нарисована", meta.get("origin") == "external", str(meta))
    check("путь запроса — их собственный /images", SEEN["last_path"].endswith("/images")
          and not SEEN["last_path"].endswith("/images/generations"), SEEN["last_path"])
    check("response_format не шлётся диалекту openrouter",
          "response_format" not in (SEEN["last_body_keys"] or []), str(SEEN["last_body_keys"]))
    shutil.rmtree(SAVES / "apitest000026", ignore_errors=True)

    # их /images недоступен (404) -> фолбэк на общий /images/generations
    cfg.config.image_ext_model = "path-model"
    meta = asyncio.run(images.generate("apitest000026", "a lantern", "scene"))
    check("404 на /images -> сработал /images/generations",
          meta.get("origin") == "external" and SEEN["last_path"].endswith("/images/generations"),
          SEEN["last_path"])
    shutil.rmtree(SAVES / "apitest000026", ignore_errors=True)

    # парсер ответов: chat-формат (choices[].message.images) и data:-URL
    chat = {"choices": [{"message": {"images": [{"image_url": {"url": "data:image/png;base64," + _PNG}}]}}]}
    ref = images._extract_image_ref(chat)
    check("парсер: chat-формат отдаёт data:-URL", ref.startswith("data:image/png;base64,"), str(ref)[:60])
    raw = images._decode_image_ref(ref)
    check("парсер: data:-URL декодируется в PNG", isinstance(raw, bytes) and raw[:4] == b"\x89PNG", str(type(raw)))
    check("парсер: url-ссылка помечается на скачивание",
          images._decode_image_ref("https://x/img.png") is None)
    try:
        images._extract_image_ref({"data": [{}]})
        check("парсер: пустой ответ кидает понятную ошибку", False)
    except RuntimeError as exc:
        check("парсер: пустой ответ кидает понятную ошибку", "не вернул" in str(exc), str(exc))

    # ---------- T27. горячая смена моделей движка (админ-API koboldcpp) ----------
    print("T27 горячая смена моделей")
    from app import models_detect as md27
    mdir27 = Path(tempfile.mkdtemp(prefix="sk_hotswap_"))
    saved27 = (md27.MODELS_DIR, md27.PICK_PATH)
    saved_cfg27 = (cfg.config.sd_base_url, cfg.config.llm_base_url, cfg.config.image_style)
    saved_prov27 = (cfg.config.llm_provider, cfg.config.image_provider)
    # детерминизм: внешний мастер менял бы kcpps горячего обмена на nomodel
    cfg.config.llm_provider = "local"
    cfg.config.image_provider = "local"
    try:
        def fake27(name, size):
            (mdir27 / name).write_bytes(b"\0" * size)
        fake27("qwen3-30b-a3b-q4_k_m.gguf", 3000)
        fake27("qwen3-4b-instruct-2507-q4_k_m.gguf", 400)
        fake27("llama-mini.gguf", 100)
        fake27("z-image-Q8_0.gguf", 500)
        fake27("pony-diffusion-v6-xl-Q8_0.gguf", 600)
        fake27("z_image_vae.safetensors", 100)
        md27.MODELS_DIR = mdir27
        md27.PICK_PATH = mdir27 / "models_pick.json"

        # сборка kcpps из pick: полный и без художника
        pk27 = md27.pick(mdir27)
        ks = md27.build_kcpps(pk27)
        check("kcpps: мастер/слои/квант по pick",
              (ks["model"].endswith("qwen3-30b-a3b-q4_k_m.gguf"), ks["gpulayers"], ks["quantkv"])
              == (True, pk27["gpul"], "q8_0"), str(ks)[:160])
        check("kcpps: художник/VAE/энкодер/флеш-внимание на месте",
              (ks["sdmodel"].endswith("z-image-Q8_0.gguf"), ks["sdvae"].endswith("z_image_vae.safetensors"),
               ks.get("sdllm", "").endswith("qwen3-4b-instruct-2507-q4_k_m.gguf"), ks.get("sdflashattention"))
              == (True, True, True, True), str(ks)[:160])
        check("kcpps: host/port не входят (движок при смене их не трогает)",
              not any(k in ks for k in ("host", "port")), str(sorted(ks))[:120])
        check("kcpps: usecuda — список строк (движок делает 'in' по нему)",
              ks.get("usecuda") == ["normal"], repr(ks.get("usecuda")))
        ks_nosd = md27.build_kcpps({**pk27, "image": None, "image_path": None})
        check("kcpps: без художника sd-полей нет",
              not any(k.startswith("sd") for k in ks_nosd), str(sorted(ks_nosd))[:120])
        a_yes = md27.build_args(pk27, admin=True)
        check("build_args: admin=True добавляет --admin/--admindir",
              "--admindir" in a_yes and a_yes[a_yes.index("--admindir") + 1] == str(mdir27.resolve()),
              str(a_yes)[:200])
        check("build_args: без admin флагов нет", "--admin" not in md27.build_args(pk27), "")

        cfg.config.sd_base_url = FAKE
        cfg.config.llm_base_url = FAKE + "/v1"
        ENG.update(admin=True, model="qwen3-30b-a3b-q4_k_m.gguf", reloads=[])
        ENG["next_model"] = "llama-mini.gguf"
        md27.save_pick(pk27)

        st = client.get("/api/engine/models/status").json()
        check("статус: up/admin/model (нормализован без koboldcpp/ и .gguf)",
              (st.get("up"), st.get("admin"), st.get("model"))
              == (True, True, "qwen3-30b-a3b-q4_k_m"), str(st))
        ENG["admin"] = False
        st = client.get("/api/engine/models/status").json()
        check("статус: без админ-API честно видно", (st.get("up"), st.get("admin")) == (True, False), str(st))
        ENG["admin"] = True

        # ---------- возможности движка: версия, img2img, озвучка, админ-API ----------
        # (проверка при старте партии). Умеет ли koboldcpp.exe админ-API, статус узнаёт
        # из кэша _EXE_ADMIN: сам --help исполняется ~15 с (успевает прощупать видеокарты)
        # и в запросе не ждётся — проверка идёт в фоне; в тестах состояние задаём явно
        import inspect

        def exe_admin(supports):
            _eng_mod._EXE_ADMIN.update(done=True, ok=supports, task=None)

        real_supports = md_glob.engine_supports_admin
        try:
            md_glob.engine_supports_admin = lambda: True   # настоящий exe в тесте не запускаем
            exe_admin(True)
            ENG.update(version="1.125.1", admin=True)
            st = client.get("/api/engine/models/status").json()
            check("возможности: версия и img2img из /api/extra/version; всё на месте — без подсказки",
                  (st.get("version"), st.get("img2img"), st.get("vision"), st.get("tts"), st.get("stt"))
                  == ("1.125.1", True, False, False, False) and st.get("hint") == "", str(st))
            ENG["version"] = "1.60.0"
            st = client.get("/api/engine/models/status").json()
            check("возможности: движок старше img2img — подсказка обновить koboldcpp.exe",
                  st.get("img2img") is False and "img2img" in (st.get("hint") or "")
                  and "koboldcpp.exe" in st["hint"], str(st))
            ENG["version"] = "1.100.2"
            st = client.get("/api/engine/models/status").json()
            check("возможности: img2img есть, но движок старше проверенной версии — мягкая подсказка обновить",
                  st.get("img2img") is True and "koboldcpp.exe" in (st.get("hint") or "")
                  and "1.100.2" in st["hint"], str(st))
            # художник не загружен (запуск без sd, выгрузка, сбой загрузки): движок тут ни при чём —
            # найдено на живой приёмке 24.12.2026: подсказка советовала обновить koboldcpp.exe
            ENG.update(version="1.125.1", txt2img=False)
            st = client.get("/api/engine/models/status").json()
            check("возможности: художник не загружен — сказано об этом, без совета обновлять koboldcpp.exe",
                  st.get("img2img") is False and st.get("txt2img") is False and st.get("artist_local") is True
                  and "художник движка не загружен" in (st.get("hint") or "") and "koboldcpp.exe" not in st["hint"], str(st))
            check("возможности: художник на внешнем API — локального не ждём, подсказки нет",
                  _eng_mod.engine_hint({"up": True, "admin": True, "version": "1.125.1", "img2img": False,
                                        "txt2img": False, "artist_local": False}, True) == "")
            ENG.update(version="1.60.0", txt2img=False)
            st = client.get("/api/engine/models/status").json()
            check("возможности: старый движок без художника — совет обновить по возрасту версии, не по img2img",
                  st.get("img2img") is False and "не умеет img2img" not in (st.get("hint") or "")
                  and "старше проверенной версии" in st["hint"], str(st))
            ENG.update(version="1.125.1", txt2img=True)
            ENG["version"] = "test"     # незнакомая строка версии: не выдумываем ни возможностей, ни подсказок
            st = client.get("/api/engine/models/status").json()
            check("возможности: незнакомая версия — img2img неизвестен (null), подсказки нет",
                  st.get("img2img") is None and st.get("hint") == "" and st.get("version") == "test", str(st))
            ENG.update(version="1.125.1", admin=False)
            st = client.get("/api/engine/models/status").json()
            check("возможности: админ-API выключен у движка, который его умеет — подсказка как включить",
                  st.get("admin") is False and "админ-API" in (st.get("hint") or "")
                  and "koboldcpp.exe" not in st["hint"], str(st))
            exe_admin(False)
            st = client.get("/api/engine/models/status").json()
            check("возможности: в самом koboldcpp.exe нет админ-API — подсказка обновить koboldcpp.exe",
                  st.get("admin") is False and "koboldcpp.exe" in (st.get("hint") or ""), str(st))
            exe_admin(True)

            # проверка exe — не в запросе: статус отвечает сразу, а --help идёт в фоне
            status_src = inspect.getsource(_eng_mod.engine_models_status)
            check("статус не зовёт engine_supports_admin сам — только через фоновую проверку",
                  "engine_supports_admin" not in status_src and "to_thread" not in status_src
                  and "engine_hint(out, _supports_admin())" in status_src, status_src[-500:])
            _eng_mod._EXE_ADMIN.update(done=False, ok=True, task=None)

            async def _spawn():
                before = _eng_mod._supports_admin()   # ответа exe ещё нет: считаем, что умеет
                task = _eng_mod._EXE_ADMIN["task"]
                if task is not None:
                    await task
                return before, _eng_mod._EXE_ADMIN["done"]

            spawned = _aio.run(_spawn())
            check("проверка exe: до ответа считается «умеет», задача запускается один раз и заполняет кэш",
                  spawned == (True, True) and _eng_mod._EXE_ADMIN["task"] is None, str(spawned))
            md_glob.engine_supports_admin = lambda: False
            _eng_mod._EXE_ADMIN.update(done=False, ok=True, task=None)
            _aio.run(_eng_mod._probe_exe_admin())
            check("проверка exe: ответ «не умеет» попадает в кэш — следующая проверка статуса даст подсказку",
                  _eng_mod._EXE_ADMIN["ok"] is False and _eng_mod._EXE_ADMIN["done"] is True
                  and _eng_mod.engine_hint({"up": True, "admin": False, "version": "1.125.1", "img2img": True},
                                           _eng_mod._supports_admin()).endswith("koboldcpp.exe"),
                  str(_eng_mod._EXE_ADMIN))
            md_glob.engine_supports_admin = lambda: True
            exe_admin(True)
            ENG.update(admin=False, admin_key=False)   # старый движок без поля admin: запасной путь по list_options
            st = client.get("/api/engine/models/status").json()
            check("возможности: движок без поля admin в version — админ-API не заявляем (list_options пуст)",
                  st.get("admin") is False, str(st))
            ENG.update(admin=True)
            st = client.get("/api/engine/models/status").json()
            check("возможности: движок без поля admin в version — админ-API видно по list_options",
                  st.get("admin") is True, str(st))
            ENG["admin_key"] = True
            ENG.update(tts=True, stt=True)
            st = client.get("/api/engine/models/status").json()
            check("возможности: озвучка и распознавание — как есть", (st.get("tts"), st.get("stt")) == (True, True), str(st))
            ENG.update(tts=False, stt=False)
            check("версия движка: разбор «1.125.1», « v1.62.2 »; мусор и пусто — None",
                  (_eng_mod.parse_version("1.125.1"), _eng_mod.parse_version(" v1.62.2 "),
                   _eng_mod.parse_version("test"), _eng_mod.parse_version(""), _eng_mod.parse_version(None),
                   _eng_mod.parse_version("1.2")) == ((1, 125, 1), (1, 62, 2), None, None, None, None))
            check("версия движка: img2img считается с 1.62.2 (включительно)",
                  (_eng_mod.parse_version("1.62.2") >= _eng_mod.IMG2IMG_SINCE,
                   _eng_mod.parse_version("1.62.1") >= _eng_mod.IMG2IMG_SINCE) == (True, False))
        finally:
            md_glob.engine_supports_admin = real_supports
            exe_admin(True)   # дальше набору настоящий --help не нужен: он стоил бы 15 с
            ENG.update(admin=True, admin_key=True, version="1.125.1", tts=False, stt=False)

        # тот же выбор -> движок не дёргается
        r = client.put("/api/engine/models", json={"text": "", "image": ""})
        j = r.json()
        check("тот же выбор: changed=False", (r.status_code, j.get("changed")) == (200, False), str(j)[:160])
        check("тот же выбор: движок не дёргался", ENG["reloads"] == [], str(ENG["reloads"]))
        cfg.config.image_style = "pony"   # стиль разъехался при том же выборе
        r = client.put("/api/engine/models", json={"text": "", "image": ""})
        check("тот же выбор: рассинхрон стиля всё равно примиряется",
              cfg.config.image_style == "zimage" and r.json().get("changed") is False,
              cfg.config.image_style)

        # смена мастера и художника -> reload_config с kcpps, pick и стиль обновлены
        r = client.put("/api/engine/models",
                       json={"text": "llama-mini.gguf", "image": "pony-diffusion-v6-xl-Q8_0.gguf"})
        j = r.json()
        check("смена: changed/accepted",
              (r.status_code, j.get("changed"), j.get("accepted")) == (200, True, True), str(j)[:160])
        check("смена: движок получил reload_config с kcpps",
              len(ENG["reloads"]) == 1 and ENG["reloads"][0].get("filename") == "skazitel.kcpps",
              str(ENG["reloads"]))
        ks_disk = json.loads((mdir27 / "skazitel.kcpps").read_text(encoding="utf-8"))
        check("смена: kcpps на диске с новым мастером и художником",
              ks_disk["model"].endswith("llama-mini.gguf")
              and ks_disk["sdmodel"].endswith("pony-diffusion-v6-xl-Q8_0.gguf"), str(ks_disk)[:160])
        pk_now = md27.load_pick()
        check("смена: pick обновлён", (pk_now["text"], pk_now["image"])
              == ("llama-mini.gguf", "pony-diffusion-v6-xl-Q8_0.gguf"), str(pk_now)[:120])
        check("смена: стиль настроек синхронизирован с художником",
              cfg.config.image_style == "pony", cfg.config.image_style)
        st = client.get("/api/engine/models/status").json()
        check("смена: статус видит новую модель", st.get("model") == "llama-mini", str(st))

        # предохранитель: мгновенный повтор не отправляется в движок повторно
        calls_now = len(ENG["reloads"])
        r = client.put("/api/engine/models", json={"text": "qwen3-30b-a3b-q4_k_m.gguf"})
        j = r.json()
        check("предохранитель: быстрый повтор не дёргает движок",
              r.status_code == 200 and j.get("pending") is True and len(ENG["reloads"]) == calls_now,
              f"{r.status_code} {j} reloads={len(ENG['reloads'])}")
        main_mod._engine_reload_at["ts"] = 0.0   # следующие сценарии — с чистым предохранителем

        # без художника: kcpps без sd-полей, pick без image
        ENG.update(reloads=[])
        r = client.put("/api/engine/models", json={"text": "llama-mini.gguf", "no_sd": True})
        ks_disk = json.loads((mdir27 / "skazitel.kcpps").read_text(encoding="utf-8"))
        check("без художника: принят и kcpps без sd-полей",
              r.status_code == 200 and "sdmodel" not in ks_disk, str(ks_disk)[:120])
        check("без художника: pick без image", not md27.load_pick().get("image"), "")

        main_mod._engine_reload_at["ts"] = 0.0
        # движок без админ-API (404) -> 409 и откат pick
        ENG.update(admin=False, reloads=[])
        r = client.put("/api/engine/models", json={"text": "qwen3-30b-a3b-q4_k_m.gguf"})
        j = r.json()
        check("без админ-API: 409 с подсказкой перезапуска",
              r.status_code == 409 and "перезапуск" in str(j.get("detail", "")), f"{r.status_code} {j}")
        p = md27.load_pick()
        check("без админ-API: pick откачен к прежнему",
              (p["text"], p.get("image")) == ("llama-mini.gguf", None), str(p)[:120])
        ENG["admin"] = True

        main_mod._engine_reload_at["ts"] = 0.0
        # движок выключен -> 503 и откат
        cfg.config.sd_base_url = DEAD
        r = client.put("/api/engine/models", json={"text": "qwen3-30b-a3b-q4_k_m.gguf"})
        check("движок выключен: 503", r.status_code == 503, f"{r.status_code} {r.json()}")
        p = md27.load_pick()
        check("движок выключен: pick откачен", p["text"] == "llama-mini.gguf", str(p)[:100])
        cfg.config.sd_base_url = FAKE

        # пустая папка моделей -> 400
        empty27 = Path(tempfile.mkdtemp(prefix="sk_hotswap_empty_"))
        md27.MODELS_DIR = empty27
        r = client.put("/api/engine/models", json={})
        check("пустая папка моделей: 400", r.status_code == 400, str(r.status_code))
        shutil.rmtree(empty27, ignore_errors=True)
    finally:
        md27.MODELS_DIR, md27.PICK_PATH = saved27
        cfg.config.sd_base_url, cfg.config.llm_base_url, cfg.config.image_style = saved_cfg27
        cfg.config.llm_provider, cfg.config.image_provider = saved_prov27
        shutil.rmtree(mdir27, ignore_errors=True)

    # ---------- T28. выгрузка моделей по веткам внешних API ----------
    print("T28 выгрузка моделей движка")
    from app import models_detect as md28
    mdir28 = Path(tempfile.mkdtemp(prefix="sk_unload_"))
    saved28 = (md28.MODELS_DIR, md28.PICK_PATH)
    try:
        (mdir28 / "qwen3-30b-a3b-q4_k_m.gguf").write_bytes(b"\0" * 3000)
        (mdir28 / "z-image-Q8_0.gguf").write_bytes(b"\0" * 500)
        md28.MODELS_DIR = mdir28
        md28.PICK_PATH = mdir28 / "models_pick.json"
        md28.save_pick(md28.pick(mdir28))

        ENG.update(admin=True, reloads=[], next_model="qwen3-30b-a3b-q4_k_m.gguf")
        cfg.config.llm_provider = "local"   # детерминизм: прошлые секции могли оставить внешние ветки
        cfg.config.image_provider = "local"
        os.environ.pop(cfg.config.api_key_env, None)   # гарда «новый адрес без ключа» не должна срабатывать

        # мастер ушёл на внешний API, художник локальный: текстовая модель
        # движка не нужна — nomodel-конфиг, художник продолжает работать
        main_mod._engine_reload_at["ts"] = 0.0
        r = client.put("/api/settings/llm", json={"provider": "external", "base_url": FAKE, "model": "good-model"})
        check("выгрузка текста: внешний мастер применён", r.json().get("applied") is True, str(r.json())[:160])
        check("выгрузка текста: reload_config с nomodel-конфигом",
              len(ENG["reloads"]) == 1 and ENG["reloads"][0].get("filename") == "skazitel.kcpps",
              str(ENG["reloads"]))
        ks28 = json.loads((mdir28 / "skazitel.kcpps").read_text(encoding="utf-8"))
        check("выгрузка текста: kcpps с nomodel и художником, без мастера",
              ks28.get("nomodel") is True and "model" not in ks28
              and ks28.get("sdmodel", "").endswith("z-image-Q8_0.gguf"), str(ks28)[:140])
        check("выгрузка текста: pick помечен text", md28.load_pick().get("unloaded") == "text", "")

        ENG["reloads"] = []
        r = client.put("/api/settings/llm", json={"provider": "external", "base_url": FAKE, "model": "good-model"})
        check("выгрузка текста: повторное применение — движок не дёргается",
              ENG["reloads"] == [], str(ENG["reloads"]))

        # возврат локального мастера грузит текстовую модель обратно
        main_mod._engine_reload_at["ts"] = 0.0
        r = client.put("/api/settings/llm", json={"provider": "local"})
        check("возврат текста: локальный мастер применён", r.json().get("applied") is True, str(r.json())[:160])
        check("возврат текста: полный kcpps (мастер + художник)",
              len(ENG["reloads"]) == 1 and ENG["reloads"][0].get("filename") == "skazitel.kcpps",
              str(ENG["reloads"]))
        ks28 = json.loads((mdir28 / "skazitel.kcpps").read_text(encoding="utf-8"))
        check("возврат текста: kcpps с прежним мастером и художником",
              "nomodel" not in ks28
              and ks28["model"].endswith("qwen3-30b-a3b-q4_k_m.gguf")
              and ks28["sdmodel"].endswith("z-image-Q8_0.gguf"), str(ks28)[:140])
        check("возврат текста: пометка выгрузки снята", not md28.load_pick().get("unloaded"), "")

        # художник на внешний API, мастер локальный: SD-модель не нужна
        ENG["reloads"] = []
        main_mod._engine_reload_at["ts"] = 0.0
        r = client.put("/api/settings/image", json={"provider": "external", "base_url": FAKE, "model": "gpt-image-1"})
        check("выгрузка SD: внешний художник применён", r.json().get("applied") is True, str(r.json())[:160])
        ks28 = json.loads((mdir28 / "skazitel.kcpps").read_text(encoding="utf-8"))
        check("выгрузка SD: kcpps без sd-полей, мастер на месте",
              "sdmodel" not in ks28 and "nomodel" not in ks28
              and ks28["model"].endswith("qwen3-30b-a3b-q4_k_m.gguf"), str(ks28)[:140])
        check("выгрузка SD: pick помечен image", md28.load_pick().get("unloaded") == "image", "")

        # обе ветки внешние — полная выгрузка спец-целью unload_model
        ENG["reloads"] = []
        main_mod._engine_reload_at["ts"] = 0.0
        r = client.put("/api/settings/llm", json={"provider": "external", "base_url": FAKE, "model": "good-model"})
        check("полная выгрузка: внешний мастер применён", r.json().get("applied") is True, str(r.json())[:160])
        check("полная выгрузка: unload_model в движок",
              len(ENG["reloads"]) == 1 and ENG["reloads"][0].get("filename") == "unload_model",
              str(ENG["reloads"]))
        check("полная выгрузка: pick помечен full", md28.load_pick().get("unloaded") == "full", "")

        # из полной выгрузки художник возвращается отдельно: nomodel + sd
        ENG["reloads"] = []
        main_mod._engine_reload_at["ts"] = 0.0
        r = client.put("/api/settings/image", json={"provider": "local"})
        check("возврат художника: применён", r.json().get("applied") is True, str(r.json())[:160])
        ks28 = json.loads((mdir28 / "skazitel.kcpps").read_text(encoding="utf-8"))
        check("возврат художника: kcpps с nomodel и художником",
              ks28.get("nomodel") is True and "model" not in ks28
              and ks28.get("sdmodel", "").endswith("z-image-Q8_0.gguf"), str(ks28)[:140])
        check("возврат художника: pick помечен text", md28.load_pick().get("unloaded") == "text", "")

        # и финальный возврат мастера — снова полный kcpps
        ENG["reloads"] = []
        main_mod._engine_reload_at["ts"] = 0.0
        r = client.put("/api/settings/llm", json={"provider": "local"})
        check("финал: локальный мастер применён", r.json().get("applied") is True, str(r.json())[:160])
        ks28 = json.loads((mdir28 / "skazitel.kcpps").read_text(encoding="utf-8"))
        check("финал: полный kcpps и пометка снята",
              "nomodel" not in ks28 and "sdmodel" in ks28
              and not md28.load_pick().get("unloaded"), str(ks28)[:140])

        # план: старые булевы пометки pick читаются как полная выгрузка
        pk_old = {**md28.load_pick(), "unloaded": True}
        plan = main_mod._engine_load_plan(pk_old)
        check("план: старая пометка True требует возврата моделей", plan == (False, False), str(plan))
        plan = main_mod._engine_load_plan(md28.load_pick())
        check("план: согласованное состояние — движок не трогаем", plan is None, str(plan))

        # план: обе внешние без художника — полная выгрузка не ограничена
        # (гейт nomodel не должен её блокировать — регрессия текстовых игроков)
        pk_noimg = {**md28.load_pick(), "image": None, "image_path": None}
        cfg.config.llm_provider, cfg.config.image_provider = "external", "external"
        check("план: обе внешние без художника -> полная выгрузка",
              main_mod._engine_load_plan(pk_noimg) == (True, True),
              str(main_mod._engine_load_plan(pk_noimg)))
        check("план: старая пометка true при обеих внешних без художника -> уже правильно",
              main_mod._engine_load_plan({**pk_noimg, "unloaded": True}) is None, "")
        cfg.config.llm_provider, cfg.config.image_provider = "local", "local"
        check("план: мастер внешний, художника нет -> движок не трогаем (озвучка жива)",
              main_mod._engine_load_plan(pk_noimg) is None,
              str(main_mod._engine_load_plan(pk_noimg)))

        # статус: nomodel-движок отвечает inactive — нормализуем в null
        ENG["model"] = "inactive.gguf"
        st = client.get("/api/engine/models/status").json()
        check("статус: inactive -> model null", st.get("up") is True and st.get("model") is None, str(st))
        ENG["model"] = "qwen3-30b-a3b-q4_k_m.gguf"

        # примиритель: двойное подтверждение, оседание после чужой перезагрузки
        cfg.config.llm_provider, cfg.config.image_provider = "external", "local"
        md28.save_pick({**md28.load_pick(), "unloaded": False})
        ENG["last_text"] = "<|im_start|>assistant\nТаверна встречает тебя."   # в этой сессии движок уже отвечал
        import asyncio as _aio
        from app import engine as engine28
        real_lock28 = engine28._engine_reload_lock
        engine28._engine_reload_lock = _aio.Lock()   # свой цикл — свой замок
        try:
            main_mod._engine_reload_at["ts"] = 0.0
            ENG["reloads"] = []
            n1 = _aio.run(main_mod._engine_reconcile_once(0))
            check("примиритель: первое рассогласование только считает", (n1, ENG["reloads"]) == (1, []),
                  f"{n1} {ENG['reloads']}")
            n2 = _aio.run(main_mod._engine_reconcile_once(n1))
            check("примиритель: второе подряд -> выгрузка текста (nomodel)",
                  n2 == 0 and len(ENG["reloads"]) == 1
                  and md28.load_pick().get("unloaded") == "text", f"{n2} {ENG['reloads']}")
            n3 = _aio.run(main_mod._engine_reconcile_once(0))
            check("примиритель: согласованное состояние — пустой тик",
                  (n3, len(ENG["reloads"])) == (0, 1), f"{n3} {ENG['reloads']}")
            # оседание: сразу после чужой перезагрузки не дёргаем движок
            cfg.config.image_provider = "external"
            import time as _t28
            main_mod._engine_reload_at["ts"] = _t28.time()
            ENG["reloads"] = []
            m1 = _aio.run(main_mod._engine_reconcile_once(0))
            m2 = _aio.run(main_mod._engine_reconcile_once(m1))
            check("примиритель: оседание после перезагрузки — reload не уходит",
                  (m1, m2, ENG["reloads"]) == (1, 2, []), f"{m1} {m2} {ENG['reloads']}")
            main_mod._engine_reload_at["ts"] = 0.0
            m3 = _aio.run(main_mod._engine_reconcile_once(m2))
            check("примиритель: осело -> полная выгрузка",
                  m3 == 0 and len(ENG["reloads"]) == 1
                  and ENG["reloads"][0].get("filename") == "unload_model"
                  and md28.load_pick().get("unloaded") == "full", f"{m3} {ENG['reloads']}")
            # занятость сверяется с /api/extra/perf: generate/check после генерации
            # отдаёт её текст и не пустеет — «непустой текст» не значит «занят»
            # (24.12.2026 на живом движке выгрузка не доезжала никогда)
            cfg.config.image_provider = "local"
            md28.save_pick({**md28.load_pick(), "unloaded": False})
            main_mod._engine_reload_at["ts"] = 0.0
            ENG["reloads"] = []
            b0 = _aio.run(engine28._engine_busy())
            k1 = _aio.run(main_mod._engine_reconcile_once(0))
            k2 = _aio.run(main_mod._engine_reconcile_once(k1))
            check("занятость: текст последней генерации в generate/check — движок свободен, выгрузка доезжает",
                  b0 is False and k2 == 0 and len(ENG["reloads"]) == 1
                  and ENG["reloads"][0].get("filename") == "skazitel.kcpps"
                  and md28.load_pick().get("unloaded") == "text", f"{b0} {k2} {ENG['reloads']}")
            ENG["idle"] = 0                 # модель отвечает посреди хода
            cfg.config.image_provider = "external"
            main_mod._engine_reload_at["ts"] = 0.0
            ENG["reloads"] = []
            busy_gen = _aio.run(engine28._engine_busy())
            g1 = _aio.run(main_mod._engine_reconcile_once(0))
            g2 = _aio.run(main_mod._engine_reconcile_once(g1))
            check("занятость: модель отвечает (perf idle=0) — перезагрузка не убивает ход",
                  busy_gen is True and len(ENG["reloads"]) == 0
                  and md28.load_pick().get("unloaded") == "text", f"{busy_gen} {g2} {ENG['reloads']}")
            ENG["queue"] = 2                # ждущие запросы — тоже занят
            check("занятость: очередь запросов к движку — занят", _aio.run(engine28._engine_busy()) is True, "")
            ENG["queue"], ENG["idle"] = 0, 1    # модель ответила, очередь пуста
            main_mod._engine_reload_at["ts"] = 0.0
            g3 = _aio.run(main_mod._engine_reconcile_once(0))
            g4 = _aio.run(main_mod._engine_reconcile_once(g3))
            check("занятость: модель освободилась — отложенная выгрузка доезжает",
                  g4 == 0 and len(ENG["reloads"]) == 1
                  and ENG["reloads"][0].get("filename") == "unload_model", f"{g4} {ENG['reloads']}")
            ENG["perf"] = False             # старый движок без perf: занятость видна лишь по художнику
            ENG["sd_progress"] = 0.4
            check("занятость: без perf занятость видна по прогрессу художника",
                  _aio.run(engine28._engine_busy()) is True, "")
            ENG["sd_progress"] = 0.0
            check("занятость: без perf и без рисования — движок не считается занятым",
                  _aio.run(engine28._engine_busy()) is False, "")
            ENG.update(perf=True, idle=1, queue=0, sd_progress=0.0)
            cfg.config.llm_provider, cfg.config.image_provider = "external", "local"
            md28.save_pick({**md28.load_pick(), "unloaded": "full"})
        finally:
            engine28._engine_reload_lock = real_lock28
        cfg.config.llm_provider, cfg.config.image_provider = "external", "local"

        # горячая смена при внешнем мастере: сразу nomodel, без загрузки текста
        (mdir28 / "pony-v6-xl-Q8_0.gguf").write_bytes(b"\0" * 700)
        md28.save_pick({**md28.load_pick(), "unloaded": "text"})
        saved_style28 = cfg.config.image_style
        main_mod._engine_reload_at["ts"] = 0.0
        ENG["reloads"] = []
        r = client.put("/api/engine/models", json={"text": "", "image": "pony-v6-xl-Q8_0.gguf"})
        j = r.json()
        check("hot-swap: принят", j.get("changed") is True and j.get("accepted") is True, str(j)[:160])
        check("hot-swap: не грузит текст (unloaded=text)", j.get("unloaded") == "text", str(j)[:160])
        ks28 = json.loads((mdir28 / "skazitel.kcpps").read_text(encoding="utf-8"))
        check("hot-swap: kcpps nomodel с новым художником",
              ks28.get("nomodel") is True and ks28.get("sdmodel", "").endswith("pony-v6-xl-Q8_0.gguf"),
              str(ks28)[:140])
        check("hot-swap: ровно один reload (без очереди на вторую выгрузку)",
              len(ENG["reloads"]) == 1, str(ENG["reloads"]))
        check("hot-swap: pick помечен text", md28.load_pick().get("unloaded") == "text", "")
        cfg.config.image_style = saved_style28
    finally:
        md28.MODELS_DIR, md28.PICK_PATH = saved28
        shutil.rmtree(mdir28, ignore_errors=True)

    # ---------- порты: единый источник в config.json ----------
    print("порты: централизация")
    from app.config import Config
    c1 = Config(engine_port=5099)
    check("engine_port перестраивает адреса движка",
          (c1.llm_base_url, c1.sd_base_url) == ("http://127.0.0.1:5099/v1", "http://127.0.0.1:5099"), "")
    c2 = Config(engine_port=5099, llm_base_url="https://api.example.com/v1",
                sd_base_url="http://elsewhere:1234")
    check("переопределённые на сторонние адреса не трогаются",
          (c2.llm_base_url, c2.sd_base_url) == ("https://api.example.com/v1", "http://elsewhere:1234"), "")
    c3 = Config()
    check("дефолтный порт ничего не перестраивает",
          (c3.llm_base_url, c3.sd_base_url) == ("http://127.0.0.1:5001/v1", "http://127.0.0.1:5001"), "")

    # ---------- T29. голос движка, книга-экспорт, история версий ----------
    print("T29 голос, экспорт, версии")
    import base64 as _b64
    from app import storage as st29
    gid = "c0ffee000001"   # 12 hex: load() теперь строго проверяет маску id
    game29 = {"id": gid, "title": "Приключение <Тест>", "setting": {"name": "Мрачный мир"},
              "mode": "classic", "length": "normal",
              "character": {"name": "Ария", "race": "эльф", "class": "следопыт"},
              "messages": [
                  {"role": "user", "content": "иду в лес"},
                  {"role": "assistant", "content": "Лес **тёмный** и *опасный*.\n- тропинка\n- овраг\n> шёпот"},
                  {"role": "system_roll", "content": "d20: 15"},
              ],
              "quests": [], "xp": 0, "chronicle": "", "images": [], "status": "active",
              "sampler": {}, "authors_note": "", "lore": []}
    st29.save(game29)
    try:
        for i in range(3):   # каждое сохранение рождает версию
            game29["messages"].append({"role": "user", "content": f"шаг {i}"})
            st29.save(game29)
        r = client.get(f"/api/games/{gid}/backups")
        j = r.json()
        check("версии: список отдаётся", r.status_code == 200 and len(j.get("backups", [])) >= 3,
              str(j)[:160])
        oldest = j["backups"][-1]
        counts = sorted(b["messages"] for b in j["backups"])
        check("версии: каждый снимок — своя стадия партии", counts == [3, 4, 5], str(counts))
        r = client.post(f"/api/games/{gid}/backups/{oldest['file']}/restore")
        check("версии: восстановление ок", r.status_code == 200, f"{r.status_code} {r.json()}")
        now29 = st29.load(gid)
        check("версии: партия откатилась к раннему состоянию",
              len(now29["messages"]) == oldest["messages"],
              f"{len(now29['messages'])} vs {oldest['messages']}")
        j2 = client.get(f"/api/games/{gid}/backups").json()
        check("версии: текущее состояние тоже стало бэкапом (откат отката)",
              len(j2["backups"]) == len(j["backups"]) + 1,
              f"{len(j2['backups'])} vs {len(j['backups'])}")
        r = client.post(f"/api/games/{gid}/backups/save_20200101_000000_dead.bak/restore")
        check("версии: чужое имя файла -> 404", r.status_code == 404, str(r.status_code))
        r = client.get("/api/games/nosuchgame99/backups")
        check("версии: нет партии -> 404", r.status_code == 404, str(r.status_code))

        # --- HTML-книга: экранирование, разметка мастера, картинки внутри ---
        img_dir = cfg.config.saves_dir / gid / "images"
        img_dir.mkdir(parents=True, exist_ok=True)
        (img_dir / "scene_1.png").write_bytes(b"\x89PNG-fake-bytes")
        game29["images"] = [{"file": "scene_1.png", "prompt": "лес", "mode": "scene", "ts": "x"}]
        game29["messages"][1]["content"] += "\n<script>alert(1)</script>"
        st29.save(game29)
        r = client.get(f"/api/games/{gid}/export/html")
        h = r.text
        check("книга: отдаётся вложением",
              r.status_code == 200 and "attachment" in r.headers.get("content-disposition", ""), "")
        check("книга: заголовок экранирован", "&lt;Тест&gt;" in h, h[:120])
        check("книга: разметка мастера отрендерена",
              "<b>тёмный</b>" in h and "<i>опасный</i>" in h
              and "<li>тропинка</li>" in h and "<blockquote>шёпот" in h, "")
        check("книга: html-внедрение не проходит",
              "<script>alert" not in h and "&lt;script&gt;" in h, "")
        check("книга: картинка внутри (data-url)", "data:image/png;base64," in h, "")
        # темы переплёта: light (по умолчанию) / dark / neon, мусорная = light
        check("книга: дефолтная тема — кремовая", "#faf7f0" in h, "")
        hd = client.get(f"/api/games/{gid}/export/html?theme=dark").text
        check("книга: тёмная тема — асфальт и золото",
              "#0d0f14" in hd and "#d4b06a" in hd and "#faf7f0" not in hd, "")
        hn = client.get(f"/api/games/{gid}/export/html?theme=neon").text
        check("книга: неоновая тема — изумруд с розовым",
              "#39e6a3" in hn and "#ff5c8a" in hn, "")
        hx = client.get(f"/api/games/{gid}/export/html?theme=pink").text
        check("книга: неизвестная тема откатывается к светлой", "#faf7f0" in hx, "")

        # --- озвучка и распознавание через движок ---
        ENG.update(tts=True, stt=True)
        st = client.get("/api/engine/models/status").json()
        check("статус: готовность голоса видна", (st.get("tts"), st.get("stt")) == (True, True), str(st))
        r = client.post("/api/tts", json={"text": "Лес шепчет."})
        check("tts: аудио движка проксируется",
              r.status_code == 200 and r.content.startswith(b"RIFF")
              and "audio" in r.headers.get("content-type", ""), str(r.status_code))
        r = client.post("/api/stt", json={"audio": "data:audio/wav;base64,"
                                             + _b64.b64encode(b"RIFFxx").decode()})
        jj = r.json()
        check("stt: текст распознан", (r.status_code, jj.get("text")) == (200, "продиктованное действие"),
              str(jj))
        check("stt: движку уходит audio_data",
              "audio_data" in (SEEN.get("stt_body_keys") or []), str(SEEN.get("stt_body_keys")))
        r = client.post("/api/tts", json={"text": "   "})
        check("tts: пустой текст -> 400", r.status_code == 400, str(r.status_code))
        ENG["tts"] = False
        r = client.post("/api/tts", json={"text": "тишина"})
        check("tts: без модели -> 502", r.status_code == 502, str(r.status_code))
        ENG.update(tts=False, stt=False)

        # --- голосовые модели в автодетекте ---
        vdir = Path(tempfile.mkdtemp(prefix="sk_voice_"))
        try:
            (vdir / "qwen3-30b.gguf").write_bytes(b"\0" * 3000)
            (vdir / "qwen3-tts-Q8_0.gguf").write_bytes(b"\0" * 900)
            (vdir / "whisper-medium-q5_1.gguf").write_bytes(b"\0" * 800)
            vscan = md.scan_models(vdir)
            voices = sorted(g.get("voice") for g in vscan["ggufs"] if g.get("voice"))
            check("голос: tts/stt модели распознаны", voices == ["stt", "tts"], str(voices))
            vpk = md.pick(vdir)
            check("голос: в pick отдельными ролями, мастером не становятся",
                  (vpk["text"], vpk.get("tts"), vpk.get("stt"))
                  == ("qwen3-30b.gguf", "qwen3-tts-Q8_0.gguf", "whisper-medium-q5_1.gguf"), str(vpk)[:160])
            vargs = md.build_args(vpk)
            check("голос: флаги --ttsmodel/--transcribemodel",
                  vargs[vargs.index("--ttsmodel") + 1].endswith("qwen3-tts-Q8_0.gguf")
                  and vargs[vargs.index("--transcribemodel") + 1].endswith("whisper-medium-q5_1.gguf"),
                  "")
            vks = md.build_kcpps(vpk)
            check("голос: kcpps несёт голосовые модели",
                  vks.get("ttsmodel", "").endswith("qwen3-tts-Q8_0.gguf")
                  and vks.get("transcribemodel", "").endswith("whisper-medium-q5_1.gguf"), "")
        finally:
            shutil.rmtree(vdir, ignore_errors=True)
    finally:
        shutil.rmtree(cfg.config.saves_dir / gid, ignore_errors=True)
        (cfg.config.saves_dir / f"{gid}.json").unlink(missing_ok=True)

    # ---------- T30. обход пути: /images и /api/games/{id} принимают только свои имена ----------
    print("T30 безопасность путей")
    gid30 = "a0d1beef0001"
    game30 = {"id": gid30, "title": "Пути", "setting": {"name": "Мир"}, "mode": "classic",
              "length": "normal",
              "character": {"name": "А", "race": "ч", "class": "в",
                            "stats": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10}},
              "messages": [], "quests": [], "xp": 0, "chronicle": "", "images": [], "status": "active",
              "sampler": {}, "authors_note": "", "lore": []}
    st30_dir = cfg.config.saves_dir / gid30 / "images"
    st30_dir.mkdir(parents=True, exist_ok=True)
    (st30_dir / "scene_120000_ab12cd.png").write_bytes(b"\x89PNG-fake")
    storage.save(game30)
    decoy = cfg.config.saves_dir / "secret30.json"
    decoy.write_text('{"ok": true}', encoding="utf-8")
    try:
        r = client.get(f"/images/{gid30}/scene_120000_ab12cd.png")
        check("пути: своя картинка отдаётся", r.status_code == 200, str(r.status_code))
        # %5C — обратный слэш проходит роутинг и на Windows является разделителем
        for url in (f"/images/{gid30}/..%5C..%5C..%5Csecret30.json",
                    f"/images/{gid30}/..%5C..%5C..%5C..%5Cconfig.json",
                    "/images/%2E%2E/whatever.png",
                    f"/images/{gid30}/C:%5CWindows%5Cwin.ini",
                    f"/images/{gid30}/scene_120000_ab12cd.png%5C..%5C..%5Cx"):
            r = client.get(url)
            check(f"пути: {url[:52]}… -> 404", r.status_code == 404, str(r.status_code))
        r = client.get("/api/games/achievements")
        check("пути: achievements не читается как партия (404, не 500)",
              r.status_code == 404, str(r.status_code))
        r = client.get("/api/games/..%5Csecret30")
        check("пути: обход id в /api/games -> 404", r.status_code == 404, str(r.status_code))
        r = client.get(f"/api/games/{gid30}")
        check("пути: своя партия читается", r.status_code == 200, str(r.status_code))
        # save() с левым id не пишет вне saves/
        try:
            storage.save({"id": "..\\evil", "messages": []})
            check("пути: save с левым id отвергнут", False, "не raised")
        except ValueError:
            check("пути: save с левым id отвергнут", True, "")
        check("пути: файла-фантома нет", not (cfg.config.saves_dir.parent / "evil.json").exists(), "")
        # битый сейв — 404 и живые бэкап-эндпоинты, а не 500
        broken = "deadbeef0001"
        (cfg.config.saves_dir / f"{broken}.json").write_text("{битый json", encoding="utf-8")
        r = client.get(f"/api/games/{broken}")
        check("пути: битый сейв -> 404 (не 500)", r.status_code == 404, str(r.status_code))
        r = client.get(f"/api/games/{broken}/backups")
        check("пути: бэкапы битого сейва не 500", r.status_code != 500, str(r.status_code))
        (cfg.config.saves_dir / f"{broken}.json").unlink(missing_ok=True)
    finally:
        shutil.rmtree(cfg.config.saves_dir / gid30, ignore_errors=True)
        decoy.unlink(missing_ok=True)

    # ---------- T31. волна A: инъекции и утечка ключа ----------
    print("T31 sanitize входов")
    gid31 = "b17ba11a0001"
    game31 = {"id": gid31, "title": "Сан", "setting": {"name": "Мир"}, "mode": "classic",
              "length": "normal",
              "character": {"name": "Б", "race": "ч", "class": "в",
                            "stats": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10}},
              "messages": [], "quests": [], "xp": 0, "chronicle": "", "images": [], "status": "active",
              "sampler": {}, "authors_note": "", "lore": []}
    storage.save(game31)
    try:
        # портрет-инъекция отсекается маской имени картинки
        r = client.put(f"/api/games/{gid31}/lore", json={"lore": [{
            "title": "Трактирщик", "content": "Наливает эль",
            "portrait": 'x" onerror="fetch(\'http://evil/\')'}]})
        j = r.json()
        check("sanitize: портрет-инъекция -> пустая строка",
              r.status_code == 200 and j and j[0].get("portrait") == "", str(j)[:160])
        r = client.put(f"/api/games/{gid31}/lore", json={"lore": [{
            "title": "Трактирщик", "content": "Наливает эль", "portrait": "npc_120000_ab12cd.png"}]})
        check("sanitize: честное имя портрета живёт",
              r.json()[0].get("portrait") == "npc_120000_ab12cd.png", str(r.json())[:120])

        # золото героя клэмпится в число — XSS через gold закрыт
        r = client.post(f"/api/games/{gid31}/character", json={"character": {
            "name": "Б", "race": "ч", "class": "в",
            "stats": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10},
            "max_hp": 15, "gold": "<img src=x onerror=alert(1)>"}})
        j = r.json()
        check("sanitize: gold-инъекция -> число",
              r.status_code == 200 and isinstance(j.get("gold"), int), str(j)[:120])

        # смена адреса внешнего API без ключа не отправляет старый ключ на новый адрес
        os.environ[cfg.config.api_key_env] = "OLD-SECRET-KEY"
        try:
            r = client.put("/api/settings/llm", json={
                "provider": "external", "base_url": "http://evil.invalid/v1", "model": "x"})
            check("ключ: смена адреса без ключа -> 400",
                  r.status_code == 400 and "ключ" in r.json().get("detail", ""),
                  f"{r.status_code} {str(r.json())[:120]}")
            r = client.put("/api/settings/llm", json={
                "provider": "external", "base_url": "http://evil.invalid/v1", "model": "x",
                "api_key": "NEW"})
            check("ключ: с явным ключом применение идёт (дальше health решает)",
                  r.status_code == 200, str(r.status_code))
        finally:
            os.environ.pop(cfg.config.api_key_env, None)
        restore_cfg()

        # секрет MP читается из заголовка (не оседает в query-логах)
        upd = storage.load(gid31)
        upd["mp"] = {"invite_token": "t" * 12,
                     "players": [{"player_id": "p" * 8, "secret": "s" * 16,
                                  "name": "Ведущий", "is_host": True}],
                     "round": 0, "pending": []}
        storage.save(upd)
        r = client.get(f"/api/games/{gid31}/mp/state", headers={"X-Mp-Secret": "s" * 16})
        check("mp: секрет из заголовка X-Mp-Secret принимается",
              r.status_code == 200, f"{r.status_code} {str(r.json())[:120]}")
        r = client.get(f"/api/games/{gid31}/mp/state?secret={'s' * 16}")
        check("mp: старый способ через query тоже жив (совместимость)",
              r.status_code == 200, str(r.status_code))
    finally:
        shutil.rmtree(cfg.config.saves_dir / gid31, ignore_errors=True)
        (cfg.config.saves_dir / f"{gid31}.json").unlink(missing_ok=True)

    # ---------- T32. дым: эндпоинты без покрытия ----------
    print("T32 дым непокрытых эндпоинтов")
    gid32 = "abad0e5c0001"
    game32 = {"id": gid32, "title": "Дым", "setting": {"name": "Мир"}, "mode": "classic",
              "length": "normal",
              "character": {"name": "Г", "race": "ч", "class": "в",
                            "stats": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10},
                            "hp": 15, "max_hp": 15, "gold": 5},
              "messages": [{"role": "user", "content": "привет", "ts": "1"},
                           {"role": "assistant", "content": "Здравствуй.", "ts": "2"}],
              "quests": [], "xp": 0, "chronicle": "", "images": [], "status": "active",
              "sampler": {}, "authors_note": "", "lore": []}
    storage.save(game32)
    try:
        r = client.post(f"/api/games/{gid32}/dice", json={"expr": "1d20+5"})
        check("дым: /dice 200 с разбором",
              r.status_code == 200 and "total" in (r.json() or {}), str(r.json())[:120])
        r = client.patch(f"/api/games/{gid32}/messages/1", json={"content": "Привет и привет."})
        check("дым: PATCH сообщения",
              r.status_code == 200 and storage.load(gid32)["messages"][1]["content"] == "Привет и привет.",
              str(r.json())[:120])
        r = client.delete(f"/api/games/{gid32}/messages/1")
        check("дым: DELETE сообщения (глава/том не ломаются)",
              r.status_code == 200 and len(storage.load(gid32)["messages"]) == 1, "")
        r = client.put(f"/api/games/{gid32}/note", json={"text": "не забыть факел"})
        check("дым: PUT заметки", r.status_code == 200 and storage.load(gid32)["authors_note"] == "не забыть факел", "")
        r = client.put("/api/settings/flags", json={"auto_npc_portraits": True})
        check("дым: PUT флага авто-портретов", r.status_code == 200 and r.json().get("auto_npc_portraits") is True, "")
        client.put("/api/settings/flags", json={"auto_npc_portraits": False})
        check("дым: GET /api/status отвечает", isinstance(client.get("/api/status").json(), dict), "")
        check("дым: GET /api/settings-list", isinstance(client.get("/api/settings-list").json(), dict), "")
        check("дым: GET /api/modes", isinstance(client.get("/api/modes").json(), dict), "")
        r = client.get(f"/api/games/{gid32}/export")
        check("дым: MD-экспорт отдаёт текст", r.status_code == 200 and "Здравствуй" not in r.text
              and "привет" in r.text, str(r.status_code))
        upd = storage.load(gid32)
        upd["mp"] = {"invite_token": "abc123def456", "players": [], "round": 0, "pending": []}
        storage.save(upd)
        r = client.get("/join/abc123def456")
        check("дым: /join/{token} отдаёт SPA", r.status_code == 200 and "html" in r.headers.get("content-type", ""), "")
        check("дым: SPA подключает активы абсолютными путями (не /join/style.css)",
              r.text.count('href="/style.css?') + r.text.count('src="/app.js?')
              + r.text.count('src="/icons.js?') == 3, "")
        r = client.get("/join/ffffffffffff")
        check("дым: /join hex-токен не из сейва — тоже SPA (валидность покажет экран входа)",
              r.status_code == 200, str(r.status_code))
        r = client.get("/join/несуществующийтокен")
        check("дым: /join не-токен (запрос актива) -> 404, а не HTML",
              r.status_code == 404, str(r.status_code))
        r = client.get(f"/api/games/{gid32}/bogus")
        check("дым: неизвестный маршрут -> 404 (не статика)", r.status_code in (404, 405), str(r.status_code))
    finally:
        shutil.rmtree(cfg.config.saves_dir / gid32, ignore_errors=True)
        (cfg.config.saves_dir / f"{gid32}.json").unlink(missing_ok=True)

    # ---------- T33. «Продолжить» и регенерация: текст не теряется, свайпы не дублируют ----------
    print("T33 продолжение и регенерация")
    # _int: дробные JSON-числа не обнуляются (регрессия волны C)
    check("_int: float 25.0 -> 25", main_mod._int(25.0) == 25, str(main_mod._int(25.0)))
    check("_int: строка «−4» -> -4", main_mod._int("−4") == -4, str(main_mod._int("−4")))
    check("_int: None -> 0", main_mod._int(None) == 0, "")
    check("_int: «много» -> 0", main_mod._int("много") == 0, "")

    gid33 = "c0nt1nue00001"[:12].ljust(12, "0") if False else "c0771fac0001"
    game33 = {"id": gid33, "title": "Проба", "setting": {"name": "Мир"}, "mode": "classic",
              "length": "normal",
              "character": {"name": "Вея", "race": "ч", "class": "в",
                            "stats": {"str": 10, "dex": 10, "con": 10, "int": 10, "wis": 10, "cha": 10},
                            "hp": 12, "max_hp": 15, "gold": 5, "level": 1},
              "messages": [{"role": "user", "content": "иду", "ts": "1"},
                           {"role": "assistant", "content": "Ты идёшь по лесу.", "ts": "2"}],
              "quests": [], "xp": 0, "chronicle": "", "images": [], "status": "active",
              "sampler": {}, "authors_note": "", "lore": []}
    storage.save(game33)

    t33_calls = {"stream": 0, "state": 0}

    def patch_llm(stream_text, state=None, during_stream=None):
        saved_stream, saved_state = main_mod.llm.chat_stream, turn_mod.extract_state

        async def fake_stream(history, **kw):
            t33_calls["stream"] += 1
            if during_stream:
                during_stream()          # правка игрока, случившаяся во время генерации
            yield stream_text

        async def fake_state(text):
            t33_calls["state"] += 1
            return dict(state or {})

        main_mod.llm.chat_stream, turn_mod.extract_state = fake_stream, fake_state
        return saved_stream, saved_state

    try:
        # 1) продолжение: текст дописывается, прогресс применяется, float-урон работает
        saved = patch_llm(" Герой нашёл меч.",
                          {"hp_change": -2.0, "xp_award": 150, "gold_change": 5,
                           "inventory_add": ["Ржавый ключ"]})
        try:
            r = client.post(f"/api/games/{gid33}/continue")
        finally:
            main_mod.llm.chat_stream, turn_mod.extract_state = saved
        g = storage.load(gid33)
        check("продолжение: текст дописан в последнюю реплику",
              "Герой нашёл меч." in (g["messages"][-1]["content"]), str(g["messages"][-1])[:120])
        check("продолжение: float-урон применён (12-2+3 хил уровня=13)", g["character"]["hp"] == 13,
              str(g["character"]["hp"]))
        check("продолжение: xp и уровень дошли", (g["xp"], g["character"].get("level")) == (150, 2),
              f"{g['xp']} {g['character'].get('level')}")
        check("продолжение: находка в pending",
              "Ржавый ключ" in (g["character"].get("pending_loot") or []), "")

        # 2) правка последней реплики ВО ВРЕМЯ продолжения: сохраняется и дополняется
        storage.save(game33)   # откат к исходному
        def edit_during():
            fr = storage.load(gid33)
            fr["messages"][-1]["content"] = "Ты бредёшь по чаще (правка игрока)."
            fr["quests"] = [{"title": "Правка во время стрима", "status": "active"}]
            storage.save(fr)
        saved = patch_llm(" Ветер усиливается.", {}, during_stream=edit_during)
        try:
            r = client.post(f"/api/games/{gid33}/continue")
        finally:
            main_mod.llm.chat_stream, turn_mod.extract_state = saved
        g = storage.load(gid33)
        check("продолжение: правка игрока пережила стрим",
              "правка игрока" in g["messages"][-1]["content"], str(g["messages"][-1])[:120])
        check("продолжение: текст дописан к правленой версии",
              "Ветер усиливается." in g["messages"][-1]["content"], str(g["messages"][-1])[:140])
        check("продолжение: квест правки пережил стрим",
              any(q.get("title") == "Правка во время стрима" for q in g["quests"]), str(g["quests"])[:120])

        # 3) смерть в продолжении: событие death с именем, хил уровня не поднимает мёртвого
        g2 = dict(game33)
        g2["character"] = {**game33["character"], "hp": 1, "max_hp": 15}
        storage.save(g2)
        saved = patch_llm(" Смертельный удар.", {"hp_change": -5, "xp_award": 150})
        try:
            r = client.post(f"/api/games/{gid33}/continue")
            body = r.text
        finally:
            main_mod.llm.chat_stream, turn_mod.extract_state = saved
        g = storage.load(gid33)
        check("продолжение: смерть — hp 0", g["character"]["hp"] == 0, str(g["character"]["hp"]))
        check("продолжение: death-событие с именем",
              'event: death' in body and "Вея" in body.split("event: death")[-1], body[-160:])
        check("продолжение: хил уровня не поднял мёртвого (hp 0 при max 18)",
              g["character"]["hp"] == 0 and g["character"]["max_hp"] == 18,
              f"{g['character']['hp']}/{g['character']['max_hp']}")

        # 4) регенерация: старый ответ вытесняется, дубликатов нет
        storage.save(game33)
        saved = patch_llm("Совсем другой поворот.")
        try:
            r = client.post(f"/api/games/{gid33}/regenerate")
        finally:
            main_mod.llm.chat_stream, turn_mod.extract_state = saved
        g = storage.load(gid33)
        check("регенерация: сообщений столько же (дублей нет)",
              len(g["messages"]) == 2, str([m["content"][:20] for m in g["messages"]]))
        check("регенерация: новый вариант на месте",
              "Совсем другой поворот." in g["messages"][-1]["content"], "")
        check("регенерация: варианты накоплены в swipes",
              (g["messages"][-1].get("swipes") or [])[:1] == ["Ты идёшь по лесу."],
              str(g["messages"][-1].get("swipes"))[:120])
        check("сентинели: продолжение/регенерация шли через фейки",
              (t33_calls["stream"] >= 4, t33_calls["state"] >= 4), str(t33_calls))
    finally:
        shutil.rmtree(cfg.config.saves_dir / gid33, ignore_errors=True)
        (cfg.config.saves_dir / f"{gid33}.json").unlink(missing_ok=True)

    # ---------- релизы: версия приложения и хелпер ----------
    print("релизы: версия")
    from app.config import APP_VERSION
    check("версия приложения в формате X.Y.Z",
          bool(re.fullmatch(r"\d+\.\d+\.\d+", APP_VERSION)), APP_VERSION)
    j = client.get("/api/settings").json()
    check("версия отдаётся в /api/settings", j.get("app_version") == APP_VERSION, str(j.get("app_version")))
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("make_release", ROOT / "stack" / "make_release.py")
    _mr = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mr)
    check("bump: patch/minor/major",
          (_mr.bump_version("1.2.3", "patch"), _mr.bump_version("1.2.3", "minor"),
           _mr.bump_version("1.2.3", "major")) == ("1.2.4", "1.3.0", "2.0.0"), "")
    check("версия читается из config.py", _mr.read_version() == APP_VERSION, _mr.read_version())
    _wf = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    check("workflow: релиз по тегам v* с прогоном тестов",
          'tags: ["v*"]' in _wf and "run_tests.py" in _wf, "")
    # тесты на каждый пуш/PR — tests.yml; второй workflow с тем же именем гнал бы их дважды
    _all_wf = {p.name: p.read_text(encoding="utf-8") for p in (ROOT / ".github" / "workflows").glob("*.yml")}
    _wf_names = [m.group(1).strip() for t in _all_wf.values()
                 for m in [re.search(r"^name:\s*(.+)$", t, re.M)] if m]
    check("workflow: у каждого есть имя, имена уникальны (дубль гнал бы тесты дважды)",
          len(_wf_names) == len(_all_wf) == len(set(_wf_names)), str(sorted(_all_wf)))
    _tw = _all_wf.get("tests.yml", "")
    check("workflow: тесты на каждый пуш в main и каждый pull request",
          "branches: [main]" in _tw and "pull_request:" in _tw and "run_tests.py" in _tw, "")
    # CI на Node 24 (24.12.2026): действия на Node 20 GitHub исполняет на 24 принудительно
    # и предупреждает на каждом прогоне — годятся только мажоры с исполнением на Node 24;
    # новое действие сюда придётся вписать осознанно, узнав его среду исполнения
    _node24_min = {"actions/checkout": 5, "actions/setup-node": 5, "actions/setup-python": 6,
                   "actions/upload-artifact": 6, "softprops/action-gh-release": 3}
    _uses = [(m.group(1), int(m.group(2))) for t in _all_wf.values()
             for m in re.finditer(r"uses:\s*([\w.-]+/[\w.-]+)@v(\d+)\b", t)]
    _node = re.findall(r'node-version:\s*"?(.+?)"?\s*$', "\n".join(_all_wf.values()), re.M)
    check("workflow: все действия — мажоры на Node 24, шаги — на Node 24",
          bool(_uses) and all(a in _node24_min and v >= _node24_min[a] for a, v in _uses)
          and bool(_node) and set(_node) == {"24"}, f"{_uses} node-version={_node}")

    print(f"\nИтог: ok={passed} FAIL={failed}")
finally:
    restore_cfg()
    cfg.config.saves_dir = _saved_saves_dir
    md_glob.MODELS_DIR, md_glob.PICK_PATH = _saved_md_glob
    shutil.rmtree(_md_island, ignore_errors=True)
    settings_mod.save_config = _real_save_config
    llm._local = SAVED_LOCAL
    shutil.rmtree(SAVES, ignore_errors=True)
    srv.shutdown()
sys.exit(1 if failed else 0)
