"""Отряд: настоящие ручки и сейвы, подставной мастер, без движка и сети."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import games, mp, storage, team  # noqa: E402
from app.config import config  # noqa: E402
from app.gm import STAT_KEYS  # noqa: E402


def hero(name, item, dex=10):
    return {"name": name, "race": "эльф", "class": "вор", "hp": 20, "max_hp": 20,
            "stats": {**dict.fromkeys(STAT_KEYS, 10), "dex": dex}, "gold": 5,
            "inventory": [item], "abilities": []}


class TeamTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(config, "saves_dir", self.tmp))
        stack.enter_context(patch.object(config, "auto_npc_portraits", False))
        stack.enter_context(patch.object(mp, "_mp_invite_urls", return_value=[]))
        stack.enter_context(patch.object(mp, "_check_achievements", AsyncMock(return_value=[])))
        stack.enter_context(patch.object(mp, "maybe_summarize", AsyncMock(return_value=None)))
        stack.enter_context(patch.object(mp, "generate_choices", AsyncMock(return_value=[])))
        self.judge = stack.enter_context(patch.object(mp, "decide_check", AsyncMock(
            return_value={"needs_check": True, "stat": "dex", "dc": 10})))
        self.extract = stack.enter_context(patch.object(mp, "extract_state", AsyncMock(
            return_value={"hp_change": -10, "xp_award": 25, "quest_updates": [{"title": "Дозор"}]})))
        self.changes = stack.enter_context(patch.object(mp.llm, "chat_json", AsyncMock(return_value={})))
        self.history = []

        async def tell(history, **kwargs):
            self.history.extend(history)
            yield "Герои выбрались."

        stack.enter_context(patch.object(mp.llm, "chat_stream", tell))
        app = FastAPI()
        for domain in (mp, games, team):
            app.include_router(domain.router)
        self.tc = stack.enter_context(TestClient(app))
        game = storage.new_game("Граница", "dark_fantasy")
        game["character"] = hero("Лев", "Меч")
        storage.save(game)
        self.gid = game["id"]
        self.url = "/api/games/" + self.gid
        info = self.tc.post(self.url + "/mp/enable").json()
        self.host = info["player"]
        self.join = "/api/mp/join/" + info["invite_token"]
        self.a = self.add("Яса", "Ключ", 18)
        self.b = self.add("Ветер", "Чаша")
        self.eye = self.add("Зритель", watch=True)
        self.pid = self.a["player_id"]
        self.bid = self.b["player_id"]
        self.addCleanup(mp._MP_SUBS.pop, self.gid, None)
        self.addCleanup(mp._MP_RUNNING.discard, self.gid)

    def add(self, name, item=None, dex=10, watch=False):
        p = self.tc.post(self.join, json={"name": name, "spectator": watch}).json()["player"]
        if item:
            self.post("/character", p, character=hero(name, item, dex))
        return p

    def post(self, path, p, status=200, **body):
        res = self.tc.post(self.url + "/mp" + path, json={"secret": p["secret"], **body})
        self.assertEqual(res.status_code, status, res.text)
        return res.json()

    def call(self, p, path="", status=200, **body):
        method = {"": "GET", "/rules": "PUT", "/sheet": "PATCH", "/goal": "PUT"}.get(path, "POST")
        res = self.tc.request(method, self.url + "/team" + path, json=body or None,
                              headers={"X-Mp-Secret": p["secret"]})
        self.assertEqual(res.status_code, status, res.text)
        if not path and status == 200:
            self.assertIn("no-store", res.headers["cache-control"])
        return res.json()

    def member(self, p):
        return next(x for x in self.call(p)["players"] if x["player_id"] == p["player_id"])

    def test_shared_edits(self):
        from app.main import app
        client = TestClient(app)
        url = self.url + "/note"
        for player in [self.a, self.eye, {"secret": ""}]:
            key = {"X-Mp-Secret": player["secret"]}
            self.assertEqual(client.put(url, headers=key, json={"text": "изменение"}).status_code, 403)
            self.assertEqual(client.delete(self.url, headers=key).status_code, 403)
            self.assertNotIn("invite_token", client.get(self.url, headers=key).json()["mp"])
        key = {"X-Mp-Secret": self.host["secret"]}
        self.assertEqual(client.put(url, headers=key, json={"text": "изменение"}).status_code, 200)
        self.assertIn("invite_token", client.get(self.url, headers=key).json()["mp"])

    def test_roles(self):
        self.call({"secret": ""}, status=403)
        self.call({"secret": "unknown"}, status=403)
        self.assertEqual(self.call(self.eye)["role"], "spectator")
        self.assertEqual(self.call(self.a)["role"], "player")
        self.assertEqual(self.call(self.host)["role"], "host")
        self.call(self.a, "/rules", 403, separate_checks=True)
        self.call(self.a, "/sheet", 403, player_id=self.pid, xp_award=100)
        self.call(self.eye, "/goal", 403, text="Побег")
        self.call(self.eye, "/message", 403, player_id=self.bid, text="Нельзя")
        self.call(self.eye, "/item", 403, action="equip", item="Ключ", stat="str")
        self.call(self.a, "/poll", 403, question="Пора?", options=["Да", "Нет"])
        self.post("/character", self.host, 403, character=hero("Дубль", "Сундук"))
        self.post("/character", self.a, 409, character=hero("Дубль", "Копия"))
        self.call(self.a, "/item", 422, action="equip", item="Ключ", stat="dex", player_id=self.bid)
        self.call(self.a, "/message", 400, player_id=self.eye["player_id"], text="Нельзя")
        mp._MP_RUNNING.add(self.gid)
        self.call(self.host, "/rules", 409, separate_checks=True)
        self.call(self.host, "/sheet", 409, player_id=self.pid, hp_change=-2)
        self.call(self.a, "/item", 409, action="equip", item="Ключ", stat="dex")
        self.call(self.a, "/goal", text="Незаметно")

    def test_guest_creation(self):
        guest = self.add("Тир")
        sheet = {**hero("Тир", "Факел"), "equipment": [{"name": "Кольцо", "stat": "dex", "mod": 90}],
                 "level": 11, "stat_points": 100, "xp": 900, "pending_loot": ["Золото"]}
        self.post("/character", guest, character=sheet)
        p = self.member(guest)
        self.assertEqual(p["xp"], 0)
        self.assertFalse({"xp", "pending_loot", "equipment", "stat_points", "level"} & p["hero"].keys())
        self.post("/leave", guest)
        other = self.add("Тир")

        async def late(*args):
            await mp.mp_leave(self.gid, mp.MpSecretReq(secret=other["secret"]))
            return hero("Тир", "Кинжал")

        with patch.object(mp, "generate_character", late):
            self.post("/character", other, 403, answers="Охотник")
        self.call(other, status=403)

    def test_private(self):
        qs = {asyncio.Queue(): p["player_id"] for p in (self.host, self.a, self.b, self.eye)}
        mp._MP_SUBS[self.gid] = qs
        self.call(self.a, "/goal", text="Найти первопроходца")
        self.call(self.a, "/message", player_id=self.bid, text="Встреча за башней")
        self.call(self.a, "/message", 400, player_id=self.bid, text=" ")
        self.assertEqual(self.call(self.a)["goal"], "Найти первопроходца")
        for p in [self.a, self.b]:
            self.assertEqual(self.call(p)["messages"][0]["text"], "Встреча за башней")
        self.assertEqual(self.call(self.b)["goal"], "")
        for q, pid in qs.items():
            if pid in (self.host["player_id"], self.eye["player_id"]):
                self.assertTrue(q.empty())
            elif pid == self.bid:
                self.assertEqual(q.get_nowait(), ("team", {"kind": "message"}))
        for p in (self.host, self.eye):
            self.assertEqual((self.call(p)["messages"], self.call(p)["goal"]), ([], ""))
        self.call(self.host, "/rules", separate_checks=True)
        self.round()
        public = self.tc.get(self.url, headers={"X-Mp-Secret": self.host["secret"]})
        self.assertEqual(public.status_code, 200)
        records = [public.text, str(self.history), str(self.changes.await_args),
                   *(p.read_text("utf-8") for p in self.tmp.rglob("*.json") if p.name != "team-private.json")]
        for s in records:
            self.assertNotIn("Найти первопроходца", s)
            self.assertNotIn("Встреча за башней", s)
        self.assertTrue((self.tmp / self.gid / "team-private.json").is_file())
        self.post("/leave", self.a)
        self.call(self.a, status=403)
        self.assertEqual(self.call(self.add("Яса", "Ключ"))["goal"], "")
        self.assertTrue(storage.delete(self.gid))
        self.assertFalse((self.tmp / self.gid).exists())

    def test_bad_private_file(self):
        self.call(self.a, "/goal", text="Обещание")
        path = self.tmp / self.gid / "team-private.json"
        path.write_text("...", encoding="utf-8")
        self.call(self.a, "/goal", 409, text="Другое")
        self.assertEqual(path.read_text(encoding="utf-8"), "...")
        self.assertTrue(self.call(self.a)["private_error"])
        self.assertTrue(self.call(self.eye)["players"])

    def test_sheet(self):
        self.call(self.host, "/sheet", player_id=self.pid, hp_change=-7, xp_award=105, item="Посох")
        a = self.member(self.a)
        self.assertEqual((a["hero"]["hp"], a["xp"], a["hero"]["level"]), (16, 105, 2))
        self.assertEqual(self.member(self.host)["hero"]["hp"], 20)
        self.assertIn("Посох", a["hero"]["inventory"])
        self.call(self.a, "/item", action="stat", stat="str")
        self.call(self.a, "/item", 409, action="stat", stat="str")
        self.call(self.a, "/item", action="equip", stat="dex", item="Посох")
        a = self.member(self.a)["hero"]
        self.assertEqual(a["stats"]["str"], 11)
        self.assertEqual(a["inventory"], ["Ключ"])
        self.assertEqual(a["equipment"][0]["mod"], 1)
        self.call(self.a, "/item", action="unequip", item="Посох")
        self.assertIn("Посох", self.member(self.a)["hero"]["inventory"])
        self.call(self.a, "/item", 409, action="take", item="Самоцвет")

    def offer(self, want="Чаша"):
        self.call(self.a, "/offer", player_id=self.bid, item="Ключ", want=want)
        return self.call(self.b)["offers"][0]["id"]

    def test_trade(self):
        offer = self.offer()
        self.assertEqual(self.member(self.a)["hero"]["inventory"], ["Ключ"])
        for p in (self.a, self.host, self.eye):
            self.call(p, "/answer", 403, offer_id=offer, action="accept")
        self.call(self.b, "/answer", offer_id=offer, action="accept")
        self.assertEqual(self.member(self.a)["hero"]["inventory"], ["Чаша"])
        self.assertEqual(self.member(self.b)["hero"]["inventory"], ["Ключ"])
        self.call(self.b, "/answer", 409, offer_id=offer, action="accept")

    def test_gift(self):
        self.call(self.a, "/answer", offer_id=self.offer(""), action="cancel")
        self.call(self.b, "/answer", offer_id=self.offer(""), action="decline")
        self.assertEqual(self.member(self.a)["hero"]["inventory"], ["Ключ"])
        self.call(self.b, "/answer", offer_id=self.offer(""), action="accept")
        self.assertEqual(self.member(self.a)["hero"]["inventory"], [])
        self.assertEqual(self.member(self.b)["hero"]["inventory"], ["Чаша", "Ключ"])

    def test_stale(self):
        offer = self.offer()
        self.call(self.a, "/item", action="equip", stat="dex", item="Ключ")
        self.call(self.b, "/answer", 409, offer_id=offer, action="accept")
        self.assertEqual(self.member(self.b)["hero"]["inventory"], ["Чаша"])
        self.assertEqual(self.call(self.a)["offers"], [])
        self.call(self.a, "/item", action="unequip", item="Ключ")
        self.offer()
        self.post("/leave", self.b)
        self.assertEqual(self.call(self.a)["offers"], [])

    def test_full(self):
        game = storage.load(self.gid)
        game["mp"]["players"][2]["hero"]["inventory"] += [f"Вещь {i}" for i in range(9)]
        storage.save(game)
        self.call(self.a, "/offer", 409, player_id=self.bid, item="Ключ", want="")
        self.call(self.b, "/answer", offer_id=self.offer(), action="accept")
        self.assertEqual(len(self.member(self.b)["hero"]["inventory"]), 10)

    def test_notices(self):
        source, target, observer = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
        mp._MP_SUBS[self.gid] = {source: self.pid, target: self.bid, observer: self.eye["player_id"]}
        offer = self.offer()
        self.assertEqual(target.get_nowait(), ("team", {"kind": "offer"}))
        self.assertTrue(observer.empty())
        self.call(self.b, "/answer", offer_id=offer, action="accept")
        kind, event = observer.get_nowait()
        self.assertEqual((kind, event["kind"]), ("team", "trade"))
        sheets = {p["player_id"]: p["hero"] for p in event["sheets"]}
        self.assertEqual(sheets[self.pid]["inventory"], ["Чаша"])
        self.assertEqual(sheets[self.bid]["inventory"], ["Ключ"])
        self.assertNotIn(self.host["secret"], str(event))

    def test_vote(self):
        self.call(self.host, "/poll", 400, question="Куда?", options=["Лес", " лес "])
        self.call(self.host, "/poll", question="Куда?", options=["Лес", "Озеро"])
        pid = self.call(self.a)["poll"]["id"]
        self.call(self.host, "/poll", 409, question="Пора?", options=["Да", "Нет"])
        self.call(self.eye, "/vote", 403, poll_id=pid, choice=0)
        self.call(self.a, "/vote", 400, poll_id=pid, choice=2)
        self.call(self.a, "/vote", poll_id=pid, choice=0)
        self.call(self.a, "/vote", poll_id=pid, choice=1)
        self.assertEqual(self.call(self.eye)["poll"]["counts"], [0, 1])
        self.call(self.b, "/close", 403, poll_id=pid)
        self.call(self.host, "/close", poll_id=pid)
        self.call(self.b, "/vote", 409, poll_id=pid, choice=1)
        self.assertTrue(self.call(self.a)["poll"]["closed"])
        self.call(self.host, "/poll", question="Пора?", options=["Да", "Нет"])
        self.call(self.a, "/vote", 409, poll_id=pid, choice=0)

    def round(self):
        self.post("/action", self.host, action="Взобраться")
        self.post("/action", self.a, action="Спрыгнуть")
        res = self.post("/start", self.host)
        self.assertTrue(res["ok"], res)
        game = storage.load(self.gid)
        return [m for m in game["messages"] if m["role"] == "system_roll"]

    def test_legacy(self):
        rolls = self.round()
        self.assertEqual(len(rolls), 1)
        self.assertEqual(self.judge.await_count, 1)
        self.changes.assert_not_awaited()
        self.assertEqual(self.member(self.host)["xp"], 25)
        self.assertEqual(self.member(self.a)["xp"], 0)

    def test_individual(self):
        self.call(self.host, "/rules", separate_checks=True)
        self.call(self.a, "/item", action="equip", stat="dex", item="Ключ")
        self.changes.return_value = {"changes": [
            {"player_id": self.pid, "hp_change": -3, "xp_award": 8, "inventory_add": ["Свиток"]},
            {"player_id": self.pid, "xp_award": 300},
            {"player_id": "посторонний", "hp_change": -20},
            {"player_id": self.host["player_id"], "xp_award": 5}]}
        rolls = self.round()
        self.assertEqual(self.judge.await_count, 2)
        self.assertEqual([x["roll"]["who"] for x in rolls], ["Лев", "Яса"])
        self.assertEqual([x["roll"]["mod"] for x in rolls], [0, 5])
        self.assertIn("Яса", rolls[1]["content"])
        self.assertEqual(sum(m["content"].count("[БРОСОК:") for m in self.history if m["role"] == "user"), 2)
        self.assertEqual(self.member(self.host)["xp"], 5)
        self.assertEqual(self.member(self.host)["hero"]["hp"], 20)
        self.assertEqual(self.member(self.a)["xp"], 8)
        self.assertEqual(self.member(self.a)["hero"]["hp"], 17)
        self.assertEqual(self.member(self.b)["hero"]["hp"], 20)
        self.call(self.a, "/item", action="take", item="Свиток")
        self.assertEqual(self.member(self.a)["hero"]["inventory"], ["Свиток"])
        game = storage.load(self.gid)
        self.assertEqual(game["quests"][0]["title"], "Дозор")
        snap = game["messages"][-1]["state_before"]
        self.assertNotIn(self.a["secret"], json.dumps(snap))
        team.restore_sheets(game, snap)
        self.assertEqual(game["mp"]["players"][1]["hero"]["hp"], 20)
        self.assertEqual(game["mp"]["players"][1]["xp"], 0)

    def test_ai_and_skip(self):
        with patch.object(mp, "generate_character", AsyncMock(return_value=hero("Шаг", "Арбалет", 6))):
            ai = self.post("/ai", self.host, hint="Воин")
        self.call(self.a, "/offer", 400, player_id=ai["player_id"], item="Ключ")
        self.call(self.host, "/rules", separate_checks=True)
        self.judge.side_effect = [{"needs_check": False}, {"needs_check": True, "stat": "dex", "dc": 9},
                                  {"needs_check": True, "stat": "dex", "dc": 15}]
        self.changes.return_value = {"changes": [{"player_id": ai["player_id"], "xp_award": 25}]}
        with patch.object(mp, "ai_player_action", AsyncMock(return_value="Выстрелить")):
            rolls = self.round()
        self.assertEqual([x["roll"]["who"] for x in rolls], ["Яса", "Шаг"])
        self.assertEqual([x["roll"]["mod"] for x in rolls], [4, -2])
        self.assertEqual(storage.load(self.gid)["mp"]["players"][-1]["xp"], 25)

    def test_leave_during_round(self):
        self.offer()
        self.call(self.host, "/poll", question="Пора?", options=["Да", "Нет"])
        pid = self.call(self.a)["poll"]["id"]
        self.call(self.b, "/vote", poll_id=pid, choice=0)

        async def leave(narrative):
            await mp.mp_leave(self.gid, mp.MpSecretReq(secret=self.b["secret"]))
            return {}

        self.extract.side_effect = leave
        self.round()
        view = self.call(self.a)
        self.assertEqual(view["offers"], [])
        self.assertEqual(view["poll"]["counts"], [0, 0])
        self.assertNotIn(self.bid, [p["player_id"] for p in view["players"]])

    def test_bad_result(self):
        self.call(self.host, "/rules", separate_checks=True)
        self.changes.side_effect = RuntimeError("сбой разбора")
        self.round()
        self.assertEqual(self.member(self.host)["hero"]["hp"], 20)
        self.assertEqual(self.member(self.a)["xp"], 0)
        self.assertTrue(self.call(self.host)["settlement_failed"])

    def test_delete_while_narrating(self):
        async def remove(narrative):
            storage.delete(self.gid)
            return {}

        self.extract.side_effect = remove
        self.post("/action", self.host, action="Взобраться")
        self.assertFalse(self.post("/start", self.host)["ok"])
        self.assertIsNone(storage.load(self.gid))

    def test_novel(self):
        game = storage.load(self.gid)
        game["mode"] = "novel"
        storage.save(game)
        self.call(self.host, "/rules", separate_checks=True)
        self.assertFalse(self.round())
        self.judge.assert_not_awaited()
        self.assertEqual(self.member(self.host)["hero"]["hp"], 20)


if __name__ == "__main__":
    unittest.main(verbosity=2)
