// Описание-якорь внешности на клиенте (сцена 3, пункт 2): строка в листе героя, диалог описания
// (с текстом — правка, пустое поле — мастер сочиняет сам), поле спутника, кнопка и строка у записи НПС.
// Серверная часть — stack/test_image_anchor.py. Запуск: node stack/test_image_anchor.js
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

// вырезать метод объекта ui по сигнатуре: от "  имя(" до конца метода "\n  },"
function cut(signature) {
  const start = src.indexOf(signature);
  const end = src.indexOf("\n  },", start);
  if (start < 0 || end < 0) { console.error("не найден метод " + signature.trim()); process.exit(2); }
  return src.slice(start, end + 4);
}

// мини-DOM: esc() кодирует текст так же, как браузер (без одинарных кавычек — их сервер не портит)
const escHtml = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const makeEl = (tag) => {
  const el = { tag, className: "", children: [], hidden: false, title: "", value: "", _text: "", append(...n) { this.children.push(...n); } };
  Object.defineProperty(el, "textContent", { get() { return el._text; }, set(v) { el._text = String(v); } });
  Object.defineProperty(el, "innerHTML", { get() { return escHtml(el._text); }, set(v) { el._text = String(v); } });
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl("div"));
const calls = [];    // запросы к API: [method, url, body]
let answer = null;   // (method, url, body) => ответ; бросает {status, message} — как api.req
const toasts = [];
const rerenders = [];
const api = { req: async (method, url, body) => { calls.push([method, url, body]); return answer(method, url, body); } };
const ui = vm.runInContext("({" + ["  esc(s) {", "  _anchorHelp() {", "  _anchorRow(c, isGuest) {", "  async _anchorPut(who, name, text) {",
  "  async editAnchor() {", "  async editLoreAnchor(i) {", "  async saveComp() {"].map(cut).join(",\n") +
  ",\n  toast(text, kind) { __toast(text, kind); }})",
  vm.createContext({ $, api, ic: (name) => `<i data-ic="${name}"></i>`, __toast: (text, kind) => toasts.push([text, kind]),
    document: { createElement: makeEl }, nextFrame: (fn) => fn() }));
ui._mpIsGuest = () => false;
ui.renderSheet = () => rerenders.push("sheet");
ui.renderLore = () => rerenders.push("lore");
ui.renderChat = () => rerenders.push("chat");
ui.closeComp = () => rerenders.push("close");
let dialogAnswer = null;
ui.dialog = async () => dialogAnswer;

const A = "young woman, long auburn braids, green eyes, worn brown leather coat";
function game() {
  return { id: "game11111111", character: { name: "Арина", race: "человек", class: "следопыт", anchor: A },
    companion: null, lore: [{ title: "Лис", content: "Информатор", enabled: true },
      { title: "Бром", content: "Кузнец", enabled: true, anchor: "bald blacksmith" }] };
}
const reset = (g = game()) => { calls.length = 0; toasts.length = 0; rerenders.length = 0; answer = null; dialogAnswer = null; ui.game = g; };
const err = (status, message) => { throw Object.assign(new Error(message), { status }); };
const last = () => calls[calls.length - 1];

(async () => {
  // ---------- строка в листе героя ----------
  check("лист героя: строка «Внешность для художника» с готовым описанием и кнопкой правки",
    /anchor-row/.test(ui._anchorRow(game().character, false)) && ui._anchorRow(game().character, false).includes(A) &&
    /data-onclick="editAnchor"/.test(ui._anchorRow(game().character, false)), ui._anchorRow(game().character, false));
  const empty = ui._anchorRow({ name: "Арина" }, false);
  check("лист героя: описания ещё нет — сказано, что составится само", empty.includes("составится при первой картинке") && !/undefined/.test(empty), empty);
  const guest = ui._anchorRow({ name: "Кай" }, true);
  check("лист героя: гость видит «не задана» без кнопки правки",
    guest.includes("не задана") && !/editAnchor/.test(guest), guest);
  check("лист героя: описание экранируется как текст",
    !ui._anchorRow({ anchor: '<img src=x onerror="x">' }, false).includes("<img"), ui._anchorRow({ anchor: "<b>x</b>" }, false));
  const sheet = cut("  renderSheet() {");
  check("лист героя: строка вставляется в лист рядом с именем (в обоих режимах — вне блоков «не в новелле»)",
    sheet.includes("const anchorRow = this._anchorRow(c, isGuest);") &&
    sheet.indexOf("${anchorRow}") > sheet.indexOf('class="sub"') && sheet.indexOf("${anchorRow}") < sheet.indexOf("${this.game.companion"), sheet.slice(sheet.indexOf("${anchorRow}") - 60, sheet.indexOf("${anchorRow}") + 40));

  // ---------- герой: правка текста ----------
  reset();
  dialogAnswer = "  red-haired scout, scar on the cheek  ";
  answer = (method, url, body) => (method === "PATCH" && body.anchor.startsWith("red-haired") ? { ...ui.game.character, anchor: body.anchor.trim() } : err(500, "не то"));
  await ui.editAnchor();
  check("герой: текст из диалога уходит правкой листа, якорь в игре обновляется, лист перерисовывается",
    last() && last()[0] === "PATCH" && last()[1] === "/api/games/game11111111/character" && last()[2].anchor === "red-haired scout, scar on the cheek" &&
    ui.game.character.anchor === "red-haired scout, scar on the cheek" && rerenders.join() === "sheet", [calls, ui.game.character.anchor, rerenders]);

  // ---------- герой: пустое поле — сочиняет мастер ----------
  reset(game());
  ui.game.character.anchor = "";
  dialogAnswer = "   ";
  answer = (method, url, body) => (method === "POST" && url === "/api/games/game11111111/anchor" && body.who === "hero" && body.name === ""
    ? { anchor: "composed by the master" } : err(500, "не то"));
  await ui.editAnchor();
  check("герой: пустое поле — мастер сочиняет описание (POST /anchor), оно сохраняется в игре",
    calls.length === 1 && ui.game.character.anchor === "composed by the master", calls);

  // ---------- отмена и сбой ----------
  reset();
  dialogAnswer = null;
  await ui.editAnchor();
  check("герой: отмена диалога — ни запросов, ни изменений", calls.length === 0 && ui.game.character.anchor === A, calls);
  reset();
  ui.game.character.anchor = "";
  dialogAnswer = "";
  answer = () => err(502, "мастер не смог описать внешность — попробуйте ещё раз или впишите описание руками");
  await ui.editAnchor();
  check("герой: мастер не смог — ошибка уведомлением, прежнее (пустое) описание не тронуто",
    toasts.length === 1 && toasts[0][1] === "err" && /не смог/.test(toasts[0][0]) && ui.game.character.anchor === "" && rerenders.length === 0, [toasts, rerenders]);
  reset();
  ui._mpIsGuest = () => true;
  dialogAnswer = "x";
  await ui.editAnchor();
  check("герой: гость мультиплеера описание героя партии не правит", calls.length === 0, calls);
  ui._mpIsGuest = () => false;
  reset({ ...game(), character: null });
  dialogAnswer = "x";
  await ui.editAnchor();
  check("герой: партия без героя — диалог не открывается", calls.length === 0, calls);

  // ---------- НПС ----------
  reset();
  dialogAnswer = "skinny boy, fox-red hair";
  answer = (method, url, body) => (method === "PUT" ? body.lore : err(500, "не то"));
  await ui.editLoreAnchor("0");
  check("НПС: текст уходит правкой списка знаний — меняется только эта запись, чужие якоря целы",
    last()[0] === "PUT" && last()[1] === "/api/games/game11111111/lore" && last()[2].lore[0].anchor === "skinny boy, fox-red hair" &&
    last()[2].lore[1].anchor === "bald blacksmith" && ui.game.lore[0].anchor === "skinny boy, fox-red hair" && rerenders.join() === "lore", [calls, rerenders]);
  reset();
  dialogAnswer = "";
  answer = (method, url, body) => (method === "POST" && body.who === "npc" && body.name === "Лис" ? { anchor: "made for the fox" } : err(500, "не то"));
  await ui.editLoreAnchor(0);
  check("НПС: пустое поле — мастер сочиняет по имени записи", calls.length === 1 && ui.game.lore[0].anchor === "made for the fox", calls);
  reset();
  dialogAnswer = "x";
  await ui.editLoreAnchor(7);
  check("НПС: записи с таким номером нет — ничего не происходит", calls.length === 0 && dialogAnswer === "x", calls);
  reset();
  dialogAnswer = "";
  answer = () => err(502, "мастер не смог описать внешность");
  await ui.editLoreAnchor(1);
  check("НПС: мастер не смог — ошибка уведомлением, прежний якорь на месте",
    toasts.length === 1 && toasts[0][1] === "err" && ui.game.lore[1].anchor === "bald blacksmith" && rerenders.length === 0, [toasts, rerenders]);
  const lore = cut("  renderLore() {");
  check("знания мира: у записи кнопка описания для художника и строка с готовым описанием",
    /data-onclick="editLoreAnchor" data-arg="\$\{i\}"/.test(lore) && /\$\{e\.anchor \? `[^`]*class="la"/.test(lore), lore.slice(0, 200));

  // ---------- спутник ----------
  reset({ ...game(), companion: { name: "Бор", appearance: "гном", personality: "" } });
  $("#comp-name").value = "Бор";
  $("#comp-appearance").value = "гном";
  $("#comp-personality").value = "";
  $("#comp-anchor").value = "  stocky dwarf, braided beard  ";
  answer = (method, url, body) => ({ companion: { ...body.companion, anchor: body.companion.anchor.trim() } });
  await ui.saveComp();
  check("спутник: описание для художника уходит в форме (без краёв)",
    last()[2].companion.anchor === "stocky dwarf, braided beard" && ui.game.companion.anchor === "stocky dwarf, braided beard", calls);
  reset({ ...game(), companion: { name: "Бор", appearance: "гном", personality: "", anchor: "old anchor" } });
  $("#comp-name").value = "Бор";
  $("#comp-appearance").value = "гном";
  $("#comp-personality").value = "";
  $("#comp-anchor").value = "";
  answer = (method, url, body) => ({ companion: { ...body.companion, anchor: "old anchor" } });
  await ui.saveComp();
  check("спутник: поле очищено — прежнее описание не затирается (сервер оставляет старое)",
    !("anchor" in last()[2].companion) && ui.game.companion.anchor === "old anchor", calls);

  // ---------- разметка и стили ----------
  const m = html.match(/<label class="field"><span>Внешность для художника[^<]*<\/span><input id="comp-anchor" maxlength="240"[^>]*><\/label>/);
  check("разметка: поле описания для художника в модалке спутника",
    m !== null && html.indexOf('id="comp-anchor"') > html.indexOf('id="comp-modal"') && html.indexOf('id="comp-anchor"') < html.indexOf('data-onclick="saveComp"'),
    html.slice(html.indexOf('id="comp-anchor"') - 80, html.indexOf('id="comp-anchor"') + 80));
  const editComp = cut("  editComp() {");
  check("спутник: форма заполняется и очищается вместе с остальными полями",
    editComp.includes('$("#comp-anchor").value = c?.anchor || "";'), editComp);
  check("стили: строка якоря в листе героя и строка описания у записи знаний оформлены",
    /\.anchor-row\s*\{/.test(css) && /\.anchor-text\s*\{/.test(css) && /\.loree \.la\s*\{/.test(css));

  console.log(fails ? `\nПРОВАЛОВ: ${fails}` : "\nВсе проверки пройдены");
  process.exit(fails ? 1 : 0);
})();
