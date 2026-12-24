# -*- coding: utf-8 -*-
"""Очередь картинок: художник рисует строго по одной, ждущие упорядочены
по приоритету (ручная и проверка художника → авто-арт → портрет НПС),
ждущее задание можно снять. Запуск: python stack/test_image_queue.py
(движок не нужен)."""
from __future__ import annotations

import asyncio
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
import app.engine as engine_mod  # noqa: E402
import app.games as games_mod  # noqa: E402
import app.main as m  # noqa: E402

PASS = 0
FAIL = 0


def check(name: str, cond, extra: str = "") -> None:
    global PASS, FAIL
    ok = cond is True
    print(f"[{'ok' if ok else 'FAIL'}] {name}" + (f" · {extra}" if extra and not ok else ""))
    PASS, FAIL = PASS + ok, FAIL + (not ok)


TMP = Path(tempfile.mkdtemp(prefix="sf_imgq_"))
_SNAP = {"saves_dir": config.config.saves_dir, "image_provider": config.config.image_provider}
config.config.saves_dir = TMP
config.config.image_provider = "local"   # цепочка художника — только локальная ветка

GAME = "aaaabbbbcccc"
_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
STATE = {"running": 0, "max": 0, "order": []}   # что делал фейковый художник
RULES: dict = {}        # промпт -> корутина: как художник ведёт себя с этой картинкой
REAL = (images._gen_local, games_mod.translate_scene, images.httpx, engine_mod.httpx)


async def fake_local(game_id, prompt_en, mode):
    """Фейковая локальная ветка: считает одновременность и порядок вызовов."""
    STATE["running"] += 1
    STATE["max"] = max(STATE["max"], STATE["running"])
    STATE["order"].append(prompt_en)
    try:
        rule = RULES.get(prompt_en)
        if rule is not None:
            await rule()
        else:
            await asyncio.sleep(0.01)
    finally:
        STATE["running"] -= 1
    return {"file": f"{mode}_fake_{prompt_en}.png", "prompt": prompt_en, "mode": mode,
            "origin": "local", "ts": ""}


def reset():
    STATE.update(running=0, max=0, order=[])
    RULES.clear()
    assert not images.queue.pending, "очередь предыдущего теста не опустела"


async def hold_on(event: asyncio.Event):
    async def rule():
        await event.wait()

    return rule


async def settle():
    """Дать задачам дойти до постановки/старта в очереди."""
    for _ in range(6):
        await asyncio.sleep(0.01)


def run_scenario(coro, timeout: float = 20.0):
    """Сценарий с предохранителем: зависшая очередь роняет набор, а не вешает его."""
    return asyncio.run(asyncio.wait_for(coro, timeout))


# ---------- сама очередь (одна петля событий) ----------
def t_strictly_one():
    """Шесть картинок трёх видов сразу — художник ни разу не рисовал две."""
    async def scenario():
        jobs = [images.generate(GAME, f"m{i}", "scene") for i in range(3)]
        jobs += [images.generate(f"aaaa{i:08x}", f"a{i}", "scene", kind="auto") for i in range(2)]
        jobs.append(images.generate(GAME, "n0", "npc", kind="npc", label="портрет НПС: X"))
        return await asyncio.gather(*jobs)

    reset()
    metas = run_scenario(scenario())
    check("строго по одной: максимум одновременных рисунков", STATE["max"] == 1, str(STATE["max"]))
    check("все шесть картинок вернулись своим владельцам",
          sorted(x["prompt"] for x in metas) == ["a0", "a1", "m0", "m1", "m2", "n0"]
          and all(x["origin"] == "local" for x in metas), str([x["prompt"] for x in metas]))
    check("после опустевания очередь не занята", images.queue.pending is False)


def t_priority():
    """Идущая картинка не прерывается; ждущие берутся ручные → авто-арт → портрет НПС."""
    async def scenario():
        release = asyncio.Event()
        reset()
        RULES["first"] = await hold_on(release)
        first = asyncio.create_task(images.generate(GAME, "first", "npc", kind="npc", label="портрет НПС: Первый"))
        await settle()                                   # первая уже рисует
        waiters = [
            asyncio.create_task(images.generate(GAME, "w-auto-1", "scene", kind="auto")),
            asyncio.create_task(images.generate(GAME, "w-npc", "npc", kind="npc")),
            asyncio.create_task(images.generate(GAME, "w-manual", "scene")),
            asyncio.create_task(images.generate("dddd0000cccc", "w-auto-2", "scene", kind="auto")),
            asyncio.create_task(images.generate(GAME, "w-health", "health", kind="health", label="проверка художника")),
        ]
        await settle()
        snap = images.queue.snapshot()
        release.set()
        await asyncio.gather(first, *waiters)
        return snap

    reset()
    snap = run_scenario(scenario())
    kinds = [j["kind"] for j in snap["waiting"]]
    check("идущая картинка рисует: в снимке она активна, ждущие — остальные пять",
          snap["active"]["label"] == "портрет НПС: Первый" and snap["active"]["elapsed"] >= 0
          and len(snap["waiting"]) == 5, str(snap))
    check("ждущие упорядочены: ручная, проверка → авто-арт → портрет НПС",
          kinds == ["manual", "health", "auto", "auto", "npc"], str(kinds))
    check("фактический порядок рисунка совпадает с очередью",
          STATE["order"] == ["first", "w-manual", "w-health", "w-auto-1", "w-auto-2", "w-npc"], str(STATE["order"]))


def t_snapshot_and_cancel():
    async def scenario():
        release = asyncio.Event()
        reset()
        RULES["run"] = await hold_on(release)
        running = asyncio.create_task(images.generate(GAME, "run", "scene", job_id="job-run-0001"))
        w1 = asyncio.create_task(images.generate(GAME, "w1", "scene", job_id="job-w1-00001"))
        w2 = asyncio.create_task(images.generate(GAME, "w2", "npc", kind="npc", job_id="job-w2-00002"))
        await settle()
        out = {
            "pos": (images.queue.snapshot("job-run-0001")["position"],
                    images.queue.snapshot("job-w1-00001")["position"],
                    images.queue.snapshot("job-w2-00002")["position"],
                    images.queue.snapshot("job-nope-00000")["position"]),
            "waiting": images.queue.snapshot()["waiting"],
            "cancel": (images.queue.cancel("job-run-0001"), images.queue.cancel("job-w1-00001"),
                       images.queue.cancel("job-w1-00001")),
        }
        release.set()
        out["results"] = await asyncio.gather(running, w1, w2, return_exceptions=True)
        return out

    reset()
    out = run_scenario(scenario())
    check("позиция: у идущего 0, у ждущих 1 и 2, чужого нет", out["pos"] == (0, 1, 2, None), str(out["pos"]))
    check("индикатор получает id/вид/режим/партию/подпись — без промпта",
          sorted(out["waiting"][0]) == ["game_id", "id", "kind", "label", "mode"]
          and out["waiting"][0]["game_id"] == GAME, str(out["waiting"]))
    r = out["results"]
    check("снятый ждущий получил ImageQueueCancelled, остальные дорисованы",
          isinstance(r[0], dict) and isinstance(r[1], images.ImageQueueCancelled) and "отменено" in str(r[1])
          and isinstance(r[2], dict), str(r))
    check("отмена: идущий — 'running', ждущий — 'cancelled', повторно — 'missing'",
          out["cancel"] == ("running", "cancelled", "missing"), str(out["cancel"]))
    check("снятая картинка не рисовалась", STATE["order"] == ["run", "w2"], str(STATE["order"]))
    check("клиентский id задания сохраняется в снимке", all(j["id"].startswith("job-") for j in out["waiting"]))


def t_supersede():
    """Авто-арт быстрой серии ходов: ждущий авто-арт той же партии заменяется новым,
    чужой партии — нет."""
    async def scenario():
        release = asyncio.Event()
        reset()
        RULES["block"] = await hold_on(release)
        block = asyncio.create_task(images.generate(GAME, "block", "scene"))
        await settle()
        old = asyncio.create_task(images.generate(GAME, "auto-old", "scene", kind="auto"))
        await settle()
        new = asyncio.create_task(images.generate(GAME, "auto-new", "scene", kind="auto"))
        other = asyncio.create_task(images.generate("dddd0000cccc", "auto-other", "scene", kind="auto"))
        await settle()
        labels = [j["label"] for j in images.queue.snapshot()["waiting"]]
        release.set()
        results = await asyncio.gather(block, old, new, other, return_exceptions=True)
        return labels, results

    reset()
    labels, results = run_scenario(scenario())
    check("авто-арт: ждущий заменён — рисуют блокирующая, новая и чужая",
          STATE["order"] == ["block", "auto-new", "auto-other"], str(STATE["order"]))
    check("авто-арт: владелец заменённого получил ImageQueueCancelled",
          isinstance(results[1], images.ImageQueueCancelled) and "заменено" in str(results[1])
          and isinstance(results[2], dict) and isinstance(results[3], dict), str(results))
    check("снимок до выпуска: в очереди новая и чужая", labels == ["", ""], str(labels))


def t_failure_keeps_queue():
    async def boom():
        raise RuntimeError("движок споткнулся")

    async def scenario():
        reset()
        RULES["bad"] = boom
        return await asyncio.gather(
            images.generate(GAME, "bad", "scene"),
            images.generate(GAME, "good", "scene", kind="auto"),
            return_exceptions=True)

    out = run_scenario(scenario())
    check("сбой одной картинки достался её владельцу, очередь пошла дальше",
          isinstance(out[0], images.ImageGenError) and "движок споткнулся" in str(out[0])
          and isinstance(out[1], dict) and out[1]["prompt"] == "good", str(out))
    check("после сбоя очередь не зависла", not images.queue.pending)


def t_handoff():
    """Постановка вслед за заканчивающейся картинкой (в том числе на самом краю выхода
    рабочего) не остаётся без исполнителя: сироту ловит тайм-аут."""
    async def scenario():
        done, peak = [], 0
        for i in range(24):
            reset()

            async def delayed(delay=(0.002, 0.006, 0.012, 0.02)[i % 4]):
                await asyncio.sleep(delay)
                return await images.generate(GAME, "B", "scene")

            results = await asyncio.wait_for(asyncio.gather(
                images.generate(GAME, "A", "scene"), delayed(), return_exceptions=True), timeout=3)
            peak = max(peak, STATE["max"])
            done.append(all(isinstance(r, dict) for r in results) and not images.queue.pending)
        return done, peak

    done, peak = run_scenario(scenario())
    check("24 постановки вразнобой к заканчивающейся картинке — все исполнены, очередь пуста",
          all(done) and peak == 1, f"не исполнены: {[i for i, x in enumerate(done) if not x]}, пик одновременных {peak}")


def t_engine_busy():
    """Пока в очереди есть работа, движок считается занятым — перезагрузка его не убьёт."""
    polled = []

    def idle_engine(timeout=None, **kw):
        def handler(request):
            polled.append(request.url.path)
            return httpx.Response(200, json={"progress": 0, "results": []})

        return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=timeout)

    async def scenario():
        release = asyncio.Event()
        reset()
        RULES["hold"] = await hold_on(release)
        engine_mod.httpx = SimpleNamespace(AsyncClient=idle_engine, Timeout=httpx.Timeout, HTTPError=httpx.HTTPError)
        try:
            task = asyncio.create_task(images.generate(GAME, "hold", "scene"))
            await settle()
            busy = await engine_mod._engine_busy()
            during = list(polled)
            release.set()
            await task
            idle = await engine_mod._engine_busy()
        finally:
            engine_mod.httpx = REAL[2]
        return busy, during, idle, len(polled)

    busy, during, idle, polled = run_scenario(scenario())
    check("перезагрузка не начинается, пока в очереди есть работа", busy is True)
    check("занятость очереди видна без опроса движка", during == [], str(during))
    check("пустая очередь движок не держит: опрос идёт и отвечает «свободен»", idle is False and polled > 0)


# ---------- через HTTP: /image, статус, отмена, проверка художника ----------
def _new_game() -> dict:
    g = storage.new_game("Очередь", "dark_fantasy", "", "classic", "normal")
    g["messages"] = [{"role": "assistant", "content": "Сцена у костра.", "ts": "1"}]
    storage.save(g)
    return g


def t_api():
    async def scenario():
        async def fake_translate(scene: str) -> str:
            fake_translate.n += 1
            return f"tr{fake_translate.n}"
        fake_translate.n = 0
        games_mod.translate_scene = fake_translate
        app = m.app
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as ac:
            g = _new_game()
            gid = g["id"]
            release = asyncio.Event()
            reset()
            RULES["portrait"] = await hold_on(release)
            # фоновый портрет НПС уже рисует; приходят ручная картинка и авто-арт
            bg = asyncio.create_task(images.generate(gid, "portrait", "npc", kind="npc", label="портрет НПС: Лариса"))
            await settle()
            manual = asyncio.create_task(ac.post(f"/api/games/{gid}/image",
                                                 json={"mode": "scene", "job_id": "cl-manual-0001"}))
            auto = asyncio.create_task(ac.post(f"/api/games/{gid}/image", json={"mode": "scene", "auto": True}))
            await settle()
            out = {}
            out["status"] = (await ac.get("/api/images/queue", params={"job_id": "cl-manual-0001"})).json()
            out["cancel_running"] = (await ac.delete("/api/images/queue/" + out["status"]["active"]["id"])).status_code
            out["cancel_missing"] = (await ac.delete("/api/images/queue/nope0000")).status_code
            out["bad_id"] = (await ac.post(f"/api/games/{gid}/image", json={"mode": "scene", "job_id": "плохой id!"})).status_code
            release.set()
            r_manual, r_auto = await asyncio.gather(manual, auto)
            await bg
            out["manual"] = (r_manual.status_code, r_manual.json().get("origin"))
            out["auto"] = (r_auto.status_code, r_auto.json().get("origin"))
            out["order"] = list(STATE["order"])
            out["saved"] = sorted(im["mode"] for im in storage.load(gid)["images"])
            out["empty"] = (await ac.get("/api/images/queue")).json()

            # отмена ждящего через API: его владелец получает 409
            release2 = asyncio.Event()
            reset()
            RULES["bg-2"] = await hold_on(release2)
            bg = asyncio.create_task(images.generate(gid, "bg-2", "npc", kind="npc"))
            await settle()
            waiting = asyncio.create_task(ac.post(f"/api/games/{gid}/image",
                                                  json={"mode": "scene", "job_id": "cl-wait-00001"}))
            await settle()
            out["cancel_waiting"] = (await ac.delete("/api/images/queue/cl-wait-00001")).json()
            r_wait = await waiting
            release2.set()
            await bg
            out["cancelled"] = (r_wait.status_code, r_wait.json().get("detail"))
            out["after_cancel"] = STATE["order"]
        games_mod.translate_scene = REAL[1]
        return out

    out = run_scenario(scenario())
    st = out["status"]
    check("/image: пока портрет НПС рисует, ручная картинка и авто-арт ждут",
          st["active"]["kind"] == "npc" and st["active"]["label"] == "портрет НПС: Лариса"
          and [w["kind"] for w in st["waiting"]] == ["manual", "auto"], str(st))
    check("статус: своя ручная картинка — первая в очереди",
          st["position"] == 1 and st["waiting"][0]["label"] == "иллюстрация сцены"
          and st["waiting"][1]["label"].startswith("авто-арт"), str(st))
    check("отмена через API: идущего — 409, отсутствующего — 404",
          (out["cancel_running"], out["cancel_missing"]) == (409, 404), str((out["cancel_running"], out["cancel_missing"])))
    check("/image: некорректный id задания — 400 (и не в очередь)", out["bad_id"] == 400)
    check("порядок рисунка: портрет НПС → ручная → авто-арт",
          out["order"] == ["portrait", "tr1", "tr2"], str(out["order"]))
    check("обе картинки нарисованы и записаны в партию (портрет НПС ставился в очередь напрямую)",
          out["manual"] == (200, "local") and out["auto"] == (200, "local")
          and out["saved"] == ["scene", "scene"], str((out["manual"], out["auto"], out["saved"])))
    check("после работы очередь пуста", out["empty"] == {"active": None, "waiting": [], "position": None}, str(out["empty"]))
    check("отмена ждущего через API: снято, владелец получил 409 «задание отменено»",
          out["cancel_waiting"] == {"ok": True, "id": "cl-wait-00001"}
          and out["cancelled"][0] == 409 and "отменено" in str(out["cancelled"][1]), str(out["cancelled"]))
    check("снятая через API картинка не рисовалась", out["after_cancel"] == ["bg-2"], str(out["after_cancel"]))


def t_health_waits():
    """Проверка художника тоже рисует — и ждёт своей очереди, а не спорит за движок."""

    def factory(timeout=None, headers=None, **kw):
        def handler(request):
            return httpx.Response(200, json={"images": [_PNG]})
        return httpx.AsyncClient(transport=httpx.MockTransport(handler), headers=headers or {}, timeout=timeout or 10.0)

    async def scenario():
        images.httpx = SimpleNamespace(Timeout=httpx.Timeout, AsyncClient=factory)
        release = asyncio.Event()
        reset()
        RULES["hold"] = await hold_on(release)
        try:
            bg = asyncio.create_task(images.generate(GAME, "hold", "scene"))
            await settle()
            probe = asyncio.create_task(images.health_image("local"))
            await settle()
            waiting = [(j["kind"], j["label"]) for j in images.queue.snapshot()["waiting"]]
            done_early = probe.done()
            release.set()
            await bg
            return waiting, done_early, await probe
        finally:
            images.httpx = REAL[2]

    reset()
    waiting, done_early, result = run_scenario(scenario())
    check("проверка художника ждёт идущую картинку", waiting == [("health", "проверка художника")] and done_early is False,
          str(waiting))
    check("проверка художника нарисовала после неё", result.get("ok") is True and STATE["order"] == ["hold"], str(result))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    images._gen_local = fake_local
    try:
        t_strictly_one()
        t_priority()
        t_snapshot_and_cancel()
        t_supersede()
        t_failure_keeps_queue()
        t_handoff()
        t_engine_busy()
        t_api()
        t_health_waits()
    finally:
        images._gen_local, games_mod.translate_scene, images.httpx, engine_mod.httpx = REAL
        config.config.saves_dir = _SNAP["saves_dir"]
        config.config.image_provider = _SNAP["image_provider"]
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\nОчередь картинок: {PASS} ok, {FAIL} FAIL")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
