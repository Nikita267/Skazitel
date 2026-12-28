"""Карточки НПС, личная память, решения спутника и права на правку."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import realm, storage
from app.config import config


class People(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saves = patch.object(config, "saves_dir", Path(tmp.name))
        saves.start()
        self.addCleanup(saves.stop)
        self.game = storage.new_game("Партия", "custom")
        self.game.update(character={"name": "Кай"}, companion={"name": "Ива", "personality": "Резкая"})
        app = FastAPI()
        app.include_router(realm.router)
        self.client = TestClient(app)
        self.path = f"/api/games/{self.game['id']}/realm"

    def test_memory(self):
        g = self.game
        g["mp"] = {"players": [{"hero": {"name": "Соня"}}]}
        changes = [{"name": "Соня, маг"}, {"name": "Кай — маг"}, {"name": None}, False,
                   {"name": "Борис, дозорный", "note": "Сдал ключ", "attitude_delta": -200,
                    "motive": "Семья", "faction": "Совет", "condition": "Ранен", "location": "Пост"},
                   {"name": "борис", "attitude_delta": -20}, {"name": "Лариса", "note": "Шьёт плащ"}]
        g["messages"].append({"role": "assistant", "content": "Первая встреча"})
        realm.settle(g, {"npc_updates": changes}, "Первая встреча")
        people = {p["name"]: p for p in g["realm"]["people"]}
        self.assertEqual(set(people), {"Борис", "Лариса", "Ива"})
        self.assertEqual(people["Борис"]["attitude"], -20)
        block = realm.context(g, "Помочь Борису")
        for text in ("Сдал ключ", "Совет", "Семья", "Ранен", "Пост"):
            self.assertIn(text, block)
        self.assertNotIn("плащ", block)
        for turn in range(15):
            narrative = f"Лариса принесла плащ {turn}. Кай разбудил Иву."
            g["messages"].append({"role": "assistant", "content": narrative})
            realm.settle(g, {}, narrative)
        people = {p["name"]: p for p in g["realm"]["people"]}
        self.assertEqual(len(people["Борис"]["memories"]), 1)
        self.assertEqual(len(people["Лариса"]["memories"]), 12)
        self.assertIn("плащ 14", people["Лариса"]["memories"][-1]["text"])
        self.assertNotIn("Иву", people["Лариса"]["memories"][-1]["text"])
        self.assertNotIn("Лариса", realm.context(g, "Ларисабург"))

    def test_companion(self):
        g = self.game
        self.assertIn("Резкая", realm.brief(g, "Идём"))
        self.assertNotIn("realm", g)
        card = {"name": "Ива", "loyalty": 90, "goal": "Найти брата", "secret": "Наследница"}
        g["realm"] = {"people": [card]}
        self.assertIn("Найти брата", realm.reaction(g))
        self.assertIn("Наследница", realm.context(g, ""))
        self.assertIn("Найти брата", realm.brief(g, "Мост"))
        for loyalty, expected in ((30, "спор"), (10, "отказ"), (0, "покидает")):
            card["loyalty"] = loyalty
            self.assertIn(expected, realm.reaction(g).lower())
            self.assertTrue(g.get("companion"))
        g["messages"] = [{"role": "companion", "content": realm.reaction(g), "name": "Ива"},
                         {"role": "assistant", "content": "Стало тихо."}]
        realm.settle(g, {}, "Стало тихо.")
        self.assertFalse(g.get("companion"))
        self.assertIn("покидает", realm.context(g, "Ива").lower())

    def test_editor(self):
        g = self.game
        storage.save(g)
        data = {"name": "Ива", "loyalty": 80, "secret": "Ключ", "attitude": -30}
        self.assertEqual(self.client.put(self.path, json=data).status_code, 200)
        self.assertEqual(self.client.put(self.path, json={"name": "Кай"}).status_code, 400)
        self.assertEqual(self.client.put(self.path, json={"name": "  "}).status_code, 400)
        g = storage.load(g["id"])
        realm.settle(g, {"npc_updates": [{"name": "Ива", "loyalty_delta": 12,
                                         "secret": "Не стирай", "note": "Сбежала"}]}, "Ива ушла.")
        g["mp"] = {"players": [{"is_host": True, "secret": "host", "player_id": "id1"}]}
        storage.save(g)
        self.assertEqual(self.client.put(self.path, json=data).status_code, 403)
        guest = self.client.get(self.path).json()
        self.assertFalse(guest["editable"])
        self.assertNotIn("secret", guest["people"][0])
        headers = {"x-mp-secret": "host"}
        host = self.client.get(self.path, headers=headers).json()
        self.assertEqual(host["people"][0]["secret"], "Ключ")
        self.assertEqual(host["people"][0]["loyalty"], 92)
        response = self.client.put(self.path, json={"name": "Ива", "goal": "Плыть"}, headers=headers)
        self.assertEqual(response.status_code, 200)
        saved = storage.load(g["id"])["realm"]["people"][0]
        self.assertEqual(saved["memories"][0]["text"], "Сбежала")
        self.assertEqual(saved["loyalty"], 92)

    def test_human_master(self):
        g = self.game
        g["realm"] = {"people": [{"name": "Ива", "loyalty": 0}]}
        g["messages"] = [{"role": "assistant", "content": "Шагаю к двери"},
                         {"role": "companion", "content": realm.reaction(g), "name": "Ива"}]
        realm.settle(g, {"npc_updates": [{"name": "Ива", "note": "Какая-то встреча"}]}, "")
        self.assertIsNone(g["companion"])
        self.assertIn("покидает", g["realm"]["people"][0]["memories"][-1]["text"])

    def test_manual_personality(self):
        g = self.game
        storage.save(g)
        self.client.put(self.path, json={"name": "Ива", "personality": "Спокойная"})
        self.assertEqual(storage.load(g["id"])["companion"]["personality"], "Спокойная")


if __name__ == "__main__":
    unittest.main()
