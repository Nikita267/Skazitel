// Кубики на клиенте (сцена 4, пункт 4): преимущество и помеха, критические 20 и 1.
// Строка броска проверки одна для потока хода и мультиплеера, виджет показывает оба
// кубика и критический исход, ручной бросок — кнопки «с преимуществом» / «с помехой»,
// правило критических — галочка в панели кубиков (хранится в партии).
// Серверная часть — stack/test_dice_rules.py. Запуск: node stack/test_dice_rules.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..");
const src = fs.readFileSync(path.join(root, "app", "static", "app.js"), "utf8");
const html = fs.readFileSync(path.join(root, "app", "static", "index.html"), "utf8");
const css = fs.readFileSync(path.join(root, "app", "static", "style.css"), "utf8");

let fails = 0;
const check = (name, cond, extra) => {
  const ok = cond === true;
  if (!ok) fails++;
  console.log(`  ${ok ? "ok " : "FAIL"}  ${name}` + (ok || extra === undefined ? "" : `\n        Got:  ${JSON.stringify(extra)}`));
};

function cut(signature) {
  const start = src.indexOf(signature);
  const end = src.indexOf("\n  },", start);
  if (start < 0 || end < 0) { console.error("не найден метод " + signature.trim()); process.exit(2); }
  return src.slice(start, end + 4);
}

const makeEl = () => {
  const el = { className: "", children: [], innerHTML: "", checked: false, hidden: false };
  el.appendChild = (c) => { el.children.push(c); return c; };
  el.prepend = (c) => { el.children.unshift(c); };
  Object.defineProperty(el, "lastChild", { get: () => {
    const c = el.children[el.children.length - 1];
    if (c) c.remove = () => { const i = el.children.indexOf(c); if (i >= 0) el.children.splice(i, 1); };
    return c || null;
  } });
  Object.defineProperty(el, "firstChild", { get: () => el.children[0] || null });
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl());
const calls = [];
let answer = null;
const toasts = [];
const api = { req: async (method, url, body) => { calls.push([method, url, body]); return answer(method, url, body); } };
const methods = ["  rollMode(mode) {", "  rollVerdict(r) {", "  rollText(p) {", "  showDiceWidget(r) {", "  async roll(expr, mode = \"\") {",
  "  rollAdv() {", "  rollDis() {", "  async toggleDiceCrit(on) {"];
const ui = vm.runInContext("({" + methods.map(cut).join(",\n") + ",\n  toast(text, kind) { __toast(text, kind); },\n  esc(s) { return String(s); }})",
  vm.createContext({ $, api, document: { createElement: () => makeEl() }, __toast: (text, kind) => toasts.push([text, kind]) }));
const reset = (game = { id: "game11111111" }) => {
  calls.length = 0; toasts.length = 0; answer = null; ui.game = game;
  for (const k of Object.keys(nodes)) delete nodes[k];
};
const BASE = { stat: "Ловкость", dc: 12, die: 14, mod: 2, total: 16, success: true };

(async () => {
  // ---------- строка броска проверки ----------
  reset();
  check("обычная проверка: строка такая же, как была до этого пункта",
    ui.rollText(BASE) === "Проверка: Ловкость, сложность 12 — d20: 14 +2 = 16, успех", ui.rollText(BASE));
  check("отрицательный модификатор и провал — как раньше",
    ui.rollText({ ...BASE, die: 3, mod: -1, total: 2, success: false }) === "Проверка: Ловкость, сложность 12 — d20: 3 -1 = 2, провал",
    ui.rollText({ ...BASE, die: 3, mod: -1, total: 2, success: false }));
  check("преимущество: в строке оба кубика",
    ui.rollText({ ...BASE, mode: "advantage", dice: [14, 7] }) === "Проверка: Ловкость, сложность 12, с преимуществом — d20: 14 (14 и 7) +2 = 16, успех",
    ui.rollText({ ...BASE, mode: "advantage", dice: [14, 7] }));
  check("помеха с критическим провалом",
    ui.rollText({ ...BASE, mode: "disadvantage", dice: [11, 1], die: 1, total: 3, success: false, crit: "fail" }) ===
    "Проверка: Ловкость, сложность 12, с помехой — d20: 1 (11 и 1) +2 = 3, критический провал",
    ui.rollText({ ...BASE, mode: "disadvantage", dice: [11, 1], die: 1, total: 3, success: false, crit: "fail" }));
  check("критический успех на одном кубике",
    ui.rollText({ ...BASE, die: 20, mod: 0, total: 20, crit: "success" }) === "Проверка: Ловкость, сложность 12 — d20: 20 +0 = 20, критический успех",
    ui.rollText({ ...BASE, die: 20, mod: 0, total: 20, crit: "success" }));
  check("старый ответ сервера (без mode, dice, crit) читается как обычный бросок",
    ui.rollVerdict({ success: true }) === "успех" && ui.rollVerdict({ success: false }) === "провал" &&
    ui.rollVerdict({ success: false, crit: "success" }) === "критический успех" && ui.rollVerdict({ success: true, crit: "fail" }) === "критический провал");
  const outside = src.replace(cut("  rollText(p) {"), "");   // сама rollText шаблон и содержит
  const literals = (outside.match(/Проверка: \$\{p\.stat\}/g) || []).length;
  check("оба потока (ход и мультиплеер) берут строку из rollText — своих больше нет",
    literals === 0 && (outside.match(/this\.rollText\(p\)/g) || []).length === 2, [literals, (outside.match(/this\.rollText\(p\)/g) || []).length]);

  // ---------- виджет броска ----------
  reset();
  ui.showDiceWidget(BASE);
  let w = $("#chat").children[0];
  check("виджет обычной проверки: кубик и подпись как раньше",
    w.className === "dice-widget" && w.innerHTML.includes(`<div class="cube">14 +2 = 16</div>`) &&
    w.innerHTML.includes(`<div class="lbl">Ловкость · сложность 12 · успех</div>`), w.innerHTML);
  ui.showDiceWidget({ ...BASE, success: false });
  w = $("#chat").children[1];
  check("виджет провала — красный кубик", w.innerHTML.includes(`<div class="cube fail">`), w.innerHTML);
  ui.showDiceWidget({ ...BASE, mode: "advantage", dice: [14, 7] });
  w = $("#chat").children[2];
  check("виджет преимущества: оба кубика в скобках, в подписи — с преимуществом",
    w.innerHTML.includes(`<div class="cube">14 +2 = 16 <span class="pair">(14 и 7)</span></div>`) &&
    w.innerHTML.includes(`Ловкость · сложность 12 · с преимуществом · успех`), w.innerHTML);
  ui.showDiceWidget({ ...BASE, mode: "disadvantage", dice: [11, 1], die: 1, total: 3, success: false, crit: "fail" });
  w = $("#chat").children[3];
  check("виджет критического провала: кубик помечен критом, подпись — критический провал",
    w.innerHTML.includes(`<div class="cube fail crit">1 +2 = 3 <span class="pair">(11 и 1)</span></div>`) &&
    w.innerHTML.includes(`с помехой · критический провал`), w.innerHTML);
  ui.showDiceWidget({ ...BASE, die: 20, mod: 0, total: 20, crit: "success" });
  check("виджет критического успеха: кубик помечен критом и не красный",
    $("#chat").children[4].innerHTML.includes(`<div class="cube crit">20 +0 = 20</div>`), $("#chat").children[4].innerHTML);
  check("стили: критический кубик и пара кубиков оформлены",
    /\.dice-widget \.cube\.crit\b/.test(css) && /\.dice-widget \.cube \.pair\b/.test(css));

  // ---------- ручной бросок ----------
  reset();
  answer = () => ({ expr: "2d6+3", rolls: [4, 2], mod: 3, total: 9 });
  await ui.roll("2d6+3");
  check("обычный ручной бросок: запрос и строка журнала как раньше",
    calls.length === 1 && calls[0][0] === "POST" && calls[0][1] === "/api/games/game11111111/dice" &&
    JSON.stringify(calls[0][2]) === JSON.stringify({ expr: "2d6+3", mode: "" }) &&
    $("#dicelog").firstChild.innerHTML === "<span>2d6+3: [4, 2]+3</span><b>= 9</b>", [calls, $("#dicelog").firstChild.innerHTML]);
  answer = () => ({ expr: "1d20", rolls: [14], dice: [14, 7], mode: "advantage", mod: 2, total: 16 });
  await ui.roll("1d20", "advantage");
  check("ручной бросок с преимуществом: режим уходит на сервер, в журнале оба кубика и взятый",
    calls[1][2].mode === "advantage" && $("#dicelog").firstChild.innerHTML === "<span>1d20 с преимуществом: [14, 7], берём 14+2</span><b>= 16</b>",
    [calls[1][2], $("#dicelog").firstChild.innerHTML]);
  answer = () => ({ expr: "1d20", rolls: [3], dice: [11, 3], mode: "disadvantage", mod: 0, total: 3 });
  await ui.roll("1d20", "disadvantage");
  check("ручной бросок с помехой", $("#dicelog").firstChild.innerHTML === "<span>1d20 с помехой: [11, 3], берём 3</span><b>= 3</b>", $("#dicelog").firstChild.innerHTML);
  check("свежий бросок сверху журнала", $("#dicelog").children.length === 3 && /с помехой/.test($("#dicelog").firstChild.innerHTML));
  answer = () => ({ expr: "1d6", rolls: [2], mod: 0, total: 2 });
  for (let i = 0; i < 14; i += 1) await ui.roll("1d6");
  check("журнал держит не больше 12 строк", $("#dicelog").children.length === 12, $("#dicelog").children.length);
  const realRoll = ui.roll;
  ui.roll = (...a) => calls.push(["roll", ...a]);
  ui.rollAdv(); ui.rollDis();
  check("кнопки панели: «с преимуществом» и «с помехой» бросают 1d20 в своём режиме",
    JSON.stringify(calls.slice(-2)) === JSON.stringify([["roll", "1d20", "advantage"], ["roll", "1d20", "disadvantage"]]), calls.slice(-2));
  ui.roll = realRoll;
  reset();
  answer = () => { throw new Error("движок недоступен"); };
  await ui.roll("1d20");
  check("сбой ручного броска — уведомление, не исключение", toasts.length === 1 && toasts[0][1] === "err" && toasts[0][0] === "движок недоступен" && !$("#dicelog").children.length, toasts);

  // ---------- правило критических ----------
  reset({ id: "game11111111", dice_crit: false });
  answer = () => ({ crit: true });
  await ui.toggleDiceCrit(true);
  check("включить правило: PUT на партию, поле обновлено в открытой игре",
    calls.length === 1 && calls[0][0] === "PUT" && calls[0][1] === "/api/games/game11111111/dice" &&
    JSON.stringify(calls[0][2]) === JSON.stringify({ crit: true }) && ui.game.dice_crit === true, calls);
  answer = () => { throw new Error("сервер молчит"); };
  $("#dice-crit").checked = false;
  await ui.toggleDiceCrit(false);
  check("сбой выключения: галочка возвращена, игроку сказано",
    $("#dice-crit").checked === true && ui.game.dice_crit === true && toasts.length === 1 && toasts[0][1] === "err",
    [$("#dice-crit").checked, ui.game.dice_crit, toasts]);
  answer = () => ({ crit: false });
  await ui.toggleDiceCrit(false);
  check("выключить правило: поле снято", ui.game.dice_crit === false && toasts.length === 1, [ui.game.dice_crit, toasts]);

  // ---------- разметка и запуск партии ----------
  const sec = html.slice(html.indexOf('id="dice-sec"'), html.indexOf('id="dicelog"'));
  check("панель кубиков: кнопки преимущества и помехи, галочка правила",
    /<button data-onclick="rollAdv">/.test(sec) && /<button data-onclick="rollDis">/.test(sec) &&
    /<input type="checkbox" id="dice-crit" data-onchange="toggleDiceCrit">/.test(sec), sec.replace(/\s+/g, " ").slice(0, 400));
  check("правило названо по-человечески: натуральная 20 — успех, 1 — провал", /Критические броски[^<]*натуральная 20[^<]*1[^<]*провал/.test(sec), "");
  const start = src.slice(src.indexOf("  startGame() {"));
  check("при входе в партию галочка правила встаёт по партии",
    /\$\("#dice-crit"\)\.checked = !!this\.game\.dice_crit;/.test(start.slice(0, start.indexOf("\n  },"))), "");

  console.log(fails ? `\nКубики на клиенте: FAIL ${fails}` : "\nКубики на клиенте: все проверки пройдены");
  process.exit(fails ? 1 : 0);
})();
