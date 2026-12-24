// Архив партии на клиенте (сцена 4, пункт 2): кнопка «Архив партии (.zip)» в меню партии
// скачивает ZIP, кнопка «Импорт архива» в лобби выбирает файл и отправляет его телом
// запроса; после импорта список партий перерисовывается. Серверная часть —
// stack/test_archive.py. Запуск: node stack/test_archive.js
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

function cut(signature) {
  const start = src.indexOf(signature);
  const end = src.indexOf("\n  },", start);
  if (start < 0 || end < 0) { console.error("не найден метод " + signature.trim()); process.exit(2); }
  return src.slice(start, end + 4);
}

const clicks = [];
const makeEl = () => {
  const el = { files: null, value: "", hidden: false };
  el.click = () => clicks.push(el);
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl());
const opened = [];
const calls = [];
const toasts = [];
const redraws = [];
let reply = null;
const fetch = async (url, opt) => { calls.push([url, opt]); return reply(url, opt); };
const methods = ["  exportArchive() {", "  importArchive() {", "  async importArchiveFile() {"];
const ui = vm.runInContext("({" + methods.map(cut).join(",\n") + ",\n  toast(text, kind) { __toast(text, kind); }})",
  vm.createContext({ $, window: { open: (url, how) => opened.push([url, how]) }, fetch,
    readableError: (status, detail) => detail || ("ошибка " + status), __toast: (text, kind) => toasts.push([text, kind]) }));
ui.renderGameList = async () => { redraws.push(1); };
const reset = (files) => {
  clicks.length = 0; opened.length = 0; calls.length = 0; toasts.length = 0; redraws.length = 0; reply = null;
  ui.game = { id: "game11111111" };
  $("#archive-file").files = files === undefined ? null : files;
  $("#archive-file").value = files === undefined ? "" : "C:\\fakepath\\a.zip";
};
const FILE = { name: "skazitel-party-20261224.zip", size: 4096 };
const OK = (extra = {}) => ({ ok: true, status: 200, json: async () => ({ id: "abc123def456", title: "Тихая гавань", imported: { images: 3, missing: 0 }, ...extra }) });

(async () => {
  reset();
  ui.exportArchive();
  check("меню партии: архив скачивается ссылкой на экспорт партии",
    opened.length === 1 && opened[0][0] === "/api/games/game11111111/export/archive" && opened[0][1] === "_blank", opened);

  reset();
  ui.importArchive();
  check("лобби: кнопка открывает выбор файла — тот же скрытый input", clicks.length === 1 && clicks[0] === $("#archive-file"), clicks.length);

  reset([FILE]);
  reply = () => OK();
  await ui.importArchiveFile();
  check("импорт: файл уходит телом запроса без обёртки, тип — ZIP",
    calls.length === 1 && calls[0][0] === "/api/import/archive" && calls[0][1].method === "POST" && calls[0][1].body === FILE &&
    JSON.stringify(calls[0][1].headers) === JSON.stringify({ "Content-Type": "application/zip" }), calls);
  check("импорт: тот же файл можно выбрать снова — выбор сброшен", $("#archive-file").value === "", $("#archive-file").value);
  check("импорт: список партий перерисован, игроку — название и число картинок",
    redraws.length === 1 && toasts.length === 1 && toasts[0][1] === "ok" && toasts[0][0] === "Партия «Тихая гавань» импортирована: картинок 3", [redraws.length, toasts]);

  reset([FILE]);
  reply = () => OK({ imported: { images: 1, missing: 2 } });
  await ui.importArchiveFile();
  check("импорт с пропажами: сказано, скольких картинок в архиве не нашлось",
    toasts.length === 1 && /картинок 1/.test(toasts[0][0]) && /2/.test(toasts[0][0]) && toasts[0][1] === "ok", toasts);

  reset([FILE]);
  reply = () => OK({ imported: { images: 0, missing: 0 }, campaign_detached: true });
  await ui.importArchiveFile();
  check("импорт партии из кампании: сказано, что кампания остаётся дома — партия самостоятельная",
    toasts.length === 1 && toasts[0][1] === "ok" && /кампания остаётся дома — партия самостоятельная/.test(toasts[0][0]), toasts);

  reset([FILE]);
  reply = () => ({ ok: false, status: 400, json: async () => ({ detail: "это не архив Сказителя" }) });
  await ui.importArchiveFile();
  check("импорт отклонён сервером: причина — игроку, список не тронут",
    toasts.length === 1 && toasts[0][1] === "err" && toasts[0][0] === "Импорт не прошёл: это не архив Сказителя" && redraws.length === 0, [toasts, redraws.length]);

  reset([FILE]);
  reply = () => ({ ok: false, status: 413, json: async () => { throw new SyntaxError("Unexpected token <"); } });
  await ui.importArchiveFile();
  check("импорт отклонён с телом не-JSON (страница ошибки прокси): ошибка всё равно показана",
    toasts.length === 1 && toasts[0][1] === "err" && /ошибка 413/.test(toasts[0][0]), toasts);

  reset([FILE]);
  reply = () => { throw new Error("Failed to fetch"); };
  await ui.importArchiveFile();
  check("сбой сети — уведомление, не исключение", toasts.length === 1 && toasts[0][1] === "err" && /Failed to fetch/.test(toasts[0][0]), toasts);

  reset([]);
  await ui.importArchiveFile();
  check("файл не выбран — запроса нет", calls.length === 0 && toasts.length === 0 && redraws.length === 0, [calls.length, toasts.length]);

  reset([FILE]);
  reply = () => OK({ imported: undefined });
  await ui.importArchiveFile();
  check("ответ без сведений о картинках не роняет уведомление", toasts.length === 1 && toasts[0][1] === "ok" && redraws.length === 1, toasts);

  const lobby = html.slice(html.indexOf('class="menu-actions"'), html.indexOf('id="menu-version"'));
  const menu = html.slice(html.indexOf('data-onclick="exportStory"'), html.indexOf('id="btn-finish"'));
  check("разметка: в лобби кнопка «Импорт архива» и скрытый выбор ZIP-файла",
    /<button data-onclick="importArchive">[^<]*(<span[^>]*><\/span>)?Импорт архива<\/button>/.test(lobby) &&
    /<input type="file" id="archive-file" accept="\.zip,application\/zip" hidden data-onchange="importArchiveFile">/.test(lobby), lobby.replace(/\s+/g, " ").slice(0, 500));
  check("разметка: в меню партии кнопка «Архив партии (.zip)»",
    /<button data-onclick="exportArchive">[^<]*(<span[^>]*><\/span>)?Архив партии \(\.zip\)<\/button>/.test(menu), menu.replace(/\s+/g, " ").slice(0, 500));

  console.log(fails ? `\nАрхив на клиенте: FAIL ${fails}` : "\nАрхив на клиенте: все проверки пройдены");
  process.exit(fails ? 1 : 0);
})();
