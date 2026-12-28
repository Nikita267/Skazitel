// Отряд: делегированные кнопки, фальшивый сервер, смена партии при отложенном ответе.
"use strict";
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const src = fs.readFileSync(path.join(__dirname, "../app/static/team.js"), "utf8");
const fields = {}, root = { innerHTML: "", scrollTop: 0 };
const api = {}, notices = [], calls = [];
const scope = {
  api, ic: () => "", fmt: { date: String }, STAT_RU: { dex: "Ловкость", str: "Сила" },
  $: (q) => fields[q.match(/data-team="(.*?)"/)?.[1]] || null,
};
const ui = vm.runInNewContext(src + "\nteamScreen", scope);
Object.assign(ui, {
  game: { id: "0123", mp: { players: [{ player_id: "b" }] } },
  mp: { player_id: "b", secret: "first" },
  openBook(title, html) { root.innerHTML = html; return root; },
  toast(t) { notices.push(t); },
  renderSheet() { this.lastXP = this.game.mp.players[0].xp; },
  esc: (s) => String(s ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;"),
});
const hero = { name: "Яса", hp: 17, max_hp: 20, stats: { dex: 13, str: 10 },
  gold: 9, inventory: ['Рог"><b>'], pending_loot: ["Карта"], equipment: [], stat_points: 1 };
const sheet = { hero, capacity: 10, xp: 15 };
const data = {
  players: [{ ...sheet, player_id: "a", name: "Ведущий", role: "host", hero: { ...hero, name: "Лев", inventory: ["Чаша"] } },
    { ...sheet, player_id: "b", name: "<img>", role: "player" },
    { role: "spectator", player_id: "c", name: "Гость", hero: null }],
  me: "b", role: "player", separate_checks: false, mode: "classic", goal: "</textarea><img>",
  messages: [{ text: "Секрет<script>", sender: "a", target: "b", ts: "1" }],
  offers: [{ id: "gift", sender: "a", target: "b", item: "Чаша", want: "" }],
  poll: { id: "q", question: "Куда?", options: ["Лес", "Озеро"], counts: [1, 0], mine: 0, closed: false },
};
function handler(name) {
  assert(root.innerHTML.includes('data-onclick="' + name + '"'), "Нет кнопки " + name);
  return ui[name].bind(ui);
}
function input(name, value) { fields[name] = { value }; }
function checkCall(method, suffix, body) {
  const x = calls.filter((r) => r.method !== "GET").at(-1);
  assert.equal(x.method, method);
  assert.equal(x.path, "/api/games/0123/team/" + suffix);
  assert.deepEqual(JSON.parse(JSON.stringify(x.body)), body);
}
async function run() {
  api.req = async (method, path, body, headers) => {
    calls.push({ method, path, body, headers });
    assert.equal(headers["X-Mp-Secret"], "first");
    return method === "GET" ? structuredClone(data) : { ok: true };
  };
  await ui.openTeam();
  assert.match(root.innerHTML, /Яса/);
  assert.equal(ui.lastXP, 15);
  assert(!root.innerHTML.includes("first"));
  ui.teamChanged({ kind: "sheet", sheets: [{ ...data.players[1], xp: 27 }] });
  assert.equal(ui.lastXP, 27);
  ui.teamChanged({ kind: "offer" });
  assert.match(notices.at(-1), /предложение/);
  assert(!root.innerHTML.includes("<img>"));
  assert(!root.innerHTML.includes("teamSaveSheet"));
  ui.teamTab("mine");
  assert.match(root.innerHTML, /Рог&quot;&gt;&lt;b&gt;/);
  await handler("teamItem")("take:0");
  checkCall("POST", "item", { action: "take", item: "Карта" });
  ui.teamTab("trade");
  await handler("teamAnswer")("accept:gift");
  checkCall("POST", "answer", { action: "accept", offer_id: "gift" });
  input("trade-target", "a");
  input("give", 'Рог"><b>');
  input("want", "Чаша");
  await handler("teamOffer")();
  checkCall("POST", "offer", { player_id: "a", item: 'Рог"><b>', want: "Чаша" });
  ui.teamTab("private");
  assert(root.innerHTML.includes("Секрет&lt;script&gt;"));
  assert(!root.innerHTML.includes("</textarea><img>"));
  input("goal", "Пройти перевал");
  await handler("teamGoal")();
  checkCall("PUT", "goal", { text: "Пройти перевал" });
  input("message", "  Мы рядом  ");
  input("recipient", "a");
  await handler("teamMessage")();
  checkCall("POST", "message", { text: "Мы рядом", player_id: "a" });
  ui.teamTab("poll");
  await handler("teamVote")("1");
  checkCall("POST", "vote", { poll_id: "q", choice: 1 });
  ui.resetTeam();
  assert(!root.innerHTML.includes("Секрет"));
  data.me = ui.mp.player_id = "a";
  data.role = "host";
  await ui.openTeam();
  assert.match(root.innerHTML, /teamSaveSheet/);
  input("sheet-target", "b");
  input("hp", "-2");
  input("xp", "15");
  input("item", "Свиток");
  await handler("teamSaveSheet")();
  checkCall("PATCH", "sheet", { player_id: "b", hp_change: -2, xp_award: 15, item: "Свиток" });
  await ui.teamRules(true);
  checkCall("PUT", "rules", { separate_checks: true });
  ui.teamTab("poll");
  await handler("teamClosePoll")();
  checkCall("POST", "close", { poll_id: "q" });
  data.poll.closed = true;
  await ui.teamRefresh();
  input("question", "Когда?");
  input("options", "Сейчас\n\nЗавтра");
  await handler("teamPoll")();
  checkCall("POST", "poll", { question: "Когда?", options: ["Сейчас", "Завтра"] });
  data.me = ui.mp.player_id = "c";
  data.role = "spectator";
  data.poll.closed = false;
  await ui.openTeam();
  assert.match(root.innerHTML, /Наблюдатель/);
  ui.teamTab("poll");
  assert.match(root.innerHTML, /Лес/);
  assert.doesNotMatch(root.innerHTML, /teamVote|teamClosePoll|teamSaveSheet|teamPoll|teamMessage|teamOffer/);
  ui.teamTab("private");
  assert.doesNotMatch(root.innerHTML, /Секрет|teamMessage/);
  let deliver;
  data.me = ui.mp.player_id = "b";
  data.role = "player";
  api.req = () => new Promise((resolve) => { deliver = resolve; });
  const slow = ui.openTeam();
  ui.resetTeam();
  ui.game = { id: "другая" };
  root.innerHTML = "Другая партия";
  deliver(data);
  await slow;
  assert.equal(root.innerHTML, "Другая партия");
  for (const [, fn] of src.matchAll(/data-on(?:change|click)="(\w+)"/g)) {
    assert.equal(typeof ui[fn], "function", fn);
  }
  console.log("Отряд: лист, обмен, личные записи, голосование, роли, смена партии — всё в порядке");
}
run().catch((e) => { console.error(e); process.exitCode = 1; });
