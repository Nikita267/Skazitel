"use strict";
// Проверяем переход из списка к карточке, отправку формы и отсутствие прав у гостя.
const vm = require("node:vm"), fs = require("node:fs"), path = require("node:path");
const assert = require("node:assert/strict");
let html = "", saved;
const fields = {}, $ = selector => fields[selector] ||= {value: ""};
const person = {name: "Ива", goal: "<img>", secret: "<тайна>", loyalty: 5, memories: [{turn: 1, text: "<дом>"}]};
const data = {editable: true, people: [person], companion: "Ива"};
const api = {async req(method, url, body) {
  assert.equal(url, "/api/games/g/realm");
  if (method === "PUT") saved = body;
  return data;
}};
const ui = vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../app/static/realm.js"), "utf8") + "\nrealmScreen", {api, $, ic: n => n});
Object.assign(ui, {game: {id: "g", lore: [{title: "<старое>"}]}, toast: (t, mode) => {if (mode === "err") throw Error(t);},
  openBook: (title, text) => { html = text; }, esc: v => String(v ?? "").replaceAll("<", "&lt;")});
(async () => {
  await ui.openRealm();
  assert.ok(html.includes("Ива") && html.includes("&lt;img>") && !html.includes("тайна"));
  ui.realmPerson("0");
  assert.ok(html.includes("&lt;дом>") && html.includes("&lt;тайна>") && !html.includes("<старое>"));
  $("#realm-name").value = "Ива";
  $("#realm-goal").value = "Побег";
  $("#realm-loyalty").value = "60";
  $("#realm-attitude").value = "-10";
  await ui.realmSave();
  assert.equal(saved.goal, "Побег");
  assert.equal(saved.loyalty, 60);
  data.editable = false;
  await ui.openRealm();
  ui.realmPerson("0");
  assert.ok(!html.includes("тайна") && !html.includes("realmSave") && !html.includes("<дом>"));
  console.log("Карточки НПС проверены.");
})().catch(err => { console.error(err); process.exitCode = 1; });
