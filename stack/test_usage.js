// Расход внешней ветки на клиенте: строка расхода за день в настройках, разбор
// чисел из полей цен, уведомление о дневном потолке (событие notice хода и
// «Продолжить», поле notice в ответе картинки). Запуск: node stack/test_usage.js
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

// ---------- строка расхода за день ----------
const line = { textContent: "", className: "" };
const ctx = vm.createContext({
  $: (sel) => (sel === "#usage-line" ? line : null),
  fmt: { plural: (n, one, few, many) => (n === 1 ? one : many) },   // упрощённая: здесь важна строка целиком
});
const ui = vm.runInContext("({" + cut("  _renderUsage(u) {") + "})", ctx);

ui._renderUsage({ text: { in: 1200, out: 340 }, image: { n: 0 }, cost: 0, limit: 0, capped: false,
                  prices: { in: 0, out: 0, image: 0 } });
check("без цен: только токены и картинки — без денег и лимита",
  /1.?200 входных и 340 выходных токенов, 0 картинок$/.test(line.textContent) && line.className === "diag-out", line.textContent);

ui._renderUsage({ text: { in: 120, out: 7 }, image: { n: 1 }, cost: 0.04254, limit: 1, capped: false,
                  prices: { in: 1, out: 8, image: 0.04 } });
check("с ценами: стоимость и дневной лимит, запятая — десятичный разделитель",
  line.textContent === "Сегодня через внешний API: 120 входных и 7 выходных токенов, 1 картинка — около 0,0425 из дневного лимита 1",
  line.textContent);

ui._renderUsage({ text: { in: 500, out: 100 }, image: { n: 3 }, cost: 0.000254, limit: 0.0002, capped: true,
                  prices: { in: 1, out: 0, image: 0 } });
check("лимит исчерпан: строка краснеет и объясняет, что дальше; мелкие суммы — без потери точности",
  line.className === "diag-out err"
  && line.textContent === "Сегодня через внешний API: 500 входных и 100 выходных токенов, 3 картинок — около 0,000254 из дневного лимита 0,0002. Лимит исчерпан: до завтра работает локальная модель",
  line.textContent);

ui._renderUsage(undefined);
check("нет данных о расходе: строка пустая", line.textContent === "" && line.className === "diag-out", line.textContent);
ui._renderUsage({});
check("ответ без сведений о расходе (старый сервер): строка пустая", line.textContent === "" && line.className === "diag-out", line.textContent);

// ---------- числа из полей цен ----------
const num = vm.runInContext("({" + cut("  _num(value) {") + "})._num", vm.createContext({}));
check("число: запятая и точка — десятичные разделители", num("0,5") === 0.5 && num("2,75") === 2.75 && num("3.5") === 3.5);
check("число: пустое, null и мусор — 0", num("") === 0 && num("   ") === 0 && num("abc") === 0 && num(undefined) === 0 && num(null) === 0);
check("число: отрицательное — 0 (цены и лимит не бывают отрицательными)", num("-3") === 0 && num("-0,5") === 0);
check("число: пробелы по краям и экспонента", num(" 12 ") === 12 && num("1e-3") === 0.001 && num("8.") === 8);

// ---------- уведомление о потолке ----------
const toasts = [];
const nctx = vm.createContext({ __toast: (text, kind) => toasts.push([text, kind]) });
// методам нужен this.toast — в стенде он пишет в список
const nui = vm.runInContext("({" + cut("  _notice(p) {") + ",\n" + cut("  _flushNotices() {")
  + ",\n  toast(text, kind) { __toast(text, kind); }})", nctx);
nui._notice({ text: "лимит исчерпан" });
nui._notice({});
nui._notice(undefined);
nui._flushNotices();
check("notice: накопленное показывается уведомлением, пустые — нет",
  JSON.stringify(toasts) === JSON.stringify([["лимит исчерпан", "info"]]), JSON.stringify(toasts));
nui._flushNotices();
check("notice: после показа очередь пуста (второй flush молчит)", toasts.length === 1, JSON.stringify(toasts));

const run = cut("  async runTurn(url, body, userText) {");
check("ход: событие notice собирается, уведомление — после синхронизации с сервером",
  run.includes('event === "notice"') && run.includes("this._notice(p)") && run.includes("this._flushNotices()")
  && run.indexOf("this._notice(p)") < run.indexOf("this.rebuildChat()") && run.indexOf("this._flushNotices()") > run.indexOf("this.rebuildChat()"));
const cont = cut("  async continueTurn() {");
check("«Продолжить»: то же — notice собран и показан после перерисовки",
  cont.includes('event === "notice"') && cont.includes("this._notice(p)") && cont.includes("this._flushNotices()"));

const gstart = src.indexOf("  async genImage(mode, promptText, silent) {");
const gen = src.slice(gstart, src.indexOf("  renderGallery() {", gstart));
check("картинка: notice из ответа — уведомлением, в галерею это поле не попадает",
  gen.includes('if (meta.notice) this.toast(meta.notice, "info")') && gen.includes("delete meta.notice")
  && gen.indexOf("delete meta.notice") < gen.indexOf("this.game.images = ["));

// ---------- настройки ----------
const open = cut("  async openSettings() {");
check("настройки: поля цен и лимита заполняются с сервера, строка расхода рисуется",
  ["#set-price-in", "#set-price-out", "#set-daily-limit", "#set-img-price"].every((id) => open.includes(`$("${id}").value =`))
  && open.includes("this._renderUsage(s.usage)"));
const save = cut("  async saveSettings() {");
check("настройки: цены и лимит уходят на сервер числами — те же четыре поля",
  ["external_price_in", "external_price_out", "image_ext_price", "external_daily_limit"].every((key) => save.includes(`${key}: this._num(`)));
const apply = cut("  async applyProvider(arg) {");
check("применение режима: сервер ответил capped — строка результата объясняет, почему без внешней ветки; расход перерисован",
  apply.includes('if (r.capped) text += " — дневной лимит внешнего API исчерпан, до завтра работает локальная"')
  && apply.includes("this._renderUsage(s?.usage)")
  && apply.indexOf("if (r.capped)") < apply.indexOf("out.textContent = text"));

function block(id, nextId) {
  const a = html.indexOf(`<div id="${id}"`);
  const b = html.indexOf(`<div id="${nextId}"`, a);
  return a < 0 || b < 0 ? "" : html.slice(a, b);
}
const prov = block("prov-external", "prov-text-hybrid");
const img = block("img-external", "img-hybrid");
check("разметка: цены и лимит мастера, строка расхода — в блоке внешней ветки мастера (виден только с ней)",
  prov.length > 0 && ["set-price-in", "set-price-out", "set-daily-limit", "usage-line"].every((id) => prov.includes(`id="${id}"`)));
check("разметка: цена картинки — в блоке внешней ветки художника",
  img.length > 0 && img.includes('id="set-img-price"') && !prov.includes("set-img-price"));
check("разметка: поля цен числовые и неотрицательные",
  [...(prov + img).matchAll(/<input id="set-(?:price-in|price-out|daily-limit|img-price)"[^>]*>/g)].length === 4
  && [...(prov + img).matchAll(/<input id="set-(?:price-in|price-out|daily-limit|img-price)"[^>]*>/g)].every((m) => /type="number"/.test(m[0]) && /min="0"/.test(m[0])));

console.log(fails ? "\nПРОВАЛОВ: " + fails : "\nВсе проверки пройдены");
process.exit(fails ? 1 : 0);
