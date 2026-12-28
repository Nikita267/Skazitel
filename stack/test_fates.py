"""Другие судьбы. Проверки через HTTP со временными сейвами, без вызова моделей."""
from __future__ import annotations

import copy
import json
import random
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import campaign, fates, storage  # noqa: E402
from app.config import config  # noqa: E402


class FateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = patch.object(config, "saves_dir", self.root)
        cfg.start()
        self.addCleanup(cfg.stop)
        app = FastAPI()
        app.include_router(fates.router)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.game = storage.new_game("Застава", "dark_fantasy")
        self.game["character"] = {"name": "Лад", "hp": 11, "inventory": ["нож"]}
        self.gid = self.game["id"]
        self.url = f"/api/games/{self.gid}/fates"
        self.images = self.root / self.gid / "images"
        self.images.mkdir(parents=True)

    def save(self):
        storage.save(self.game)

    def api(self, suffix="", data=None, status=200, **kwargs):
        response = (self.client.get(self.url + suffix, **kwargs) if data is None
                    else self.client.post(self.url + suffix, json=data, **kwargs))
        self.assertEqual(response.status_code, status, response.text[:280])
        return response.json()

    def turn(self, text):
        self.game["messages"].extend([{"role": "user", "content": "Иду", "ts": "1"},
                                      {"role": "assistant", "content": text, "ts": "1"}])
        self.save()

    def test_independent_branch(self):
        g = self.game
        g.update(xp=40, quests=[{"title": "Письмо"}], lore=[{"title": "Лес", "portrait": "npc.png"}],
                 codex=[{"title": "Огонь"}], chapters=[{"title": "Путь", "start": 0}],
                 authors_note="У реки", journal={"bookmarks": [1]}, realm={"oath": "мир"},
                 atlas={"background": "map.png"}, world={"day": 7}, future={"actor": [1, 2]},
                 images=[{"file": "gate.png"}], companion={"portrait": "ally.png"}, ref_portrait="gate.png",
                 volumes=[{"turns": [0, 1]}], chronicle="Было утро")
        names = ["gate.png", "ally.png", "npc.png", "map.png"]
        for name in names:
            (self.images / name).write_bytes(name.encode())
        c = storage.new_campaign("Мир", g["setting"])
        c["chronicle"] = [{"game_id": "other", "text": "Старый король жив"}]
        g["campaign_id"] = c["id"]
        campaign.add_member(c, g)
        storage.save_campaign(c)
        self.turn("У моста")
        first = copy.deepcopy(g)
        point = self.api()["points"][0]
        self.assertEqual(point["turn"], 1)
        g.update(xp=200, quests=[], codex=[], lore=[], chapters=[], chronicle="Ночь",
                 authors_note="В лесу", world={"day": 8}, journal={}, atlas={}, realm={}, future={"actor": [3]})
        g["messages"][0]["archived"] = True
        g["character"]["inventory"].append("меч")
        g["messages"][1]["content"] = "Исправлено позже"
        g["images"].append({"file": "tomorrow.png"})
        c["chronicle"][0]["text"] = "Новый король"
        storage.save_campaign(c)
        self.turn("На берегу")
        (self.images / "gate.png").unlink()  # копия первого хода остаётся
        source = storage.load(self.gid)
        result = self.api(f"/{point['id']}/branch", {"title": "Запад"})
        branch = storage.load(result["id"])
        self.assertEqual(branch["title"], "Запад")
        self.assertNotEqual(branch["id"], self.gid)
        for key in set(first) - {"id", "created_at", "updated_at", "campaign_id", "title"}:
            self.assertEqual(branch[key], first[key], key)
        self.assertEqual(storage.load(self.gid), source)
        self.assertEqual(storage.load_campaign(c["id"]), c)
        self.assertNotEqual(branch["campaign_id"], c["id"])
        self.assertIn("Старый король", campaign.world_block(branch))
        self.assertNotIn("Новый король", campaign.world_block(branch))
        storage.delete(self.gid)
        self.assertEqual(storage.load(branch["id"]), branch)
        path = self.root / branch["id"] / "images"
        self.assertEqual(sorted(p.name for p in path.iterdir()), sorted(names))
        for name in names:
            self.assertEqual((path / name).read_bytes(), name.encode())

    def test_slots_restore_undo(self):
        self.turn("Вход")
        self.api(data={"title": "   "}, status=400)
        marked = self.api(data={"title": "  У ворот  "})
        self.assertEqual(marked["title"], "У ворот")
        self.api(data={"title": "у ВОРОТ"}, status=409)
        stale = self.api(data={"quick": True})["id"]
        self.game["xp"] = 99
        self.turn("Выход")
        self.api(data={"quick": True})
        self.assertEqual(sum(p["kind"] == "quick" for p in self.api()["points"]), 1)
        self.api(f"/{stale}/restore", {}, status=404)
        self.api(f"/{marked['id']}/restore", {})
        restored = storage.load(self.gid)
        self.assertEqual((restored["xp"], len(restored["messages"])), (0, 2))
        backup = next(p for p in self.api()["points"] if p["kind"] == "backup")
        self.api(f"/{backup['id']}/restore", {})
        self.assertEqual(storage.load(self.gid)["xp"], 99)
        self.assertTrue(storage.list_backups(self.gid))
        self.assertEqual(self.client.delete(self.url + "/" + marked["id"]).status_code, 200)
        self.api(f"/{marked['id']}/branch", {}, status=404)

    def test_manual_changes(self):
        self.turn("Утро")
        marked = self.api(data={"title": "Без доспехов"})
        self.game["character"]["inventory"].append("щит")
        self.game.update(world={"day": 7}, authors_note="У реки")
        self.save()
        self.game["authors_note"] += " под холмом"
        self.save()
        points = self.api()["points"]
        self.assertEqual(len(points), 2)
        auto = next(p for p in points if p["kind"] == "auto")
        self.turn("Вечер")
        branch = storage.load(self.api(f"/{auto['id']}/branch", {})["id"])
        self.assertEqual(branch["authors_note"], "У реки под холмом")
        self.assertEqual(branch["world"]["day"], 7)
        self.assertIn("щит", branch["character"]["inventory"])
        before = storage.load(self.api(f"/{marked['id']}/branch", {})["id"])
        self.assertNotIn("щит", before["character"]["inventory"])
        self.assertNotIn("world", before)

    def test_partial_rewind_and_variant(self):
        g = self.game
        g.update(world={"day": 1}, realm={"state": 1})
        self.turn("Накануне")
        g.update(world={"day": 2}, realm={"state": 2}, xp=10)
        self.turn("Победа")
        g.update(world={"day": 3}, realm={"state": 3}, xp=90)
        g["messages"][-1].update(content="Поражение", swipes=["Победа", "Поражение"], swipe_id=1)
        self.save()
        self.assertTrue(fates.select_variant(g, 0))
        self.assertEqual((g["xp"], g["world"]["day"]), (10, 2))
        self.assertEqual(g["messages"][-1]["swipes"], ["Победа", "Поражение"])
        self.assertTrue(fates.select_variant(g, 1))
        self.assertEqual((g["xp"], g["realm"]["state"]), (90, 3))
        self.assertTrue(fates.rewind(g, 3))
        self.assertEqual(g["world"]["day"], 1)
        self.assertEqual(g["messages"][-1]["role"], "user")
        self.assertEqual(len(g["messages"]), 3)

    def test_legacy_and_variants(self):
        g = self.game
        g["messages"] = [{"role": "assistant", "content": str(i), "state_before": {"xp": i}} for i in range(3)]
        (self.root / f"{self.gid}.json").write_text(json.dumps(g), encoding="utf-8")
        self.assertEqual(self.api()["points"], [])
        self.assertEqual(self.api()["missing_turns"], 3)
        self.turn("Первый вариант")
        first = self.api()["points"][0]
        g["xp"] = 80
        g["messages"][-1]["content"] = "Второй вариант"
        self.save()
        self.assertEqual(self.api()["missing_turns"], 3)
        self.assertEqual(len(self.api()["points"]), 2)
        self.turn("Дальше")
        self.assertTrue(fates.rewind(g, 5))
        self.assertEqual(g["messages"][-1]["content"], "Второй вариант")
        self.assertEqual(g["xp"], 80)
        self.assertFalse(fates.rewind(g, 2))
        self.save()
        branch = storage.load(self.api(f"/{first['id']}/branch", {})["id"])
        self.assertEqual(branch["messages"][-1]["content"], "Первый вариант")
        self.assertEqual(branch["xp"], 0)

    def test_private(self):
        self.game["mp"] = {"players": [{"secret": "host-key", "is_host": True},
                                       {"secret": "guest-key", "is_host": False}], "invite_token": "private"}
        self.turn("К отряду")
        (self.images.parent / "team-private.json").write_text("private", encoding="utf-8")
        host = {"x-mp-secret": "host-key"}
        self.api(status=403, headers={"x-mp-secret": "guest-key"})
        self.api(data={"quick": True}, status=403)
        point = self.api(data={"quick": True}, headers=host)
        self.api(f"/{point['id']}/restore", {}, status=409, headers=host)
        self.api(f"/{point['id']}/branch", {}, status=403)
        branch = self.api(f"/{point['id']}/branch", {}, headers=host)
        alone = storage.load(branch["id"])
        self.assertNotIn("mp", alone)
        self.assertNotIn("guest-key", json.dumps(alone))
        self.assertNotIn("private", json.dumps(branch))
        self.assertFalse((self.root / branch["id"] / "team-private.json").exists())
        self.assertIn("mp", storage.load(self.gid))

    def test_safe_restore(self):
        self.turn("Первый")
        point = self.api()["points"][0]
        self.turn("Второй")
        original = storage.load(self.gid)
        with patch.object(fates, "_capture", side_effect=OSError("сбой записи")):
            self.api(f"/{point['id']}/restore", {}, status=500)
            with self.assertLogs("app.fates", level="WARNING"):
                fates.record(self.game)  # отказ записи не должен сорвать ход
        self.assertEqual(storage.load(self.gid), original)
        self.api("/..%5Coutside/branch", {}, status=404)
        self.assertEqual(self.client.delete(self.url + "/" + point["id"]).status_code, 404)
        self.assertEqual(len(storage.list_games()), 1)
        db = sqlite3.connect(self.images.parent / "fates" / "history.sqlite")
        try:
            db.execute("UPDATE history SET delta=? WHERE rev=1", (b"broken",))
            db.commit()
        finally:
            db.close()
        self.api(f"/{point['id']}/restore", {}, status=409)
        self.assertEqual(storage.load(self.gid), original)

    def test_size(self):
        rng = random.Random(12)
        for i in range(80):
            self.game["journal"] = {"facts": list(range(i))}
            self.turn(rng.randbytes(1024).hex())
        size = sum(p.stat().st_size for p in (self.root / self.gid / "fates").rglob("*") if p.is_file())
        self.assertLess(size, 6 * (self.root / f"{self.gid}.json").stat().st_size)
        self.assertEqual(len(self.api()["points"]), 80)


if __name__ == "__main__":
    unittest.main(verbosity=2)
