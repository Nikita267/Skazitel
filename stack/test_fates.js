// Другие судьбы: работа книги, переход в ветку и предохранители восстановления.
// Запуск: node stack/test_fates.js
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const src = fs.readFileSync(path.join(__dirname, "../app/static/fates.js"), "utf8");
const nodes = {};
const $ = sel => nodes[sel] ||= { value: "", innerHTML: "", textContent: "" };
const calls = [], opened = [], notices = [];
const saved = { id: "0123456789ab", title: "<метка>", hero: "<герой>", kind: "named", turn: 1, xp: 7,
  created: "2026-12-01T10:11:12", excerpt: "<скрипт>" };
const auto = { ...saved, kind: "auto", id: "9876543210ab", title: "", turn: 2 };
let reply = { points: [saved, auto], missing_turns: 2 }, answer = false, html = "";
const api = { async req(method, url, body) {
  calls.push([method, url, body]);
  if (method === "GET") return reply;
  if (url.endsWith("/branch")) return { id: "branch" };
  if (url.endsWith("/restore")) return { id: "source" };
  return saved;
} };
const ui = vm.runInNewContext(src + "\nfatesScreen", {
  $, api, ic: name => "[" + name + "]", fmt: { date: s => s, plural: (n, one, few) => few }
});
Object.assign(ui, {
  game: { id: "source", title: "Заря" }, dialog: async () => answer,
  esc: s => String(s ?? "").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;"),
  openBook: (title, body) => { html = body; return $("#book-body"); },
  closeBook() {}, openGame: async id => opened.push(id), toast: t => notices.push(t)
});

(async () => {
  await ui.openFates();
  assert.ok(html.includes("&lt;метка&gt;") && !html.includes("<метка>") && !html.includes("<скрипт>"));
  assert.match(html, /нет снимков|нет полных снимков|без полных снимков/i);
  assert.ok(html.includes("data-onchange="));
  for (const [, fn] of html.matchAll(/data-on(?:change|click)="([^"]+)"/g)) assert.equal(typeof ui[fn], "function");
  ui.chooseFate(auto.id);
  await ui.restoreFate();
  assert.equal(calls.length, 1, "Отмена восстановления не отправляет запрос");
  answer = true;
  await ui.restoreFate();
  assert.ok(calls.at(-1)[1].endsWith("/" + auto.id + "/restore"));
  assert.equal(opened.at(-1), "source");
  await ui.openFates();
  answer = " Новая дорога ";
  await ui.branchFate();
  assert.equal(calls.at(-1)[2].title, "Новая дорога");
  assert.equal(opened.at(-1), "branch");
  await ui.openFates();
  await ui.saveFate("quick");
  assert.ok(calls.some(([m, url, body]) => m === "POST" && url.endsWith("/fates") && body.quick));
  $("#fates-title").value = "  На башне  ";
  await ui.saveFate();
  assert.ok(calls.some(([, , body]) => body?.title === "На башне"));
  ui.game.mp = { players: [] };
  await ui.openFates();
  assert.ok(!html.includes('data-onclick="restoreFate"'));
  assert.ok(html.includes('data-onclick="branchFate"'));
  const count = calls.length;
  ui.busy = true;
  await ui.saveFate("quick");
  assert.equal(calls.length, count);
  console.log("Другие судьбы: выбор хода, права, предохранители и переходы проверены.");
})().catch(err => { console.error(err); process.exitCode = 1; });
