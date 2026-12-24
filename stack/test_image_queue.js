// Очередь картинок на клиенте: порядок рисунков решает сервер, поэтому ручная
// картинка не отсеивается из-за идущего авто-арта или портрета НПС; своя ручная
// заявка — одна; индикатор показывает, что рисует и кто ждёт, ждущее можно снять.
// Проверяются решения app.js: genImage и блок «очередь картинок».
// Запуск: node stack/test_image_queue.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "..", "app", "static", "app.js"), "utf8");
const start = src.indexOf("  async genImage(mode, promptText, silent) {");
const end = src.indexOf("  renderGallery() {");
if (start < 0 || end < 0 || end <= start) { console.error("не найден блок genImage … очередь картинок"); process.exit(2); }
const block = src.slice(start, end).trim().replace(/,$/, "");

// ---- минимальная среда: фейковый API, DOM из трёх полей, планируемые таймеры ----
const calls = [];                  // [method, url, body] — что клиент отправил
let respond = () => Promise.resolve({});   // чем сервер отвечает
const pending = [];                // отложенные ответы POST /image
const timers = [];                 // [{fn, delay}] — что запланировано и не снято
const htmls = [];                  // каждый innerHTML — чтобы убедиться: разметки с чужим текстом нет
class El {
  constructor(tag) { this.tagName = String(tag).toUpperCase(); this.children = []; this.dataset = {}; this.attrs = {}; this.hidden = false; this._html = ""; this.className = ""; this.textContent = ""; }
  set innerHTML(v) { this._html = v; htmls.push(v); this.children = []; }
  get innerHTML() { return this._html; }
  appendChild(c) { this.children.push(c); return c; }
  setAttribute(k, v) { this.attrs[k] = v; }
}
const queueBox = new El("div");
const ctx = {
  api: { req: async (method, url, body) => { calls.push([method, url, body]); return respond(method, url, body); } },
  $: (sel) => (sel === "#img-queue" ? queueBox : null),
  document: { createElement: (tag) => new El(tag) },
  ic: (name, size) => `<svg data-ic="${name}" data-size="${size}"></svg>`,
  setTimeout: (fn, delay) => { const t = { fn, delay }; timers.push(t); return t; },
  clearTimeout: (t) => { const i = timers.indexOf(t); if (i >= 0) timers.splice(i, 1); },
};
vm.createContext(ctx);
const ui = vm.runInContext("({" + block + "})", ctx);

let fails = 0;
const check = (name, got, want) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) fails++;
  console.log((ok ? "  ok  " : " FAIL ") + name + (ok ? "" : "\n        Got:  " + JSON.stringify(got) + "\n        Want: " + JSON.stringify(want)));
};

// «this» клиента: партия g1, счётчики очереди пустые, настоящие методы блока
const mk = (over = {}) => Object.assign({
  game: { id: "g1", images: [] },
  _imgqJob: null, _imgqAuto: 0, _imgqTimer: null, _imgqGen: 0,
  toasts: [],
  toast(text, kind) { this.toasts.push([kind, text]); },
  _achvToasts() {}, renderGallery() {}, renderSheet() {}, updateVN() {},
  openLightbox(srcUrl) { this.lightbox = srcUrl; },
  lightbox: "",
  dialog: async () => "",
}, over, ui);
const httpError = (status, message) => Object.assign(new Error(message), { status });
const holdPost = (method) => (method === "POST" ? new Promise((res) => pending.push(res)) : Promise.resolve({ active: null, waiting: [] }));
const META = { file: "f1.png", prompt: "a lantern", mode: "scene", origin: "local", ts: "1", achievements: [] };

// сценарии асинхронные (await) — выполняем сразу же. Сторож: зависший сценарий
// не дождётся ответа, петля опустеет и Node выйдет с кодом 0 — как зелёный набор
const watchdog = setTimeout(() => { console.error("тест завис: сценарий не дошёл до конца"); process.exit(3); }, 10000);
(async () => {

// 0) настоящий api.req: genImage различает «снято с очереди» по коду ошибки —
// он обязан ехать вместе с текстом сервера
{
  const a = src.indexOf("const api = {");
  const b = src.indexOf("\n};", a);
  if (a < 0 || b < 0) { console.error("не найден блок api"); process.exit(2); }
  const net = { fetch: async () => ({ ok: false, status: 409, json: async () => ({ detail: "задание отменено — картинка снята из очереди" }) }),
    readableError: (status, detail) => detail };
  vm.createContext(net);
  const real = vm.runInContext("(" + src.slice(a + "const api = ".length, b + 2) + ")", net);
  let err = null;
  try { await real.req("DELETE", "/x"); } catch (e) { err = e; }
  check("api.req: у ошибки — код ответа и текст сервера", [err && err.status, err && err.message],
    [409, "задание отменено — картинка снята из очереди"]);
}

// 1) ручная картинка: заявка с id; вторая ручная не шлётся, авто-арт — идёт
let me = mk();
respond = holdPost;
const p1 = me.genImage("scene", null, false);
check("ручная: адрес заявки", calls[0].slice(0, 2), ["POST", "/api/games/g1/image"]);
check("ручная: mode/prompt, auto=false, свой id задания",
  [calls[0][2].mode, calls[0][2].prompt, calls[0][2].auto, /^c[a-z0-9]{8,}$/.test(calls[0][2].job_id)], ["scene", "", false, true]);
check("ручная: «Рисую иллюстрацию…» и индикатор разбужен", [me.toasts, timers.map((t) => t.delay)], [[["info", "Рисую иллюстрацию…"]], [150]]);
await me.genImage("portrait", null, false);
check("ручная: вторая ручная заявка не шлётся, а объясняется",
  [calls.length, me.toasts[1]], [1, ["info", "Ваша картинка уже в очереди — дождитесь или снимите её"]]);
const p3 = me.genImage("scene", null, true);
check("авто-арт не отсеивается из-за ручной заявки (порядок решит сервер)", [calls.length, calls[1][2].auto], [2, true]);
pending[0](META); await p1;
check("ручная: картинка в партии, открыта в лайтбоксе, служебное поле убрано",
  [me.game.images.length, me.lightbox, "achievements" in me.game.images[0]], [1, "/images/g1/f1.png", false]);
check("ручная: после ответа можно рисовать снова", me._imgqJob, null);
pending[1](META); await p3;
check("авто-арт: дорисовался в свою очередь, лайтбокс не открывает", [me.game.images.length, me.lightbox, me.toasts.length], [2, "/images/g1/f1.png", 2]);

// 2) снятие с очереди: сервер отвечает 409 «задание отменено»
me = mk();
respond = () => Promise.reject(httpError(409, "задание отменено — картинка снята из очереди"));
await me.genImage("scene", null, false);
check("снятие: ручная — спокойное уведомление, без ошибки",
  [me.toasts.filter((t) => t[0] !== "info"), me.toasts.at(-1)], [[], ["info", "Рисование отменено"]]);
me = mk();
await me.genImage("scene", null, true);
check("снятие: авто-арт, заменённый новым ходом, — молча и заявка освобождена", [me.toasts, me._imgqAuto], [[], 0]);

// 3) сбой рисунка
me = mk();
respond = () => Promise.reject(httpError(502, "ни одна ветка не нарисовала"));
await me.genImage("scene", null, false);
check("сбой: причина объяснена, заявка освобождена", [me.toasts.at(-1), me._imgqJob], [["err", "Не получилось: ни одна ветка не нарисовала"], null]);
me = mk();
await me.genImage("scene", null, true);
check("сбой авто-арта: ошибка тоже видна (не молча)", me.toasts.at(-1)[0], "err");

// 4) партию закрыли/сменили за время рисунка: результат не подмешивается в другую
me = mk();
respond = holdPost;
pending.length = 0;
const p4 = me.genImage("scene", null, false);
me.game = { id: "g2", images: [] };
pending[0](META); await p4;
check("сменилась партия за время рисунка: картинка не подмешана, лайтбокс не открыт", [me.game.images.length, me.lightbox], [0, ""]);

// 5) свой промпт
me = mk({ dialog: async () => "  древний лес " });
respond = () => Promise.resolve(META);
await me.genImageCustom();
check("свой промпт: уходит в заявке обрезанным", [calls.at(-1)[2].mode, calls.at(-1)[2].prompt], ["custom", "древний лес"]);
calls.length = 0;
me = mk({ dialog: async () => "" });
await me.genImageCustom();
check("свой промпт: пустой диалог — заявки нет", calls.length, 0);

// 6) подписи и период опроса
const snap = {
  active: { id: "j0", kind: "npc", game_id: "g1", label: "портрет НПС: Лариса", elapsed: 75 },
  waiting: [
    { id: "job11111111", kind: "manual", game_id: "g1", label: "иллюстрация сцены" },
    { id: "job22222222", kind: "auto", game_id: "zzzzzzzzzzzz", label: "авто-арт: иллюстрация сцены" },
    { id: "h3333333333", kind: "health", game_id: "", label: "проверка художника" },
  ],
};
check("подпись: своя партия — без пометки", ui._imgqLabel.call(mk(), snap.waiting[0]), "иллюстрация сцены");
check("подпись: чужая партия — с пометкой", ui._imgqLabel.call(mk(), snap.waiting[1]), "(другая партия) авто-арт: иллюстрация сцены");
check("подпись: без подписи — «картинка»", ui._imgqLabel.call(mk(), { game_id: "" }), "картинка");
check("опрос: живая очередь — каждые 1,5 с", ui._imgqDelay.call(mk(), snap), 1500);
check("опрос: пустая, но своя заявка в полёте — 1,5 с", ui._imgqDelay.call(mk({ _imgqAuto: 1 }), { active: null, waiting: [] }), 1500);
check("опрос: пустая — 6 с", ui._imgqDelay.call(mk(), { active: null, waiting: [] }), 6000);
check("опрос: сервер не ответил — 6 с, цепочка не рвётся", ui._imgqDelay.call(mk(), null), 6000);

// 7) индикатор
htmls.length = 0;
me = mk();
ui._imgqRender.call(me, null);
check("индикатор: нет ответа — скрыт", [queueBox.hidden, queueBox.children.length], [true, 0]);
ui._imgqRender.call(me, { active: null, waiting: [] });
check("индикатор: пустая очередь — скрыт", queueBox.hidden, true);
ui._imgqRender.call(me, snap);
const rows = queueBox.children.map((c) => c.textContent);
check("индикатор: что рисует (со временем) и сколько ждёт", [queueBox.hidden, rows.slice(0, 2)],
  [false, ["рисует: портрет НПС: Лариса · 1:15", "в очереди: 3"]]);
check("индикатор: ждущие по порядку очереди", rows.slice(2),
  ["1. иллюстрация сцены", "2. (другая партия) авто-арт: иллюстрация сцены", "3. проверка художника"]);
const btns = queueBox.children.slice(2).map((r) => r.children.filter((c) => c.tagName === "BUTTON"));
check("снять можно только задание своей партии", btns.map((b) => b.length), [1, 0, 0]);
check("кнопка «снять»: обработчик и id задания", [btns[0][0].dataset.onclick, btns[0][0].dataset.arg], ["imgqCancel", "job11111111"]);
check("индикатор: имена НПС и подписи идут текстом, в разметку попадает только иконка",
  htmls.filter((h) => h && !h.startsWith("<svg")).length, 0);

// 8) отмена ждущего
calls.length = 0; timers.length = 0;
me = mk();
respond = (method, url) => (method === "DELETE" ? Promise.resolve({ ok: true, id: "job11111111" }) : Promise.resolve({ active: null, waiting: [] }));
await ui.imgqCancel.call(me, "job11111111");
check("отмена: DELETE /api/images/queue/<id>, уведомление, индикатор разбужен",
  [calls[0].slice(0, 2), me.toasts, timers.map((t) => t.delay)], [["DELETE", "/api/images/queue/job11111111"], [["info", "Картинка снята с очереди"]], [150]]);
me = mk();
respond = (method) => (method === "DELETE" ? Promise.reject(httpError(409, "эта картинка уже рисует — движок не умеет прерывать рисунок")) : Promise.resolve({}));
await ui.imgqCancel.call(me, "job22222222");
check("отмена: картинка уже рисует — слова сервера спокойным уведомлением", me.toasts, [["info", "эта картинка уже рисует — движок не умеет прерывать рисунок"]]);

// 9) цепочка опроса: одно расписание на цепочку; остановка останавливает
let pollRes = null;
respond = (method, url) => (url === "/api/images/queue" ? new Promise((res) => { pollRes = res; }) : Promise.resolve({}));
me = mk();
me._imgqStop();                     // старт с чистого листа
timers.length = 0;
me._imgqWake();
check("старт: первый опрос — сразу", timers.map((t) => t.delay), [150]);
me._imgqStop();
check("остановка: расписание снято", timers.length, 0);
let tick = me._imgqTick();
check("опрос в полёте: ничего не запланировано", [calls.at(-1)[0], calls.at(-1)[1], timers.length], ["GET", "/api/images/queue", 0]);
me._imgqStop();
pollRes(snap); await tick;
check("остановка во время опроса: цепочка не перезапускается", timers.length, 0);
tick = me._imgqTick();
pollRes(snap); await tick;
check("опрос: живая очередь — следующий через 1,5 с", timers.map((t) => t.delay), [1500]);
tick = me._imgqTick();
me._imgqWake();                     // побудка на фоне опроса в полёте
pollRes({ active: null, waiting: [] }); await tick;
check("побудка во время опроса не удваивает цепочку", timers.map((t) => t.delay), [6000]);
me._imgqStop();
timers.length = 0;
tick = me._imgqTick();
me.game = null;
pollRes(snap); await tick;
check("вышли из партии: цепочка останавливается", timers.length, 0);

console.log(`\nОчередь картинок на клиенте: ${fails ? "провалов " + fails : "всё в порядке"}`);
clearTimeout(watchdog);
process.exit(fails ? 1 : 0);
})();
