// Возможности движка на клиенте (сцена 3, пункт 1): строка в «Диагностике» настроек —
// версия, админ-API, img2img, озвучка, распознавание — и разовое уведомление при старте
// партии, если движку чего-то не хватает (подсказку собирает сервер: GET /api/engine/models/status).
// Серверная часть — stack/test_settings_api.py. Запуск: node stack/test_engine_caps.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..");
const src = fs.readFileSync(path.join(root, "app", "static", "app.js"), "utf8");
const html = fs.readFileSync(path.join(root, "app", "static", "index.html"), "utf8");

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

// мини-DOM: текст = "" убирает детей, как в браузере
const makeEl = (tag) => {
  const el = { tag, className: "", children: [], hidden: false, title: "", _text: "", append(...n) { this.children.push(...n); } };
  Object.defineProperty(el, "textContent", {
    get() { return el._text; },
    set(v) { el._text = String(v); if (el._text === "") el.children.length = 0; },
  });
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl("div"));
let answer = null;   // что отвечает GET /api/engine/models/status
const toasts = [];
const api = { req: async () => answer };
const ui = vm.runInContext("({" + ["  _engineCapsText(st) {", "  _renderEngineCaps() {", "  async _engineTick() {"].map(cut).join(",\n") +
  ",\n  toast(text, kind) { __toast(text, kind); }})", vm.createContext({ $, api, __toast: (text, kind) => toasts.push([text, kind]) }));
ui.game = { id: "game11111111" };   // _engineTick выходит, если game === null

const full = { up: true, admin: true, model: "qwen3-30b-a3b-q4_k_m", tts: false, stt: false,
  version: "1.125.1", img2img: true, vision: false, hint: "" };
const OLD = { ...full, version: "1.60.0", img2img: false, admin: false,
  hint: "админ-API движка выключен — модели не сменить на лету: запустите движок через start_game.bat (лаунчер сам передаёт --admin); движок не умеет img2img (нужен KoboldCpp 1.62.2 или новее): рисунок по опорной картинке не выйдет — обновите stack/koboldcpp.exe" };

// ---------- строка возможностей ----------
check("строка: версия и все четыре способности",
  ui._engineCapsText(full) === "KoboldCpp 1.125.1 · админ-API: есть · img2img: есть · озвучка: нет · распознавание: нет",
  ui._engineCapsText(full));
check("строка: озвучка и распознавание включены; img2img неизвестен (версию не разобрать)",
  ui._engineCapsText({ ...full, tts: true, stt: true, img2img: null }) ===
  "KoboldCpp 1.125.1 · админ-API: есть · img2img: неизвестно · озвучка: есть · распознавание: есть",
  ui._engineCapsText({ ...full, tts: true, stt: true, img2img: null }));
check("строка: img2img точно нет",
  ui._engineCapsText({ ...full, img2img: false }).includes("img2img: нет"), ui._engineCapsText({ ...full, img2img: false }));
check("строка: движок не назвал версию — без висячего пробела",
  ui._engineCapsText({ ...full, version: null }) === "KoboldCpp · админ-API: есть · img2img: есть · озвучка: нет · распознавание: нет",
  ui._engineCapsText({ ...full, version: null }));
check("строка: движок недоступен или статус ещё не получен",
  ui._engineCapsText({ up: false }) === "Движок: недоступен" && ui._engineCapsText(null) === "Движок: недоступен",
  [ui._engineCapsText({ up: false }), ui._engineCapsText(null)]);

// ---------- строка в настройках ----------
ui._engineStatus = full;
ui._renderEngineCaps();
check("диагностика: всё на месте — обычная строка без подсказки",
  $("#engine-caps-line").textContent === ui._engineCapsText(full) && $("#engine-caps-line").className === "diag-out" &&
  $("#engine-caps-line").title === "", [$("#engine-caps-line").textContent, $("#engine-caps-line").className]);
ui._engineStatus = OLD;
ui._renderEngineCaps();
check("диагностика: есть подсказка — строка с пометкой ошибки, подсказка в тексте и во всплывающей подсказке",
  $("#engine-caps-line").className === "diag-out err" && $("#engine-caps-line").textContent === ui._engineCapsText(OLD) + " — " + OLD.hint &&
  $("#engine-caps-line").title === OLD.hint, $("#engine-caps-line").className);
ui._engineStatus = null;
ui._renderEngineCaps();
check("диагностика: статус ещё не приходил — честно «недоступен»",
  $("#engine-caps-line").textContent === "Движок: недоступен" && $("#engine-caps-line").className === "diag-out",
  $("#engine-caps-line").textContent);

// ---------- опрос статуса: уведомление один раз ----------
(async () => {
  answer = OLD;
  await ui._engineTick();
  check("опрос: подсказка показана уведомлением и продублирована у чипа движка",
    toasts.length === 1 && toasts[0][0] === OLD.hint && toasts[0][1] === "info" && $("#engine-chip").title === OLD.hint,
    [toasts, $("#engine-chip").title]);
  await ui._engineTick();
  await ui._engineTick();
  check("опрос: одна и та же подсказка не сыплется каждые 15 секунд", toasts.length === 1, toasts.length);
  answer = { ...full, hint: "другая подсказка" };
  await ui._engineTick();
  check("опрос: подсказка изменилась — игрок узнает новое", toasts.length === 2 && toasts[1][0] === "другая подсказка", toasts);
  answer = full;
  await ui._engineTick();
  check("опрос: нечего советовать — без уведомлений, чип чистый", toasts.length === 2 && $("#engine-chip").title === "", toasts.length);
  answer = null;
  toasts.length = 0;
  await ui._engineTick();
  check("опрос: движок молчит — без уведомлений, строка «недоступен»",
    toasts.length === 0 && $("#engine-caps-line").textContent === "Движок: недоступен", toasts.length);

  // ---------- разметка и связка ----------
  const ids = (html.match(/id="engine-caps-line"/g) || []).length;
  check("разметка: строка возможностей одна, в «Диагностике» сразу после строки моделей",
    ids === 1 && html.indexOf('id="engine-caps-line"') > html.indexOf('id="models-line"') &&
    html.indexOf('id="engine-caps-line"') < html.indexOf('data-onclick="diag" data-arg="server"'), ids);
  const open = cut("  async openSettings() {");
  check("настройки: при открытии строка возможностей рисуется сразу, не ждёт опроса",
    open.includes("this._renderEngineCaps()"), open);

  console.log(fails ? `\nПРОВАЛОВ: ${fails}` : "\nВсе проверки пройдены");
  process.exit(fails ? 1 : 0);
})();
