"use strict";
// Варианты действий, сроки и права ведущего в окне мира.
const vm = require("node:vm"), fs = require("node:fs"), path = require("node:path");
const assert = require("node:assert/strict");
let html = "", saved;
const fields = {}, $ = selector => fields[selector] ||= {value: "", focus() {}, dispatchEvent() {}};
const data = {editable: true, minutes: 480, pace: 15, stamp: "День 1 · 08:00", season: "весна", phase: "утро",
  weather: "туман", options: ["Беру <след>"], weather_types: ["ясно", "туман"],
  events: [{id: "a1", title: "<Срок>", due: 550, stamp: "День 1 · 09:10", effect: "Ушли"}],
  factions: [{name: "<Стража>", reputation: 45}], log: [{text: "<ветер>", stamp: "День 1"}]};
const api = {async req(method, url, body) {
  assert.equal(url, "/api/games/g/world");
  if (method === "POST") saved = body;
  return data;
}};
const ui = vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../app/static/world.js"), "utf8") + "\nworldScreen", {api, $, ic: n => n, Event});
Object.assign(ui, {game: {id: "g"}, toast: (t, mode) => {if (mode === "err") throw Error(t);},
  openBook: (title, text) => { html = text; }, closeBook: () => { html = ""; },
  esc: v => String(v ?? "").replaceAll("<", "&lt;")});
(async () => {
  await ui.openWorld();
  for (const word of ["след", "Стража", "ветер", "Срок"]) assert.ok(html.includes("&lt;" + word) && !html.includes("<" + word));
  assert.ok(html.includes("08:00") && html.includes("туман"));
  $("#world-wait").value = "120";
  await ui.worldChange("wait");
  assert.equal(saved.minutes, 120);
  $("#vn-overlay").hidden = true;
  $("#action").value = "Тише.";
  ui.worldChoose("0");
  assert.ok($("#action").value.includes("Тише.") && $("#action").value.includes("<след>"));
  data.editable = false;
  await ui.openWorld();
  assert.ok(!html.includes("worldChange") && !html.includes("worldCancel") && html.includes("worldChoose"));
  console.log("Панель мира проверена.");
})().catch(err => { console.error(err); process.exitCode = 1; });
