// Мультиплеер на клиенте: наблюдатель и «ваш ход» (сцена 4, пункт 6). Наблюдатель входит
// отдельной кнопкой — без создания героя, с закрытым полем ввода и подписью «наблюдатель» в
// составе. «Ваш ход»: строка состояния и заголовок вкладки «(!) Ваш ход — …» (пока вкладка в
// фоне), одно уведомление системы на раунд — с разрешения браузера (кнопка в панели «Игроки»);
// после обрыва связи рассказ, закончившийся без нас, догоняется по приветствию потока.
// Серверная часть — stack/test_mp_watch.py. Запуск: node stack/test_mp_watch.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..");
const src = fs.readFileSync(path.join(root, "app", "static", "app.js"), "utf8");
const html = fs.readFileSync(path.join(root, "app", "static", "index.html"), "utf8");
const css = fs.readFileSync(path.join(root, "app", "static", "style.css"), "utf8");
const iconsSrc = fs.readFileSync(path.join(root, "app", "static", "icons.js"), "utf8");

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

// мини-DOM
const makeEl = (tag) => {
  const el = { tag, className: "", children: [], hidden: false, disabled: false, title: "", value: "", placeholder: "", _text: "", _classes: new Set() };
  Object.defineProperty(el, "textContent", { get: () => el._text, set: (v) => { el._text = String(v); } });
  Object.defineProperty(el, "innerHTML", { get: () => el._text, set: (v) => { el._text = String(v); } });
  const sync = () => { el.className = [...el._classes].join(" "); };
  el.classList = {
    add: (c) => { el._classes.add(c); sync(); },
    remove: (c) => { el._classes.delete(c); sync(); },
    contains: (c) => el._classes.has(c),
    toggle: (c, on) => { if (on) el._classes.add(c); else el._classes.delete(c); sync(); },
  };
  el.appendChild = (c) => { el.children.push(c); return c; };
  el.remove = () => {};
  el.focus = () => {};
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl("div"));

const calls = [];      // запросы к API: [method, url, body]
let answer = null;     // (method, url, body) => ответ; бросает {status, message} — как api.req
const api = { req: async (method, url, body) => { calls.push([method, url, body]); return answer(method, url, body); } };
const toasts = [];
const rerenders = [];
const ls = [];
const document = { title: "Сказитель", hidden: false, createElement: makeEl };

// уведомления системы: количество, разрешение, ответы на запрос разрешения
const notifications = [];
let perm = "default", askAnswer = "granted", asks = 0;
class FakeNotification {
  constructor(title, opt) { notifications.push({ title, body: opt.body, tag: opt.tag }); }
  static requestPermission() { asks += 1; perm = askAnswer; return Promise.resolve(perm); }
}
Object.defineProperty(FakeNotification, "permission", { get: () => perm });

const sandbox = {
  $, api, document, LS: { set: (k, v) => ls.push([k, v]) }, nextFrame: (fn) => fn(), clearTimeout: () => {},
  $$: () => [], fitAction: () => {}, ic: (name) => `<i data-ic="${name}"></i>`, MODE_META: { classic: { icon: "swords", name: "Классика" } },
  PHASE_FLAVOR: { memory: ["листает летопись…"] }, location: { href: "" },
  __toast: (text, kind) => toasts.push([text, kind]), Notification: FakeNotification,
};
sandbox.window = sandbox;

const methods = ["  async showJoin(token) {", "  async doJoin(watch) {", "  async openGame(id) {", "  _rosterFromGame() {",
  "  _mpRenderRoster() {", "  _mpWait() {", "  _mpMyTurn() {", "  _mpSyncTurn() {", "  _mpTitle() {", "  _mpTurnPing() {",
  "  _mpEvent(event, p) {", "  _mpStop() {", "  async _mpFinish() {", "  _mpSetup() {", "  async sendAction(text) {",
  "  async mpSubmitAction(text) {", "  async mpLeave() {", "  async mpNotifyAsk() {", "  _mpNotifyLabel() {", "  mpVisibility() {", "  setBusy(on) {"];
const ui = vm.runInContext("({" + methods.map(cut).join(",\n") + ",\n  toast(text, kind) { __toast(text, kind); }})", vm.createContext(sandbox));
const realSetBusy = ui.setBusy;      // поток и развязка зовут заглушку; кнопки «Отправить» проверяем на настоящей
ui._canContinue = () => false;
ui.show = () => {};
ui.esc = (s) => String(s);
ui._mpCredsFor = () => null;
const realOpenGame = ui.openGame;      // reset() подменяет openGame — в тестах открытия возвращаем настоящий
ui._mpSelf = () => (ui.game?.mp?.players || []).find((p) => p.player_id === ui.mp?.player_id) || null;
ui._mpIsGuest = () => !!(ui.game?.mp && ui.mp && ui._mpSelf() && !ui._mpSelf().is_host);
for (const n of ["rebuildChat", "renderChoices", "renderChronicle", "pinToBottom", "updateVN", "_achvToasts", "scrollChat",
  "setBusy", "showDiceWidget", "updateCtx", "renderSheet", "renderLore", "fitAction"]) ui[n] = () => rerenders.push(n);
let dialogText = "";
ui.dialog = async (opt) => { dialogText = opt.text; return false; };

const GID = "game11111111";
// партия: ведущий (p1), гость с героем (p2: имя игрока «Лена», герой «Яса»), наблюдатель (p3)
function game() {
  return { id: GID, title: "Таверна", master_mode: "ai", character: { name: "Вед" }, messages: [],
    mp: { round: 3, pending: [], invite_token: "tok",
      players: [{ player_id: "p1", name: "Вед", is_host: true, hero: null },
        { player_id: "p2", name: "Лена", is_host: false, hero: { name: "Яса" } },
        { player_id: "p3", name: "Зритель", is_host: false, hero: null, spectator: true }] } };
}
const ROSTER = [{ player_id: "p1", name: "Вед", is_host: true, hero: "Вед", ready: false, connected: null },
  { player_id: "p2", name: "Лена", is_host: false, hero: "Яса", ready: false, connected: null },
  { player_id: "p3", name: "Зритель", is_host: false, spectator: true, hero: "", ready: false, connected: null }];
const tick = () => new Promise((r) => setTimeout(r, 0));
const opened = [];
const reset = () => {
  for (const k of Object.keys(nodes)) delete nodes[k];
  calls.length = 0; toasts.length = 0; rerenders.length = 0; ls.length = 0; opened.length = 0;
  notifications.length = 0; asks = 0; perm = "default"; askAnswer = "granted"; dialogText = "";
  sandbox.Notification = FakeNotification;
  document.title = "Сказитель"; document.hidden = false;
  ui.game = null; ui.mp = null; ui.pendingMp = null; ui.busy = false; ui._joinToken = "tok"; ui._joinInfo = { players: 1, max_players: 5 };
  ui._mpRoster = null; ui._mpLive = false; ui._mpTurnOn = false; ui._mpBaseTitle = ""; ui._mpPinged = ""; ui._mpNarrating = false; ui._mpDoneAt = 0;
  ui.openGame = (...a) => opened.push(["open", ...a]);
  ui.openCharScreen = (...a) => opened.push(["char", ...a]);
  ui.startGame = () => opened.push(["start"]);
  ui._mpConnect = () => opened.push(["connect"]);
  answer = null;
};
// наш ход при заданных creds и правках блока mp партии
const myTurn = (me, patch = {}, live = false) => {
  reset(); ui.game = game(); Object.assign(ui.game.mp, patch); ui.mp = me; ui._mpLive = live;
  return ui._mpMyTurn();
};

(async () => {
  // ---------- разметка ----------
  check("на экране входа есть кнопка наблюдателя — тот же вход с аргументом",
    /<button id="btn-watch"[^>]*data-onclick="doJoin" data-arg="watch"/.test(html) && /Войти наблюдателем/.test(html), null);
  check("в панели «Игроки» — кнопка уведомлений о ходе",
    /<button id="btn-mp-notify"[^>]*data-onclick="mpNotifyAsk"/.test(html) && /Уведомлять о моём ходе/.test(html), null);
  check("иконка колокольчика есть в наборе и стоит на кнопке", /\bbell:\s*['"]<path/.test(iconsSrc) && /data-ic="bell"/.test(html), null);
  check("уход со вкладки и возврат обновляют пометку «ваш ход»",
    /document\.addEventListener\("visibilitychange",\s*\(\)\s*=>\s*ui\.mpVisibility\(\)\)/.test(src), null);
  check("стили: строка «ваш ход» и бейдж наблюдателя", /\.mpwait\.turn\b/.test(css) && /\.ai-badge\.watch\b/.test(css), null);
  check("признаки «ваш ход» объявлены в состоянии интерфейса",
    /^\s+_mpTurnOn: false,/m.test(src) && /^\s+_mpLive: false,/m.test(src) && /^\s+_mpPinged: ""/m.test(src), null);

  // ---------- экран входа ----------
  reset();
  answer = () => ({ game_id: GID, title: "Таверна", setting: "Мгла", mode: "classic", players: 2, max_players: 5, spectators: 0 });
  await ui.showJoin("tok");
  check("есть места: обе кнопки доступны, строка про наблюдателей не выводится",
    $("#btn-join").disabled === false && $("#btn-watch").disabled === false &&
    !/наблюдател/.test($("#join-info").innerHTML) && /игроков: 2 из 5/.test($("#join-info").innerHTML),
    [$("#btn-join").disabled, $("#btn-watch").disabled, $("#join-info").innerHTML]);
  answer = () => ({ game_id: GID, title: "Таверна", setting: "Мгла", mode: "classic", players: 5, max_players: 5, spectators: 2 });
  await ui.showJoin("tok");
  check("игровых мест не осталось: «Занять место» закрыта, наблюдателем войти можно",
    $("#btn-join").disabled === true && $("#btn-watch").disabled === false && /наблюдателем/.test($("#join-sub").textContent) &&
    /наблюдателей: 2/.test($("#join-info").innerHTML),
    [$("#btn-join").disabled, $("#btn-watch").disabled, $("#join-sub").textContent, $("#join-info").innerHTML]);
  answer = () => { throw new Error("приглашение недействительно"); };
  await ui.showJoin("tok");
  check("приглашение недействительно: закрыты обе кнопки", $("#btn-join").disabled === true && $("#btn-watch").disabled === true);

  // ---------- вход ----------
  reset();
  $("#join-name").value = "  Зритель ";
  answer = (method, url, body) => ({ game_id: GID, character: { name: "Вед" }, player: { player_id: "p9", secret: "s9", name: "Зритель", spectator: body.spectator === true } });
  await ui.doJoin("watch");
  check("вход наблюдателем: запрос с пометкой, без создания героя — сразу в партию",
    calls.length === 1 && calls[0][2].spectator === true && calls[0][2].name === "Зритель" &&
    opened.length === 1 && opened[0].join() === ["open", GID].join() && ui.pendingMp === null, [calls, opened]);
  check("креды наблюдателя сохранены в хранилище и в состоянии, партия запомнена",
    ui.mp.spectator === true && ls.some(([k, v]) => k === `sf_mp_${GID}` && JSON.parse(v).spectator === true) &&
    ls.some(([k, v]) => k === "sf_last_game" && v === GID), [ui.mp, ls]);
  reset();
  $("#join-name").value = "Лена";
  answer = (method, url, body) => ({ game_id: GID, character: { name: "Вед" }, player: { player_id: "p9", secret: "s9", name: "Лена", spectator: body?.spectator === true } });
  await ui.doJoin();
  check("вход игроком: как раньше — запрос без пометки, затем создание героя",
    calls[0][2].spectator === false && opened.length === 1 && opened[0][0] === "char" && opened[0][2] === true &&
    ui.pendingMp?.secret === "s9" && calls[1][0] === "GET", [calls, opened]);
  reset();
  answer = () => { throw Object.assign(new Error("в партии нет свободных мест"), { status: 409 }); };
  await ui.doJoin("watch");
  check("отказ сервера: причина показана, в партию не вошли", toasts.length === 1 && toasts[0][1] === "err" && opened.length === 0, toasts);

  // ---------- открытие партии ----------
  reset();
  ui.openGame = realOpenGame;
  const g = game();
  ui._mpCredsFor = () => ({ player_id: "p3", secret: "s3", spectator: true });
  answer = () => g;
  await ui.openGame(GID);
  check("наблюдатель после F5 попадает в партию, а не в создание героя",
    opened.length === 1 && opened[0][0] === "start" && ui.pendingMp === null && ui.mp.spectator === true, opened);
  reset();
  ui.openGame = realOpenGame;
  g.mp.players[1].hero = null;
  ui._mpCredsFor = () => ({ player_id: "p2", secret: "s2" });
  answer = () => g;
  await ui.openGame(GID);
  check("гость без героя по-прежнему возвращается к созданию героя",
    opened.length === 1 && opened[0][0] === "char" && ui.pendingMp?.secret === "s2", opened);

  // ---------- состав ----------
  reset();
  ui.game = game();
  const roster = ui._rosterFromGame();
  check("состав из сейва несёт пометку наблюдателя, без героя и не «готов»",
    roster.map((p) => !!p.spectator).join() === "false,false,true" && roster[2].hero === "" && roster[2].ready === false, roster);
  ui.mp = { player_id: "p2", secret: "s2" };
  ui._mpRenderRoster();
  const rows = $("#mp-roster").children;
  check("в составе наблюдатель подписан «наблюдатель», «смотрит рассказ» и не стоит в очереди готовности",
    rows.length === 3 && /data-ic="eye"/.test(rows[2].innerHTML) && /наблюдатель/.test(rows[2].innerHTML) &&
    /смотрит рассказ/.test(rows[2].innerHTML) && !/data-ic="clock"/.test(rows[2].innerHTML) && !/герой не создан/.test(rows[2].innerHTML),
    rows[2] && rows[2].innerHTML);
  check("игроки в составе — как прежде: герой и отметка готовности",
    /Яса/.test(rows[1].innerHTML) && /data-ic="clock"/.test(rows[1].innerHTML) && !/наблюдатель/.test(rows[1].innerHTML), rows[1].innerHTML);

  // ---------- строка состояния ----------
  reset();
  ui.game = game();
  ui.mp = { player_id: "p3", secret: "s3", spectator: true };
  ui._mpWait();
  check("наблюдателю строка состояния говорит, что он смотрит, и не требует действия",
    /вы наблюдатель/.test($("#mp-wait").textContent) && !/напишите/.test($("#mp-wait").textContent) &&
    $("#mp-wait").classList.contains("turn") === false, $("#mp-wait").textContent);
  ui.mp = { player_id: "p2", secret: "s2" };
  ui._mpWait();
  check("игроку строка состояния называет его ход и не считает его самого «готовящимся»",
    /ваш ход/.test($("#mp-wait").textContent) && /ещё готовятся: Вед/.test($("#mp-wait").textContent) &&
    !/Лена/.test($("#mp-wait").textContent) && $("#mp-wait").classList.contains("turn") === true, $("#mp-wait").textContent);

  // ---------- чей ход ----------
  check("наш ход: игрок с героем, действие ещё не подано", myTurn({ player_id: "p2" }) === true);
  check("наш ход у ведущего — тоже", myTurn({ player_id: "p1" }) === true);
  check("не наш ход: наблюдатель", myTurn({ player_id: "p3", spectator: true }) === false);
  check("не наш ход: действие уже подано", myTurn({ player_id: "p2" }, { pending: [{ player_id: "p2", action: "иду" }] }) === false);
  check("не наш ход: мастер ведёт раунд", myTurn({ player_id: "p2" }, {}, true) === false);
  check("не наш ход: героя нет", myTurn({ player_id: "p2" }, { players: [game().mp.players[0], { player_id: "p2", name: "Лена", hero: null }] }) === false);
  check("не наш ход: нас нет в составе", myTurn({ player_id: "zz" }) === false);
  reset();
  check("не наш ход: одиночная партия", ui._mpMyTurn() === false);

  // ---------- заголовок вкладки и уведомление ----------
  reset();
  ui.game = game(); ui.mp = { player_id: "p2", secret: "s2" }; perm = "granted";
  ui._mpSyncTurn();
  check("вкладка открыта: ход наш, но заголовок и уведомления не дёргаются",
    ui._mpTurnOn === true && document.title === "Сказитель" && notifications.length === 0, [ui._mpTurnOn, document.title, notifications]);
  document.hidden = true;
  ui.mpVisibility();
  check("ушли со вкладки: заголовок «(!) Ваш ход» и одно уведомление",
    document.title === "(!) Ваш ход — Сказитель" && notifications.length === 1 && notifications[0].title === "Ваш ход" &&
    notifications[0].tag === `sf-mp-${GID}` && /Таверна/.test(notifications[0].body), [document.title, notifications]);
  ui._mpSyncTurn();
  ui.mpVisibility();
  check("в том же раунде уведомление не повторяется", notifications.length === 1, notifications.length);
  document.hidden = false;
  ui.mpVisibility();
  check("вернулись на вкладку: заголовок обычный, нового уведомления нет", document.title === "Сказитель" && notifications.length === 1);
  ui._mpEvent("roster", { roster: ROSTER.map((p) => ({ ...p, ready: p.player_id === "p2" })) });
  check("действие подано: ход закрыт", ui._mpTurnOn === false);
  ui._mpEvent("phase", { phase: "memory" });
  check("мастер ведёт раунд: ход не наш, строка состояния не требует действия",
    ui._mpLive === true && ui._mpTurnOn === false && !/напишите|ваш ход/.test($("#mp-wait").textContent) && /мастер/.test($("#mp-wait").textContent),
    $("#mp-wait").textContent);
  ui.game.mp.round = 4; ui.game.mp.pending = [];
  answer = () => ui.game;
  document.hidden = true;
  ui._mpEvent("done", { messages: 5 });
  await tick();
  check("рассказ закончился: новый раунд — снова «ваш ход», уведомление и заголовок",
    ui._mpLive === false && ui._mpTurnOn === true && notifications.length === 2 && document.title === "(!) Ваш ход — Сказитель" &&
    rerenders.includes("rebuildChat"), [ui._mpLive, ui._mpTurnOn, notifications.length, document.title]);

  // приветствие потока
  reset();
  ui.game = game(); ui.mp = { player_id: "p2" }; ui._mpTurnOn = false;
  ui._mpEvent("hello", { round: 3, narrating: true, roster: ROSTER });
  check("подключились во время рассказа: «мастер рассказывает», ход не наш, партию не перезагружаем",
    ui._mpLive === true && ui._mpNarrating === true && ui._mpTurnOn === false && /мастер рассказывает/.test($("#mp-wait").textContent) &&
    !rerenders.includes("rebuildChat"), [ui._mpLive, ui._mpNarrating, ui._mpTurnOn, $("#mp-wait").textContent]);
  ui.game.mp.round = 4;
  ui._mpEvent("hello", { round: 4, narrating: false, roster: ROSTER });
  await tick();
  check("связь рвалась, и рассказ закончился без нас: партия догнана, ход наш",
    ui._mpLive === false && ui._mpNarrating === false && rerenders.includes("rebuildChat") && ui._mpTurnOn === true,
    [ui._mpLive, ui._mpNarrating, rerenders, ui._mpTurnOn]);
  reset();
  ui.game = game(); ui.mp = { player_id: "p2" };
  ui._mpEvent("hello", { round: 3, narrating: false, roster: ROSTER });
  await tick();
  check("обычное подключение вне рассказа: без лишней перезагрузки, ход наш", !rerenders.includes("rebuildChat") && ui._mpTurnOn === true,
    [rerenders, ui._mpTurnOn]);
  reset();
  ui.game = game(); ui.mp = { player_id: "p2" }; ui._mpLive = true; ui._mpTurnOn = false;
  ui._mpEvent("error", { detail: "мастер молчит" });
  check("рассказ сорвался: ввод возвращён, ход снова наш", ui._mpLive === false && ui._mpTurnOn === true && toasts.some((t) => t[0] === "мастер молчит"),
    [ui._mpLive, ui._mpTurnOn]);
  reset();
  ui.game = game(); ui.mp = { player_id: "p2" }; document.hidden = true;
  ui._mpSyncTurn();
  ui._mpStop();
  check("выход из партии снимает пометку «ваш ход»", ui._mpTurnOn === false && ui._mpLive === false && document.title === "Сказитель",
    [ui._mpTurnOn, document.title]);

  // ---------- уведомления без разрешения и без поддержки ----------
  reset();
  ui.game = game(); ui.mp = { player_id: "p2" }; document.hidden = true;
  ui._mpSyncTurn();
  check("без разрешения браузера — только заголовок, без уведомления",
    document.title.startsWith("(!) Ваш ход") && notifications.length === 0, [document.title, notifications.length]);
  sandbox.Notification = undefined;
  reset();
  ui.game = game(); ui.mp = { player_id: "p2" }; document.hidden = true;
  ui._mpSyncTurn();
  check("браузер без уведомлений (незащищённый адрес в сети): заголовок работает, ошибки нет",
    document.title.startsWith("(!) Ваш ход"), document.title);

  // ---------- кнопка уведомлений ----------
  reset();
  await ui.mpNotifyAsk();
  check("разрешение запрошено, игроку сказано, что уведомим", asks === 1 && perm === "granted" && toasts.at(-1)[1] === "ok", [asks, perm, toasts]);
  perm = "denied";
  await ui.mpNotifyAsk();
  check("уведомления запрещены: повторно не спрашиваем, объясняем, где включить",
    asks === 1 && /настройк/.test(toasts.at(-1)[0]) && /заголовок/.test(toasts.at(-1)[0]), toasts.at(-1));
  sandbox.Notification = undefined;
  await ui.mpNotifyAsk();
  check("браузер без уведомлений: честно говорим, что останется заголовок вкладки", /заголовок/.test(toasts.at(-1)[0]), toasts.at(-1));
  reset();
  ui.game = game();
  perm = "granted";
  ui._mpNotifyLabel();
  const granted = $("#btn-mp-notify").innerHTML;
  perm = "denied";
  ui._mpNotifyLabel();
  const denied = $("#btn-mp-notify").innerHTML;
  perm = "default";
  ui._mpNotifyLabel();
  check("надпись кнопки следует за разрешением браузера",
    /включены/.test(granted) && /запрещены/.test(denied) && /Уведомлять о моём ходе/.test($("#btn-mp-notify").innerHTML), [granted, denied]);

  // ---------- панель мультиплеера ----------
  reset();
  ui.game = game();
  ui.mp = { player_id: "p3", secret: "s3", spectator: true };
  ui._mpSetup();
  check("наблюдателю: поле ввода закрыто и объяснено, уведомления скрыты, покинуть партию можно",
    $("#action").disabled === true && /наблюда/.test($("#action").placeholder) && $("#btn-mp-notify").hidden === true &&
    $("#btn-mp-leave").hidden === false && $("#btn-mp-start").hidden === true && $("#btn-menu").hidden === true &&
    $("#btn-mic").hidden === true, [$("#action").disabled, $("#action").placeholder, $("#btn-mp-notify").hidden]);
  realSetBusy.call(ui, false);
  check("наблюдателю «Отправить» закрыта даже после снятия занятости", $("#btn-send").disabled === true);
  realSetBusy.call(ui, true);
  realSetBusy.call(ui, false);
  check("…и остаётся закрытой", $("#btn-send").disabled === true);
  reset();
  ui.game = game();
  $("#action").placeholder = "Что делает ваш герой?";
  ui.mp = { player_id: "p2", secret: "s2" };
  ui._mpSetup();
  check("игроку: поле ввода открыто с прежней подсказкой, уведомления доступны",
    $("#action").disabled === false && $("#action").placeholder === "Что делает ваш герой?" && $("#btn-mp-notify").hidden === false &&
    $("#btn-mic").hidden === false, [$("#action").disabled, $("#action").placeholder]);
  realSetBusy.call(ui, false);
  check("игроку «Отправить» открыта, когда он свободен", $("#btn-send").disabled === false);
  realSetBusy.call(ui, true);
  check("…и закрыта, пока он занят", $("#btn-send").disabled === true);
  reset();
  ui.game = { id: "solo", character: { name: "Арина" } };
  $("#action").disabled = true;
  ui._mpSetup();
  $("#btn-mic").hidden = true;
  ui._mpSetup();
  check("одиночная партия: поле ввода открыто, микрофон возвращён, панель игроков скрыта",
    $("#action").disabled === false && $("#btn-mic").hidden === false && $("#mp-sec").hidden === true);

  // ---------- подали действие: «ваш ход» ушёл и не возвращается по устаревшей партии ----------
  reset();
  ui.game = game(); ui.mp = { player_id: "p2", secret: "s2" }; ui._mpRoster = null;
  ui._mpWait();
  check("до действия: ход наш", ui._mpTurnOn === true && /ваш ход/.test($("#mp-wait").textContent), $("#mp-wait").textContent);
  answer = () => ({ ok: true });
  await ui.mpSubmitAction("иду к реке");
  check("действие подано: ход больше не наш, строка состояния — «вы готовы — ждём»",
    ui._mpTurnOn === false && /вы готовы — ждём: Вед/.test($("#mp-wait").textContent) &&
    $("#mp-wait").classList.contains("turn") === false && calls.length === 1, [ui._mpTurnOn, $("#mp-wait").textContent]);
  ui._mpRoster = null;
  ui._mpWait();
  check("…и остаётся не нашим после перерисовки по локальной партии", ui._mpTurnOn === false && /вы готовы/.test($("#mp-wait").textContent),
    $("#mp-wait").textContent);
  reset();
  ui.game = game(); ui.mp = { player_id: "p2", secret: "s2" };
  ui._mpRoster = ROSTER.map((p) => ({ ...p, ready: p.player_id === "p1" }));   // поток знает: ведущий уже готов
  answer = () => ({ ok: true });
  await ui.mpSubmitAction("иду к реке");
  check("готовность соседей из потока не теряется: оба готовы — рассказ вот-вот начнётся",
    /раунд готов/.test($("#mp-wait").textContent) && (ui._mpRoster || []).filter((p) => p.ready).length === 2, $("#mp-wait").textContent);

  // ---------- наблюдатель не ходит ----------
  reset();
  ui.game = game();
  ui.mp = { player_id: "p3", secret: "s3", spectator: true };
  $("#action").value = "открываю дверь";
  await ui.sendAction();
  check("наблюдатель не отправляет действие: объяснение вместо запроса",
    calls.length === 0 && toasts.length === 1 && /Наблюдател/.test(toasts[0][0]) && $("#action").value === "открываю дверь", [calls, toasts]);
  await ui.mpSubmitAction("открываю дверь");
  check("mpSubmitAction для наблюдателя молчит и не зовёт сервер", calls.length === 0 && toasts.length === 1, [calls, toasts]);
  await ui.mpLeave();
  check("наблюдателю при выходе — свой текст, без «ваш герой»", /зрительного зала/.test(dialogText) && !/Ваш герой/.test(dialogText), dialogText);

  console.log(fails ? `\nМультиплеер на клиенте: ПРОВАЛОВ ${fails}` : "\nМультиплеер на клиенте: все проверки пройдены");
  process.exit(fails ? 1 : 0);
})();
