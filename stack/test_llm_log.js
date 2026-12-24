// Журнал запросов на клиенте: блок в настройках — строки-роли, по клику промпт с
// ответом; галочка применяется кнопкой «Показать журнал» сразу; очистка. Всё строится
// через createElement/textContent — в промптах текст партии.
// Серверная часть — stack/test_llm_log.py. Запуск: node stack/test_llm_log.js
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

// мини-DOM: текст = "" убирает детей, как в браузере; dataset — data-атрибуты
const makeEl = (tag) => {
  const el = { tag, className: "", children: [], dataset: {}, hidden: false, _text: "", append(...n) { this.children.push(...n); } };
  Object.defineProperty(el, "textContent", {
    get() { return el._text; },
    set(v) { el._text = String(v); if (el._text === "") el.children.length = 0; },
  });
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl("div"));
const calls = [];   // запросы к API: [method, url, body]
const toasts = [];
const api = { req: async (method, url, body) => { calls.push([method, url, body]); if (api.answer) return api.answer(method, url, body); return {}; } };
const ui = vm.runInContext("({" + ["  _llmLogMeta(e) {", "  _renderLlmLog(r) {", "  async llmLogRefresh() {", "  _llmLogText(e) {",
  "  async llmLogShow(id) {", "  async llmLogClear() {"].map(cut).join(",\n") + ",\n  toast(text, kind) { __toast(text, kind); }})",
  vm.createContext({ $, document: { createElement: makeEl }, api, __toast: (text, kind) => toasts.push([text, kind]) }));

const ts = new Date(2026, 11, 24, 14, 2, 11).getTime() / 1000;   // местное время — не зависит от пояса
const entry = (over = {}) => ({ id: 7, role: "judge", title: "Судья проверок", ts, provider: "external", model: "gpt-test",
  seconds: 0.75, ok: true, error: "", calls: 12, fail: 1, truncated: false, ...over });

// ---------- строка роли ----------
check("строка роли: время, ветка, длительность (запятая), исход, счётчики вызовов",
  ui._llmLogMeta(entry()) === "14:02:11 · внешняя · 0,75 с · ответ получен · вызовов 12, сбоев 1", ui._llmLogMeta(entry()));
check("строка роли: один вызов — без счётчиков; локальная; сбой",
  ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 1, ok: false })) === "14:02:11 · локальная · 0,75 с · сбой",
  ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 1, ok: false })));
check("строка роли: никто не ответил — так и написано, длительность в нулях не теряется",
  ui._llmLogMeta(entry({ provider: null, seconds: 30.5, ok: false, calls: 2, fail: 2 })) === "14:02:11 · не ответила · 30,5 с · сбой · вызовов 2, сбоев 2",
  ui._llmLogMeta(entry({ provider: null, seconds: 30.5, ok: false, calls: 2, fail: 2 })));
// живые числа 24.12.2026 (локальная модель с рассуждениями): сырое число печатало «293,223 с» —
// читалось как двести девяносто три тысячи секунд
check("длительность: десятые до минуты, минуты и часы после — без хвоста из трёх знаков",
  ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 0, seconds: 54.314 })) === "14:02:11 · локальная · 54,3 с · ответ получен"
  && ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 0, seconds: 119.059 })) === "14:02:11 · локальная · 1 мин 59 с · ответ получен"
  && ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 0, seconds: 293.223 })) === "14:02:11 · локальная · 4 мин 53 с · ответ получен"
  && ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 0, seconds: 9.436 })) === "14:02:11 · локальная · 9,44 с · ответ получен",
  [54.314, 119.059, 293.223, 9.436].map((s) => ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 0, seconds: s }))).join(" | "));
check("длительность: округление через границу минуты и час",
  ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 0, seconds: 59.96 })) === "14:02:11 · локальная · 1 мин 0 с · ответ получен"
  && ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 0, seconds: 3720 })) === "14:02:11 · локальная · 1 ч 2 мин · ответ получен",
  [59.96, 3720].map((s) => ui._llmLogMeta(entry({ provider: "local", calls: 1, fail: 0, seconds: s }))).join(" | "));

// ---------- список ----------
const list = $("#llmlog-list");
ui._renderLlmLog({ on: true, entries: [entry(), entry({ id: 9, title: "Мастер: рассказчик", calls: 1, fail: 0 })] });
const rows = list.children;
check("список: строка на роль — кнопка-строка с обработчиком и id записи, подпись из каталога",
  rows.length === 2 && rows.every((r) => r.tag === "button" && r.className === "llmlog-row")
  && rows[0].dataset.onclick === "llmLogShow" && rows[0].dataset.arg === "7" && rows[1].dataset.arg === "9"
  && rows[0].textContent.startsWith("Судья проверок · 14:02:11") && rows[1].textContent.startsWith("Мастер: рассказчик · "),
  rows.map((r) => r.textContent));
$("#llmlog-view").textContent = "старый просмотр";
$("#llmlog-view").hidden = false;
ui._renderLlmLog({ on: true, entries: [entry()] });
check("список: при перерисовке прежние строки и открытый просмотр снимаются",
  list.children.length === 1 && $("#llmlog-view").hidden === true && $("#llmlog-view").textContent === "");
ui._renderLlmLog({ on: true, entries: [] });
check("список: пустой журнал перерисовывается без остатков", list.children.length === 0);

// ---------- просмотр ----------
const text = ui._llmLogText({ ...entry(), messages: [{ role: "system", content: "Ты — судья." }, { role: "user", content: "осмотреться" }],
  answer: "{\"needs_check\": true}" });
check("просмотр: заголовок, промпт по сообщениям с ролями, ответ — разделены",
  text.startsWith("Судья проверок · 14:02:11") && text.includes("——— промпт ———\n[system]\nТы — судья.\n\n[user]\nосмотреться\n\n——— ответ ———\n{\"needs_check\": true}"),
  text);
const failed = ui._llmLogText(entry({ ok: false, error: "ни один провайдер не ответил", messages: [], answer: "", truncated: true }));
check("просмотр: сбой назван под заголовком, пустой ответ — «(пусто)», обрезка отмечена",
  failed.includes("\nсбой: ни один провайдер не ответил\n") && failed.includes("(слишком длинный промпт или ответ обрезан)") && failed.endsWith("(пусто)"),
  failed);
check("просмотр: без сообщений — раздел промпта пустой, не падает",
  ui._llmLogText(entry({ messages: undefined })).includes("——— промпт ———\n\n\n——— ответ ———\n(пусто)"));
// какая модель ответила — видно в просмотре (у JSON-вызовов в живом журнале модель была пуста)
check("просмотр: модель, которая ответила, — строкой под заголовком; нет модели — нет строки",
  text.includes("сбоев 1\nмодель: gpt-test\n") && !ui._llmLogText(entry({ model: null, messages: [] })).includes("модель:"),
  text.split("\n").slice(0, 3).join(" | "));

// ---------- обновление: галочка применяется сразу ----------
ui._settings = { llm_log: false };
$("#set-llm-log").checked = true;
calls.length = 0;
api.answer = (method, url) => (url === "/api/llm/log" ? { on: true, entries: [entry()] } : { llm_log: true });
(async () => {
  await ui.llmLogRefresh();
  check("обновление: галочка изменилась — сначала она уходит на сервер, потом читается журнал",
    JSON.stringify(calls.map((c) => c.slice(0, 2))) === JSON.stringify([["PUT", "/api/settings/flags"], ["GET", "/api/llm/log"]])
    && calls[0][2] && calls[0][2].llm_log === true && ui._settings.llm_log === true && list.children.length === 1
    && $("#llmlog-out").textContent === "ролей в журнале: 1 — выберите строку", [calls.map((c) => c.slice(0, 2)), $("#llmlog-out").textContent]);
  calls.length = 0;
  await ui.llmLogRefresh();
  check("обновление: галочка на месте — лишнего запроса настроек нет",
    JSON.stringify(calls.map((c) => c.slice(0, 2))) === JSON.stringify([["GET", "/api/llm/log"]]), calls.map((c) => c.slice(0, 2)));
  $("#set-llm-log").checked = false;
  calls.length = 0;
  api.answer = (method, url) => (url === "/api/llm/log" ? { on: false, entries: [] } : { llm_log: false });
  await ui.llmLogRefresh();
  check("обновление: галочку сняли — сервер гасит журнал, список пуст, подсказка как его вернуть",
    calls[0][0] === "PUT" && calls[0][2].llm_log === false && list.children.length === 0
    && $("#llmlog-out").textContent === "журнал выключен — поставьте галочку и снова нажмите «Показать журнал»"
    && $("#llmlog-out").className === "diag-out", $("#llmlog-out").textContent);
  api.answer = (method, url) => ({ on: true, entries: [] });
  await ui.llmLogRefresh();
  check("обновление: журнал включён и пуст — сказано, откуда возьмутся записи",
    $("#llmlog-out").textContent === "записей ещё нет — сделайте ход", $("#llmlog-out").textContent);
  api.answer = () => { throw new Error("нет связи с приложением"); };
  await ui.llmLogRefresh();
  check("обновление: сбой связи — причина в строке состояния, красным",
    $("#llmlog-out").textContent === "нет связи с приложением" && $("#llmlog-out").className === "diag-out err", $("#llmlog-out").textContent);

  // ---------- запись, очистка ----------
  $("#llmlog-view").hidden = true;
  api.answer = (method, url) => ({ ...entry(), messages: [{ role: "user", content: "привет" }], answer: "ответ" });
  await ui.llmLogShow("7");
  check("запись: забирается по id, промпт с ответом раскрываются в окне просмотра",
    calls[calls.length - 1][1] === "/api/llm/log/7" && $("#llmlog-view").hidden === false
    && $("#llmlog-view").textContent.includes("——— промпт ———\n[user]\nпривет") && $("#llmlog-view").textContent.endsWith("ответ"),
    $("#llmlog-view").textContent);
  api.answer = () => { throw Object.assign(new Error("запись уже вытеснена"), { status: 404 }); };
  toasts.length = 0;
  calls.length = 0;
  await ui.llmLogShow("99");
  check("запись устарела: уведомление и список перечитан",
    toasts.length === 1 && toasts[0][1] === "err" && calls.some((c) => c[0] === "GET" && c[1] === "/api/llm/log"), [toasts, calls.map((c) => c.slice(0, 2))]);
  api.answer = () => ({ ok: true });
  calls.length = 0;
  toasts.length = 0;
  await ui.llmLogClear();
  check("очистка: DELETE, список пуст, уведомление",
    JSON.stringify(calls.map((c) => c.slice(0, 2))) === JSON.stringify([["DELETE", "/api/llm/log"]]) && list.children.length === 0
    && toasts[0] && toasts[0][0] === "Журнал запросов очищен" && toasts[0][1] === "ok", [calls.map((c) => c.slice(0, 2)), toasts]);

  // ---------- настройки и разметка ----------
  const open = cut("  async openSettings() {");
  check("настройки: галочка читается с сервера; включённый журнал подгружается при открытии",
    open.includes('$("#set-llm-log").checked = !!s.llm_log') && open.includes("if (s.llm_log) this.llmLogRefresh()"));
  check("настройки: галочка уходит и с кнопкой «Сохранить» — с прочими флагами",
    cut("  async saveSettings() {").includes('llm_log: $("#set-llm-log").checked'));
  const methods = ["  _llmLogMeta(e) {", "  _renderLlmLog(r) {", "  async llmLogRefresh() {", "  _llmLogText(e) {", "  async llmLogShow(id) {", "  async llmLogClear() {"].map(cut).join("");
  check("безопасность: промпты и ответы попадают только в textContent, без innerHTML", !/innerHTML/.test(methods));
  const at = html.indexOf('<h3 class="section-title">Журнал запросов</h3>');
  const block = html.slice(at, html.indexOf('<h3 class="section-title">Модели движка (локальные)</h3>', at));
  check("разметка: журнал — следом за статистикой веток, перед моделями движка",
    at > html.indexOf('<h3 class="section-title">Статистика веток</h3>') && at > 0 && block.length > 0);
  check("разметка: галочка, две кнопки, строка состояния, список и окно просмотра",
    block.includes('type="checkbox" id="set-llm-log"') && block.includes('data-onclick="llmLogRefresh"')
    && block.includes('data-onclick="llmLogClear"') && block.includes('id="llmlog-out"') && block.includes('<div id="llmlog-list"></div>')
    && /<pre id="llmlog-view" class="llmlog-view" hidden><\/pre>/.test(block));
  check("разметка: подсказка честна — только память сервера, гости в сети видят, снятая галочка очищает",
    block.includes("только в памяти сервера") && block.includes("гости") && block.includes("очищает"));
  check("стили: классы строки и окна просмотра есть в стилях", /\.llmlog-row\s*\{/.test(css) && /\.llmlog-view\s*\{/.test(css));

  console.log(fails ? "\nПРОВАЛОВ: " + fails : "\nВсе проверки пройдены");
  process.exit(fails ? 1 : 0);
})().catch((e) => { console.error("тест упал:", e); process.exit(2); });
