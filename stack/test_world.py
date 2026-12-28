"""Часы мира, влияние погоды, фракций и сроков. Реальные сейвы во временной папке."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import storage, world
from app.config import config


class World(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saves = patch.object(config, "saves_dir", Path(tmp.name))
        saves.start()
        self.addCleanup(saves.stop)
        self.game = storage.new_game("Партия", "custom")
        storage.save(self.game)
        self.url = f"/api/games/{self.game['id']}/world"
        app = FastAPI()
        app.include_router(world.router)
        self.client = TestClient(app)

    def change(self, action, **data):
        response = self.client.post(self.url, json={"action": action, **data})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_calendar(self):
        g = self.game
        self.assertIn("08:00", world.context(g, ""))
        self.assertNotIn("world", g)
        world.settle(g, {}, "")
        self.assertEqual(g["world"]["minutes"], 495)
        world.settle(g, {"elapsed_minutes": 0, "weather": "Гроза"}, "")
        self.assertEqual(g["world"]["minutes"], 495)
        self.assertIn("гроза", world.context(g, ""))
        self.assertGreater(world.travel_minutes(g, 60), 60)
        g["world"]["minutes"] = 30 * 1440 - 10
        world.settle(g, {"elapsed_minutes": 20}, "")
        text = world.context(g, "")
        for part in ("лето", "ночь", "00:10"):
            self.assertIn(part, text.lower())
        self.assertTrue(g["world"]["log"])
        self.assertNotEqual(g["world"]["weather"], "гроза")

    def test_consequence_once(self):
        before = self.change("faction", name="Стража", reputation=35)
        self.assertTrue(any("сопровож" in item.lower() for item in before["options"]))
        deadline = self.change("schedule", title="Истекает пропуск", effect="Пост закрыт",
                               minutes=60, faction="Стража", delta=-75)
        self.assertIn("Истекает пропуск", world.context(storage.load(self.game["id"]), ""))
        self.assertEqual(deadline["events"][0]["due"], 540)
        early = self.change("wait", minutes=59)
        self.assertEqual(early["factions"][0]["reputation"], 35)
        after = self.change("wait", minutes=1)
        self.assertFalse(after["events"])
        self.assertEqual(after["factions"][0]["reputation"], -40)
        self.assertIn("Пост закрыт", world.context(storage.load(self.game["id"]), ""))
        self.assertFalse(any("сопровож" in item.lower() for item in after["options"]))
        self.assertEqual(self.change("wait", minutes=1)["factions"][0]["reputation"], -40)

    def test_cancel_and_weather(self):
        event = self.change("schedule", title="Отъезд", minutes=1, effect="Уехали")
        self.change("cancel", event_id=event["events"][0]["id"])
        self.change("wait", minutes=2)
        g = storage.load(self.game["id"])
        self.assertNotIn("Уехали", world.context(g, ""))
        settings = self.change("settings", weather="туман", pace=45)
        self.assertIn("туман", settings["weather"])
        g = storage.load(g["id"])
        g["realm"] = {"people": [{"faction": "Купцы"}]}
        world.settle(g, {"elapsed_minutes": -7, "weather": {}, "faction_updates": [
            False, {"name": "купцы", "delta": 2000}, {"name": "Купцы", "delta": 20}]}, "")
        self.assertEqual(g["world"]["minutes"], 527)
        self.assertEqual(g["world"]["factions"], [{"name": "Купцы", "reputation": 20}])

    def test_rights_and_limits(self):
        self.assertEqual(self.client.post(self.url, json={"action": "wait", "minutes": -2}).status_code, 400)
        self.assertEqual(self.client.post(self.url, json={"action": "schedule", "title": "Уход", "minutes": 10,
                                                         "faction": "Нет", "delta": -5}).status_code, 400)
        g = storage.load(self.game["id"])
        g["mp"] = {"players": []}
        storage.save(g)
        self.assertEqual(self.client.post(self.url, json={"action": "wait", "minutes": 5}).status_code, 403)
        self.assertFalse(self.client.get(self.url).json()["editable"])
        self.assertNotIn("world", storage.load(self.game["id"]))


if __name__ == "__main__":
    unittest.main()
