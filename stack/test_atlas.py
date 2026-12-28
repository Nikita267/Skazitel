"""Открытия на карте, перемещение и переход к другой партии кампании."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import atlas, storage
from app.config import config


class Atlas(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        saves = patch.object(config, "saves_dir", Path(tmp.name))
        saves.start()
        self.addCleanup(saves.stop)
        self.game = storage.new_game("Партия", "custom")
        self.game["codex"] = [{"kind": "location", "title": "Пост"}, {"kind": "item", "title": "Меч"},
                              {"kind": "location", "title": "Порт"}, {"kind": "location", "title": "пост"}]
        storage.save(self.game)
        self.url = f"/api/games/{self.game['id']}/atlas"
        app = FastAPI()
        app.include_router(atlas.router)
        self.client = TestClient(app)

    def change(self, action, **data):
        response = self.client.post(self.url, json={"action": action, **data})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_discovery(self):
        g = self.game
        self.assertNotIn("atlas", g)
        self.assertEqual([x["name"] for x in self.client.get(self.url).json()["places"]], ["Пост", "Порт"])
        atlas.settle(g, {"current_location": "Пост"}, "")
        atlas.settle(g, {"locations": ["Маяк", "Таверна"]}, "")
        self.assertEqual(g["atlas"]["current"], "Пост")
        self.assertFalse(g["atlas"]["routes"])
        atlas.settle(g, {"current_location": "Порт", "elapsed_minutes": 75}, "")
        self.assertEqual(g["atlas"]["routes"], [{"start": "Пост", "end": "Порт", "minutes": 75}])
        g["realm"] = {"people": [{"name": "Кай", "location": "Порт", "secret": "Сейф"}]}
        g["quests"] = [{"title": "Найти брата", "note": "Спросить в Порту", "status": "active"},
                       {"title": "Порт закрыт", "status": "done"}]
        storage.save(g)
        data = self.change("goal", name="Порт", goal="Маяк на востоке")
        place = next(p for p in data["places"] if p["name"] == "Порт")
        self.assertEqual(place["quests"], ["Найти брата"])
        self.assertEqual(place["people"], ["Кай"])
        text = atlas.context(storage.load(g["id"]), "")
        for part in ("Порт", "Маяк на востоке", "75", "Кай", "Найти брата"):
            self.assertIn(part, text)
        self.assertNotIn("Сейф", text)

    def test_travel(self):
        g = self.game
        g["world"] = {"minutes": 480, "weather": "дождь", "events": [
            {"id": "a", "title": "Ночь", "due": 542, "effect": "Мост поднят"}]}
        storage.save(g)
        self.change("position", name="Пост")
        body = {"action": "travel", "start": "Пост", "end": "Порт", "minutes": 75}
        self.assertEqual(self.client.post(self.url, json=body).status_code, 409)
        before = self.change("route", start="Порт", end="Пост", minutes=60)
        self.assertEqual(before["routes"][0]["duration"], 75)
        self.assertEqual(self.client.post(self.url, json={**body, "minutes": 60}).status_code, 409)
        after = self.change(**body)
        self.assertEqual(after["current"], "Порт")
        self.assertEqual(self.client.post(self.url, json=body).status_code, 409)
        saved = storage.load(g["id"])
        self.assertEqual(saved["world"]["minutes"], 555)
        self.assertIn("Мост поднят", saved["world"]["log"][0]["text"])
        self.assertNotIn("duration", saved["atlas"]["routes"][0])
        self.assertNotIn("people", saved["atlas"]["places"][0])

    def test_campaign(self):
        campaign = storage.new_campaign("Мир", {})
        g = self.game
        self.change("position", name="Пост")
        self.change("goal", name="Порт", goal="Личная цель")
        self.change("route", start="Пост", end="Порт", minutes=120)
        atlas.contribute(campaign, storage.load(g["id"]))
        atlas.contribute(campaign, storage.load(g["id"]))
        storage.save_campaign(campaign)
        target = storage.new_game("Другая партия", "custom")
        atlas.seed(storage.load_campaign(campaign["id"]), target)
        self.assertEqual(len(target["atlas"]["routes"]), 1)
        self.assertNotIn("Личная цель", str(target["atlas"]))
        self.assertFalse(target["atlas"].get("current"))
        self.assertNotIn("world", target)
        target["atlas"]["places"][0]["name"] = "Иное"
        self.assertNotIn("Иное", str(campaign))

    def test_local_art(self):
        g = self.game
        images = config.saves_dir / g["id"] / "images"
        images.mkdir(parents=True)
        for file in ("mine.png", "remote.png"):
            (images / file).write_bytes(b"test")
        g["images"] = [{"file": "mine.png", "origin": "local"}, {"file": "remote.png", "origin": "external"},
                       {"file": "lost.png", "origin": "local"}, {"file": "../mine.png", "origin": "local"}]
        storage.save(g)
        for file in ("remote.png", "../mine.png", "lost.png"):
            self.assertEqual(self.client.post(self.url, json={"action": "background", "file": file}).status_code, 400)
        self.assertEqual(self.change("background", file="mine.png")["background"], "mine.png")
        self.assertEqual(self.change("background", file="")["background"], "")
        self.change("background", file="mine.png")
        (images / "mine.png").unlink()
        self.assertFalse(self.client.get(self.url).json()["background"])

    def test_rights_and_routes(self):
        self.change("place", name="Сад")
        self.assertEqual(self.client.post(self.url, json={"action": "route", "start": "Пост", "end": "Пост",
                                                        "minutes": 60}).status_code, 400)
        g = storage.load(self.game["id"])
        g["mp"] = {"players": []}
        storage.save(g)
        self.assertFalse(self.client.get(self.url).json()["editable"])
        self.assertEqual(self.client.post(self.url, json={"action": "position", "name": "Порт"}).status_code, 403)


if __name__ == "__main__":
    unittest.main()
