// Статистика веток на клиенте: блок в настройках — по ветке «ответов · сбоев · в
// среднем», отказы у внешних, сколько раз выручила запасная, с какой даты считается;
// кнопка сброса. Строится через createElement/textContent.
// Серверная часть — stack/test_stats.py. Запуск: node stack/test_stats.js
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

// мини-DOM: элемент с классом, текстом и детьми; textContent = "" убирает детей, как в браузере
const makeEl = (tag) => {
  const el = { tag, className: "", children: [], _text: "", append(...n) { this.children.push(...n); } };
  Object.defineProperty(el, "textContent", {
    get() { return el._text; },
    set(v) { el._text = String(v); if (el._text === "") el.children.length = 0; },
  });
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl("div"));
const plural = vm.runInContext("({" + cut("  plural(n, one, few, many) {") + "}).plural", vm.createContext({}));
const ctx = vm.createContext({ $, document: { createElement: makeEl }, fmt: { plural } });
const ui = vm.runInContext("({" + cut("  _legLine(label, leg, refusals) {") + ",\n" + cut("  _renderStats(st) {") + "})", ctx);

const line = (i) => {
  const row = $("#stats-list").children[i];
  return `${row.children[0].textContent} | ${row.children[1].textContent}`;
};
const lines = () => $("#stats-list").children.map((_, i) => line(i));

const leg = (ok, fail = 0, refused = 0, avg = 0) => ({ ok, fail, refused, avg });
const full = {
  since: "2026-12-24",
  text: { local: leg(12, 0, 0, 2.3), external: leg(40, 3, 2, 6.5) },
  image: { local: leg(1, 0, 0, 41), external: leg(0, 1) },
  fallbacks: { text: 3, image: 1 },
};
ui._renderStats(full);
check("строки: четыре ветки и строка запасной — в порядке мастер/художник, локальная/внешняя",
  lines().map((l) => l.split(" | ")[0]).join("; ") === "Мастер · локальная; Мастер · внешняя; Художник · локальная; Художник · внешняя; Выручила запасная",
  lines());
check("строка ветки: ответы и среднее время, запятая — десятичный разделитель",
  line(0) === "Мастер · локальная | 12 ответов · в среднем 2,3 с", line(0));
check("строка внешней: сбои и сколько из них отказов",
  line(1) === "Мастер · внешняя | 40 ответов · 3 сбоя (отказов 2) · в среднем 6,5 с", line(1));
check("ветка без ответов: только сбои, без среднего времени",
  line(3) === "Художник · внешняя | 0 ответов · 1 сбой", line(3));
check("у локальной ветки отказов не бывает — скобки нет",
  !line(0).includes("отказов") && !line(2).includes("отказов"), line(0));
check("запасная: отдельно текст и картинки",
  line(4) === "Выручила запасная | текст: 3 · картинки: 1", line(4));
check("дата начала счёта — в русской записи",
  $("#stats-since").textContent === "Считается с 24.12.2026", $("#stats-since").textContent);
check("строки — готовым классом statline из стилей (числа табличные, значение золотом)",
  $("#stats-list").children.every((r) => r.className === "statline") && /\.statline\s*\{/.test(css) && /\.statline b\s*\{/.test(css),
  $("#stats-list").children.map((r) => r.className));

ui._renderStats({ since: "2026-12-25", text: { local: leg(1), external: leg(2, 5, 5) }, image: { local: leg(0), external: leg(21) },
                  fallbacks: {} });
check("начала с нуля и множественное число: 1 ответ, 2 ответа, 5 сбоев, 21 ответ",
  line(0) === "Мастер · локальная | 1 ответ" && line(1) === "Мастер · внешняя | 2 ответа · 5 сбоев (отказов 5)"
  && line(3) === "Художник · внешняя | 21 ответ" && line(4) === "Выручила запасная | текст: 0 · картинки: 0", lines());

ui._renderStats(undefined);
check("нет данных о статистике (старый сервер): список пуст, дата пустая",
  $("#stats-list").children.length === 0 && $("#stats-since").textContent === "", lines());
ui._renderStats({});
check("ответ без полей статистики: список пуст, без падения",
  $("#stats-list").children.length === 0 && $("#stats-since").textContent === "", lines());

const reset = cut("  async resetStats() {");
check("сброс: POST на эндпоинт сброса, блок перерисован ответом, уведомление",
  reset.includes('api.req("POST", "/api/settings/stats/reset")') && reset.includes("this._renderStats(r.stats)")
  && reset.includes('this.toast("Статистика веток сброшена", "ok")'));
check("настройки: блок рисуется при открытии — из поля stats ответа настроек",
  cut("  async openSettings() {").includes("this._renderStats(s.stats)"));
check("безопасность: блок строится через createElement/textContent, без innerHTML",
  !/innerHTML/.test(cut("  _renderStats(st) {") + cut("  _legLine(label, leg, refusals) {")));

const at = html.indexOf('<h3 class="section-title">Статистика веток</h3>');
const block = html.slice(at, html.indexOf('<h3 class="section-title">Модели движка (локальные)</h3>', at));
check("разметка: блок статистики — после диагностики, перед моделями движка",
  at > html.indexOf('id="diag-preview"') && at > 0 && block.length > 0);
check("разметка: список, строка даты и кнопка сброса на месте",
  block.includes('<div id="stats-list"></div>') && block.includes('id="stats-since"')
  && /<button data-onclick="resetStats">Сбросить статистику<\/button>/.test(block));
check("разметка: подсказка объясняет счёт и обещает, что расход сброс не тронет",
  block.includes("до сброса") && block.includes("расход за день сброс не трогает"));

console.log(fails ? "\nПРОВАЛОВ: " + fails : "\nВсе проверки пройдены");
process.exit(fails ? 1 : 0);
