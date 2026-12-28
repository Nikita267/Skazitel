"""Мастерская. Сценарий проходит редактор, перенос и настоящий запуск без моделей."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import gm, storage, workshop  # noqa: E402
from app.config import config  # noqa: E402

STORY = {
    "format": "skazitel-adventure", "version": 1,
    "title": "Свет в горах", "world": "Тихий перевал", "description": "У подножия старого маяка.",
    "opening": "Гаснет последний фонарь.", "rules": "Колокол слышен только в тумане.",
    "hero": {"name": "Ива", "gold": 3, "stats": {"str": 13, "wis": 16}},
    "lore": [{"title": "Смотрители", "text": "Род хранителей ключа."}],
    "people": [{"name": "Лев", "companion": True, "goal": "Найти брата", "loyalty": 67}],
    "quests": [{"title": "Свет", "note": "Зажечь маяк"}, {"title": "Дозор", "status": "hidden"}],
    "items": [{"title": "Ключ", "start": True, "text": "Открывает маяк"}, {"title": "Лампа"}],
    "abilities": [{"title": "Чуткий слух"}],
    "events": [
        {"title": "Дверь", "text": "Открывается проход",
         "when": [{"kind": "item", "target": "Ключ"}, {"kind": "action", "target": "открываю"}],
         "then": [{"kind": "take", "target": "Ключ"}, {"kind": "item", "target": "Лампа"},
                  {"kind": "ability", "target": "Чуткий слух"}, {"kind": "gold", "amount": 8},
                  {"kind": "attitude", "target": "Лев", "amount": 15}, {"kind": "done", "target": "Свет"}]},
        {"title": "Караул", "when": [{"kind": "turn", "amount": 2}, {"kind": "done", "target": "Свет"}],
         "then": [{"kind": "active", "target": "Дозор"}, {"kind": "weather", "target": "туман"}]}]
}


class WorkshopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cfg = patch.object(config, "saves_dir", self.root)
        cfg.start()
        self.addCleanup(cfg.stop)
        api = FastAPI()
        api.include_router(workshop.router)
        self.client = TestClient(api)
        self.addCleanup(self.client.close)
        self.url = "/api/workshop"

    def post(self, path, story=STORY, status=200):
        response = self.client.post(self.url + path, json=story)
        self.assertEqual(response.status_code, status, response.text[:300])
        return response.json()

    def launch(self, story=STORY):
        return storage.load(self.post("/launch", story)["id"])

    def test_roundtrip(self):
        saved = self.post("")
        self.assertEqual(self.client.get(self.url).json()["items"][0]["id"], saved["id"])
        path = self.url + "/" + saved["id"]
        doc = self.client.get(path).json()["scenario"]
        self.assertEqual(doc["title"], STORY["title"])
        self.assertEqual(self.post("/check", doc)["scenario"], doc)
        second = self.post("", doc)
        self.assertNotEqual(second["id"], saved["id"])
        self.assertEqual(second["scenario"], doc)
        headers = {"if-match": saved["revision"]}
        change = {**doc, "title": "Поворот"}
        response = self.client.put(path, json=change, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.put(path, json=doc, headers=headers).status_code, 409)
        self.assertEqual(self.client.get(path).json()["scenario"]["title"], "Поворот")
        self.assertEqual(self.client.delete(path, headers=headers).status_code, 409)
        fresh = {"if-match": response.json()["revision"]}
        self.assertEqual(self.client.delete(path, headers=fresh).status_code, 200)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(self.url + "/..%5Coutside").status_code, 404)
        self.assertEqual(storage.list_games(), [])

    def test_reject(self):
        for bad in [{"format": "чужой"}, {"version": 2}, {"version": True}, {"title": "   "},
                    {"mp": {"invite_token": "лишнее"}}, {"hero": {"name": "Ива", "stats": {"str": "7"}}},
                    {"people": [{"name": "Лев"}, {"name": " лев "}]},
                    {"people": [{"name": "Лев", "companion": True}, {"name": "Лада", "companion": True}]},
                    {"people": [{"name": "Лев", "portrait": "other.png"}]},
                    {"quests": []}, {"items": [{"title": "Лампа"}]}, {"abilities": []},
                    {"lore": [{"title": "Книга"}] * 60},
                    {"events": [{"title": "Нет", "when": [{"kind": "turn", "amount": 1}],
                                 "then": [{"kind": "script", "target": "запустить"}]}]}]:
            with self.subTest(bad=list(bad)):
                self.post("", {**STORY, **bad}, 400)
        self.assertEqual(self.client.post(self.url, content=b"{").status_code, 400)
        self.assertEqual(self.client.post(self.url, content=b" " * (1024 * 1024 + 1)).status_code, 413)
        self.assertEqual(self.client.get(self.url).json()["items"], [])
        self.assertEqual(storage.list_games(), [])

    def test_start_and_settle(self):
        g = self.launch()
        self.assertEqual(g["setting"]["name"], "Тихий перевал")
        self.assertIn("Ива", gm.build_system_prompt(g))
        self.assertEqual(g["character"]["stats"]["wis"], 16)
        self.assertEqual(g["companion"]["name"], "Лев")
        self.assertEqual(g["lore"][0]["title"], "Смотрители")
        self.assertEqual(g["codex"][0]["title"], "Ключ")
        self.assertEqual(g["messages"][0]["content"], STORY["opening"])
        self.assertIn("Колокол", workshop.context(g, ""))
        self.assertEqual(len(g["quests"]), 1)
        self.turn(g, "Открываю")
        self.assertEqual(g["character"]["gold"], 11)
        self.assertEqual(g["character"]["abilities"], ["Чуткий слух"])
        self.assertEqual(g["character"]["inventory"], ["Лампа"])
        self.assertEqual(g["quests"][0]["status"], "done")
        self.assertEqual(g["realm"]["people"][0]["attitude"], 15)
        self.assertIn("Открывается проход", workshop.context(g, ""))
        self.assertEqual(len(g["quests"]), 1)
        self.assertIn("Дверь", g["messages"][-1]["scenario_events"][0])
        g["character"]["inventory"].append("Ключ")
        self.turn(g, "Открываю")
        self.assertEqual(g["character"]["gold"], 11)
        self.assertEqual(g["quests"][1]["title"], "Дозор")
        self.assertEqual(g["world"]["weather"], "туман")
        self.assertNotIn("scenario_progress", self.launch().get("scenario"))

    def turn(self, g, action):
        g["messages"].extend([{"role": "user", "content": action},
                              {"role": "assistant", "content": "Маяк"}])
        workshop.settle(g, {}, "Маяк")

    def test_custom_character_and_archive(self):
        g = self.launch({**STORY, "hero": None})
        self.assertIsNone(g["character"])
        g["character"] = {"name": "Бор", "inventory": ["Меч"]}
        workshop.prepare_character(g)
        workshop.prepare_character(g)
        self.assertEqual(g["character"]["inventory"], ["Меч", "Ключ"])
        self.turn(g, "Стою")
        self.assertNotIn("scenario_events", g["messages"][-1])
        for raw in [None, "сломано", {"events": ["сломано"]}]:
            g["scenario"] = raw
            before = copy.deepcopy(g)
            self.assertEqual(workshop.context(g, ""), "")
            workshop.settle(g, {}, "")
            self.assertEqual(g, before)

    def test_template(self):
        g = self.launch()
        g.pop("scenario")
        g["mp"] = {"players": [{"secret": "host-key", "is_host": True}], "invite_token": "private"}
        g["messages"].append({"role": "user", "content": "Личная переписка"})
        g["authors_note"] = "Личная заметка"
        g["lore"][0]["portrait"] = "personal.png"
        storage.save(g)
        path = f"/api/games/{g['id']}/workshop"
        self.assertEqual(self.client.get(path).status_code, 403)
        response = self.client.get(path, headers={"x-mp-secret": "host-key"})
        self.assertEqual(response.status_code, 200)
        for word in ["Личная", "personal.png", "host-key", "private", g["id"]]:
            self.assertNotIn(word, response.text)
        other = self.launch(response.json()["scenario"])
        self.assertNotEqual(g["id"], other["id"])
        self.assertEqual(other["character"]["name"], "Ива")
        self.assertEqual(other["character"]["inventory"], ["Ключ"])
        self.assertEqual(storage.load(g["id"]), g)


if __name__ == "__main__":
    unittest.main(verbosity=2)
