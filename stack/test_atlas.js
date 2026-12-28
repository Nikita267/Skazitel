"use strict";
// Схема переходов, сведения о месте, художественный фон и доступ к путешествию.
const vm = require("node:vm"), fs = require("node:fs"), path = require("node:path");
const assert = require("node:assert/strict");
let html = "", saved;
const fields = {}, $ = selector => fields[selector] ||= {value: ""};
const data = {editable: true, current: "Пост", background: "", images: ["mine.png"], weather: "туман", stamp: "День 1 · 08:00",
  places: [{name: "Пост", people: [], quests: []}, {name: "<Порт>", goal: "<Лодка>", people: ["<Ива>"], quests: ["<Груз>"]}],
  routes: [{start: "Пост", end: "<Порт>", minutes: 60, duration: 75}]};
const api = {async req(method, url, body) {
  assert.equal(url, "/api/games/g/atlas");
  if (method === "POST") saved = body;
  return data;
}};
const ui = vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../app/static/atlas.js"), "utf8") + "\natlasScreen", {api, $, ic: n => n});
Object.assign(ui, {game: {id: "g"}, toast: (t, mode) => {if (mode === "err") throw Error(t);},
  openBook: (title, text) => { html = text; }, esc: v => String(v ?? "").replaceAll("<", "&lt;")});
(async () => {
  await ui.openAtlas();
  assert.ok(html.includes("<svg") && html.includes("<path") && !html.includes("<Порт>"));
  assert.ok(!html.includes("/images/") && html.includes("75"));
  ui.atlasSelect("1");
  for (const word of ["Порт", "Ива", "Лодка", "Груз"]) assert.ok(html.includes("&lt;" + word) && !html.includes("<" + word));
  await ui.atlasTravel("1");
  assert.equal(saved.start, "Пост");
  assert.equal(saved.end, "<Порт>");
  assert.equal(saved.minutes, 75);
  data.editable = false;
  data.background = "mine.png";
  await ui.openAtlas();
  assert.ok(html.includes("/images/g/mine.png") && !html.includes("atlasTravel") && !html.includes("atlasChange"));
  data.places = [];
  data.routes = [];
  data.current = "";
  await ui.openAtlas();
  assert.ok(html.includes("кодекс"));
  console.log("Карта партии проверена.");
})().catch(err => { console.error(err); process.exitCode = 1; });
