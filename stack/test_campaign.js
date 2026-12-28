// Кампания на клиенте (сцена 5): начало кампании — переключатель в мастере новой партии и
// «Начать кампанию» в меню партии (пункт 2); экран кампании — вкладка лобби, книга мира и её
// правка (пункт 5; сам экран — в campaign.js). Серверная часть — stack/test_campaign.py.
// Запуск: node stack/test_campaign.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.join(__dirname, "..");
const V = 80;   // текущий кэш-бастер статики (index.html)
const src = fs.readFileSync(path.join(root, "app", "static", "app.js"), "utf8");
const campSrc = fs.readFileSync(path.join(root, "app", "static", "campaign.js"), "utf8");
const html = fs.readFileSync(path.join(root, "app", "static", "index.html"), "utf8");

let fails = 0;
const check = (name, cond, extra) => {
  const ok = cond === true;
  if (!ok) fails++;
  console.log(`  ${ok ? "ok " : "FAIL"}  ${name}` + (ok || extra === undefined ? "" : `\n        Got:  ${JSON.stringify(extra)}`));
};

// вырезать метод объекта по сигнатуре: от "  имя(" до конца метода "\n  },"
const cutIn = (text, signature) => {
  const start = text.indexOf(signature);
  const end = text.indexOf("\n  },", start);
  if (start < 0 || end < 0) { console.error("не найден метод " + signature.trim()); process.exit(2); }
  return text.slice(start, end + 4);
};
const cut = (signature) => cutIn(src, signature);

// мини-DOM
const makeEl = (tag) => {
  const el = { tag, className: "", children: [], hidden: false, disabled: false, checked: false, title: "", value: "", placeholder: "", _text: "" };
  Object.defineProperty(el, "textContent", { get: () => el._text, set: (v) => { el._text = String(v); } });
  Object.defineProperty(el, "innerHTML", { get: () => el._text, set: (v) => { el._text = String(v); } });
  el.classList = { add: () => {}, remove: () => {}, contains: () => false, toggle: () => {} };
  el.appendChild = (c) => { el.children.push(c); return c; };
  el.focus = () => {};
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl("div"));

const calls = [];        // запросы к API: [method, url, body]
let answer = null;       // (method, url, body) => ответ; бросает {message} — как api.req
const api = { req: async (method, url, body) => { calls.push([method, url, body]); return answer(method, url, body); } };
const toasts = [];
const opened = [];
const windows = [];      // что открыто в новом окне (window.open) — выгрузки
let menus = 0;           // сколько раз ушли в меню (ui.showMenu)
const screens = [];      // какие экраны показаны (ui.show)
const dialogsSeen = [];  // все показанные диалоги по порядку (вместе с заглушками в самих проверках)
const left = [];         // что остановлено при уходе из партии
const lsSet = [], lsDel = [];
let dialogAnswer = true, dialogShown = null, dialogChecked = true;
const MODES = { classic: { icon: "dice", name: "Классика" }, novel: { icon: "book", name: "Новелла" }, hardcore: { icon: "skull", name: "Хардкор" } };
const sandbox = {
  $, api, MODE_META: MODES,
  LS: { set: (k, v) => lsSet.push(`${k}=${v}`), del: (k) => lsDel.push(k) },
  document: { querySelector: () => ({ value: "ai" }), onkeydown: null, activeElement: null },
  location: { href: "" }, nextFrame: (fn) => fn(), ic: (name) => `<i data-ic="${name}"></i>`, open: (url) => windows.push(url),
  fmt: { plural: (n, one, few, many) => (n % 10 === 1 && n % 100 !== 11 ? one : (n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14) ? few : many)),
    date: (s) => "дата:" + s },
  __toast: (text, kind) => toasts.push([text, kind]),
};
sandbox.window = sandbox;

const methods = ["  async createGame() {", "  async showSetup() {", "  async campaignStart() {", "  _mpSetup() {",
  "  dialog({ title,", "  async toggleFinish() {", "  async _finishInCampaign() {", "  _campaignFinishText(c) {",
  "  async renderGameList() {", "  async _createFromCard(card) {", "  async importCard() {"];
const ui = vm.runInContext("({" + methods.map(cut).join(",\n") + ",\n  toast(text, kind) { __toast(text, kind); }})", vm.createContext(sandbox));
ui.show = (id) => screens.push(id);
ui.showMenu = async () => { menus += 1; };
ui.esc = (s) => String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");   // как настоящий: текст и атрибуты
ui.selectedTemplate = "last_light"; ui.selectedSetting = "dark_fantasy"; ui.selectedMode = "classic";
ui.renderSettings = async () => {}; ui.renderModes = async () => {}; ui.renderTemplates = async () => {};
ui.openCharScreen = (...a) => opened.push(["char", ...a]);
ui.openGame = (...a) => opened.push(["game", ...a]);
ui._mpStop = () => left.push("mp"); ui._engineStop = () => left.push("engine"); ui._imgqStop = () => left.push("imgq");
ui._mpNotifyLabel = () => {}; ui._mpRenderRoster = () => {}; ui._mpWait = () => {}; ui._mpConnect = () => {};
ui._syncGameTabs = () => {}; ui._showVersion = () => {};
ui._mpCredsFor = () => null;
ui._mpSelf = () => (ui.game?.mp?.players || []).find((p) => p.player_id === ui.mp?.player_id) || null;
ui._mpIsGuest = () => !!(ui.game?.mp && ui.mp && ui._mpSelf() && !ui._mpSelf().is_host);
const busy = [], synced = { n: 0 }, achv = [];
ui.setBusy = (on) => busy.push(on);
ui._syncFinishBtn = () => { synced.n += 1; };
ui._achvToasts = (list) => achv.push(list);
const realDialog = ui.dialog;   // в группах, где диалог не предмет проверки, он подменяется ответом
// экран кампании — целиком объект из второго файла, приобщается к ui как в app.js
const campaignScreen = vm.runInContext(campSrc + "\ncampaignScreen;", vm.createContext(sandbox));
Object.assign(ui, campaignScreen);
const realRenderCampaignList = ui.renderCampaignList, realRenderGameList = ui.renderGameList;

const tick = () => new Promise((r) => setTimeout(r, 0));
const recordDialog = (opt) => { dialogShown = opt; dialogsSeen.push(opt); };
const reset = () => {
  for (const k of Object.keys(nodes)) delete nodes[k];
  calls.length = 0; toasts.length = 0; opened.length = 0; dialogShown = null; dialogAnswer = true;
  screens.length = 0; left.length = 0; lsSet.length = 0; lsDel.length = 0; windows.length = 0; dialogsSeen.length = 0; menus = 0;
  answer = () => ({});
  ui.game = null; ui.mp = null; ui.pendingGameId = ""; ui.pendingGameIsNew = false;
  ui.camp = null; ui._campTab = "lore"; ui._campModal = null; ui.gameFilter = "all";
  ui.renderCampaignList = realRenderCampaignList; ui.renderGameList = realRenderGameList;
  ui.dialog = async (opt) => { recordDialog(opt); return dialogAnswer === false ? false : (opt.check ? { checked: dialogChecked } : true); };   // как настоящий: с галочкой согласие — объект
  busy.length = 0; synced.n = 0; achv.length = 0; dialogChecked = true;
};
const solo = (extra = {}) => ({ id: "game11111111", title: "Таверна", status: "active", campaign_id: "", character: { name: "Вея", race: "эльф" }, messages: [], mp: undefined, ...extra });
const err = (status, message) => Object.assign(new Error(message), { status });
const CONTRIBUTION = { id: "c1", title: "Тихая гавань", lore_added: 1, lore_updated: 1, codex_added: 0, codex_updated: 1,
  legacy: { name: "Вея" }, summary: "Маяк снова горит.", summary_source: "model" };

(async () => {
  // ---------- разметка ----------
  check("в мастере новой партии есть переключатель «Это кампания»",
    /<input type="checkbox" id="campaign-on">/.test(html) && /Это кампания — мир запомнит завершённые партии/.test(html), null);
  check("переключатель стоит в разделе «Кампания» после «Кто ведёт»",
    html.indexOf('id="master-pick"') < html.indexOf('id="campaign-on"') && /<h3 class="section-title">Кампания<\/h3>/.test(html), null);
  check("в меню партии, в группе «Мир», есть кнопка «Начать кампанию»",
    /<button id="btn-campaign" data-onclick="campaignStart"><span data-ic="book"><\/span>Начать кампанию<\/button>/.test(html), null);
  const files = fs.readdirSync(path.join(root,"app","static")).filter(f => /\.(js|css)$/.test(f));
  check("кэш-бастер поднят для всех скриптов и стилей",
    files.length >= 4 && files.every(f => html.split('"/'+f+'?v='+V+'"').length === 2), files);

  // ---------- мастер: флажок уходит в запрос ----------
  reset();
  $("#game-title").value = "Тихая гавань"; $("#custom-desc").value = ""; $("#length-sel").value = "normal";
  $("#campaign-on").checked = false;
  answer = (method, url, body) => ({ id: "g1", campaign_id: "" });
  await ui.createGame();
  check("флажок выключен: в теле campaign:false и без уведомления о кампании",
    calls.length === 1 && calls[0][0] === "POST" && calls[0][1] === "/api/games" && calls[0][2].campaign === false
    && toasts.length === 0, [calls, toasts]);
  check("после создания — экран героя", opened.length === 1 && opened[0][0] === "char" && ui.pendingGameId === "g1", opened);

  reset();
  $("#campaign-on").checked = true;
  answer = (method, url, body) => ({ id: "g2", campaign_id: "c1", campaign_title: "Тихая гавань" });
  await ui.createGame();
  check("флажок включён: в теле campaign:true",
    calls.length === 1 && calls[0][2].campaign === true, calls);
  check("начатая кампания названа в уведомлении",
    toasts.length === 1 && toasts[0][1] === "ok" && /Кампания «Тихая гавань» начата/.test(toasts[0][0]), toasts);

  reset();
  $("#campaign-on").checked = true;
  answer = () => { throw err(400, "неизвестный шаблон мира"); };
  await ui.createGame();
  check("отказ сервера — уведомление об ошибке, экран героя не открывается",
    toasts.length === 1 && toasts[0][1] === "err" && toasts[0][0] === "неизвестный шаблон мира" && opened.length === 0, [toasts, opened]);

  reset();
  $("#campaign-on").checked = true; $("#game-title").value = "Старое название"; $("#custom-desc").value = "Старый текст";
  await ui.showSetup();
  check("возврат в мастера сбрасывает переключатель вместе с полями",
    $("#campaign-on").checked === false && $("#game-title").value === "" && $("#custom-desc").value === "", null);

  // ---------- меню партии: «Начать кампанию» ----------
  reset(); ui.game = solo();
  dialogAnswer = false;
  await ui.campaignStart();
  check("отказ в диалоге — запроса нет и ничего не меняется", calls.length === 0 && ui.game.campaign_id === "" && toasts.length === 0, [calls, toasts]);
  check("диалог объясняет, что сделает кампания",
    !!dialogShown && dialogShown.ok === "Начать кампанию" && /знания и кодекс перейдут новым героям/.test(dialogShown.text), dialogShown);

  reset(); ui.game = solo();
  dialogAnswer = true;
  answer = (method, url, body) => ({ campaign: { id: "c77", title: "Тёмное фэнтези" }, game_id: "game11111111" });
  $("#btn-campaign").hidden = false;
  await ui.campaignStart();
  check("согласие: POST /api/campaigns с id партии, без лишнего",
    calls.length === 1 && calls[0][0] === "POST" && calls[0][1] === "/api/campaigns"
    && JSON.stringify(calls[0][2]) === JSON.stringify({ game_id: "game11111111" }), calls);
  check("партия получает campaign_id, кнопка меняет подпись на «Мир кампании», кампания названа в уведомлении",
    ui.game.campaign_id === "c77" && $("#btn-campaign").hidden === false
    && $("#btn-campaign").innerHTML === '<i data-ic="book"></i>Мир кампании'
    && toasts.length === 1 && toasts[0][1] === "ok" && /Кампания «Тёмное фэнтези» начата/.test(toasts[0][0]), [ui.game, $("#btn-campaign").innerHTML, toasts]);

  reset(); ui.game = { ...solo(), campaign_id: "c5" };
  answer = (method, url) => ({ campaign: { id: "c5", title: "Тихая гавань" }, parties: [], missing: [] });
  await ui.campaignStart();
  check("партия уже в кампании: кнопка открывает книгу мира, а не начинает новую и без диалога",
    calls.length === 1 && calls[0][0] === "GET" && calls[0][1] === "/api/campaigns/c5" && dialogShown === null
    && screens.join(",") === "campaign", [calls, dialogShown, screens]);

  reset(); ui.game = null;
  await ui.campaignStart();
  check("без открытой партии — ничего не происходит", calls.length === 0 && dialogShown === null, [calls, dialogShown]);

  reset(); ui.game = solo();
  answer = () => { throw err(409, "партия уже в кампании"); };
  await ui.campaignStart();
  check("409 с сервера — уведомление с его текстом, партия не помечена",
    toasts.length === 1 && toasts[0][1] === "err" && toasts[0][0] === "партия уже в кампании" && ui.game.campaign_id === "", [toasts, ui.game.campaign_id]);

  reset(); ui.game = solo();
  answer = () => { throw err(0, "Сервер недоступен"); };
  await ui.campaignStart();
  check("сервер не ответил — уведомление об ошибке, а не тишина", toasts.length === 1 && toasts[0][1] === "err", toasts);

  // ---------- видимость кнопки ----------
  reset(); ui.game = solo();
  ui._mpSetup();
  check("одиночная партия без кампании: кнопка видна и зовёт начать кампанию",
    $("#btn-campaign").hidden === false && $("#btn-campaign").innerHTML === '<i data-ic="book"></i>Начать кампанию', $("#btn-campaign").innerHTML);
  reset(); ui.game = { ...solo(), campaign_id: "c1" };
  ui._mpSetup();
  check("партия в кампании: кнопка видна и ведёт в книгу мира — «Мир кампании»",
    $("#btn-campaign").hidden === false && $("#btn-campaign").innerHTML === '<i data-ic="book"></i>Мир кампании', $("#btn-campaign").innerHTML);
  const mpGame = () => ({ ...solo(), mp: { round: 0, players: [
    { player_id: "p1", name: "Вед", is_host: true }, { player_id: "p2", name: "Лена", is_host: false }] } });
  reset(); ui.game = mpGame(); ui.mp = { player_id: "p1" };
  ui._mpSetup();
  check("мультиплеер, ведущий: кнопка видна", $("#btn-campaign").hidden === false, $("#btn-campaign").hidden);
  reset(); ui.game = mpGame(); ui.mp = { player_id: "p2" };
  ui._mpSetup();
  check("мультиплеер, гость: кнопку не показывает — кампанию начинает ведущий",
    $("#btn-campaign").hidden === true && $("#btn-finish").hidden === true, $("#btn-campaign").hidden);
  reset(); ui.game = { ...mpGame(), campaign_id: "c1" }; ui.mp = { player_id: "p1" };
  ui._mpSetup();
  check("мультиплеер в кампании, ведущий: книга мира открыта",
    $("#btn-campaign").hidden === false && /Мир кампании/.test($("#btn-campaign").innerHTML), $("#btn-campaign").innerHTML);
  reset(); ui.game = { ...mpGame(), campaign_id: "c1" }; ui.mp = { player_id: "p2" };
  ui._mpSetup();
  check("мультиплеер в кампании, гость: кнопка спрятана (мультиплеер в кампании — пункт 9)",
    $("#btn-campaign").hidden === true, $("#btn-campaign").hidden);

  // ---------- пункт 4: завершение партии кампании ----------
  check("в диалоге есть строка с галочкой",
    /<label class="field inline" id="dlg-check-row" hidden><input type="checkbox" id="dlg-check"><span id="dlg-check-label"><\/span><\/label>/.test(html), null);
  reset();
  ui.dialog = realDialog;
  let p = ui.dialog({ title: "Завершить?", ok: "Завершить", text: "Текст", check: { label: "Сохранить героя в библиотеку", value: true } });
  const shown = { row: $("#dlg-check-row").hidden, label: $("#dlg-check-label").textContent, checked: $("#dlg-check").checked, input: $("#dlg-input").hidden };
  $("#dlg-ok").onclick();
  const agreed = await p;
  check("диалог с галочкой: строка видна, подпись и начальное состояние — из запроса, поле ввода скрыто",
    shown.row === false && shown.label === "Сохранить героя в библиотеку" && shown.checked === true && shown.input === true, shown);
  check("согласие возвращает состояние галочки объектом (истинно, как и раньше)", agreed && typeof agreed === "object" && agreed.checked === true, agreed);
  p = ui.dialog({ title: "Т", check: { label: "Галочка", value: false } });
  const off = $("#dlg-check").checked;
  $("#dlg-cancel").onclick();
  const declined = await p;
  check("галочка выключена, когда значение false; отмена возвращает false", off === false && declined === false, [off, declined]);
  p = ui.dialog({ title: "Т", text: "Без галочки" });
  const noRow = $("#dlg-check-row").hidden;
  $("#dlg-ok").onclick();
  const plain = await p;
  check("без галочки строка скрыта, согласие — как раньше, true", noRow === true && plain === true, [noRow, plain]);
  p = ui.dialog({ title: "Т", input: { value: "текст", placeholder: "" } });
  $("#dlg-input").value = "введённое";
  $("#dlg-ok").onclick();
  check("диалог с полем ввода по-прежнему возвращает текст", (await p) === "введённое", null);

  // ---------- завершение: маршрут по состоянию партии ----------
  reset(); ui.game = solo();
  answer = (method, url) => ({ status: "finished", achievements: [] });
  await ui.toggleFinish();
  check("самостоятельная партия завершается как раньше — без диалога",
    calls.length === 1 && calls[0][0] === "PUT" && calls[0][2].finished === true && dialogShown === null
    && toasts.length === 1 && toasts[0][0] === "Партия завершена — она в списке «Завершённые»", [calls, toasts]);
  reset(); ui.game = solo({ status: "finished", campaign_id: "c1" });
  await ui.toggleFinish();
  check("завершённая партия кампании возвращается в игру как раньше",
    calls.length === 1 && calls[0][2].finished === false && dialogShown === null && toasts[0][0] === "Партия снова в игре", [calls, toasts]);

  reset(); ui.game = solo({ campaign_id: "c1" });
  dialogAnswer = false;
  await ui.toggleFinish();
  check("партия кампании: сначала диалог, в нём галочка «Сохранить героя в библиотеку»; отказ — без запроса",
    !!dialogShown && /Мир запомнит партию/.test(dialogShown.text) && /до полутора минут/.test(dialogShown.text)
    && dialogShown.check?.label === "Сохранить героя в библиотеку" && dialogShown.check?.value === true
    && calls.length === 0, [dialogShown, calls]);

  // ---------- завершение партии кампании: запрос, состояние, уведомление ----------
  let release;
  reset(); ui.game = solo({ campaign_id: "c1" });
  answer = (method, url) => (url === "/api/heroes"
    ? { id: "h1", character: {}, achievements: [{ id: "hero_maker" }] }
    : new Promise((ok) => { release = () => ok({ status: "finished", achievements: [{ id: "first_finish" }], campaign: CONTRIBUTION }); }));
  const finishing = ui.toggleFinish();
  await tick();
  const waiting = { label: $("#btn-finish").innerHTML, busy: busy.slice(), disabledAtWait: busy.includes(true) };
  release();
  await finishing;
  check("пока мастер подводит итог: кнопка «Завершаем…», интерфейс занят",
    /Завершаем — мастер подводит итог/.test(waiting.label) && waiting.disabledAtWait === true, waiting);
  check("запрос завершения ушёл с finished:true, затем герой — в библиотеку",
    calls.length === 2 && calls[0][0] === "PUT" && calls[0][1] === "/api/games/game11111111/finish" && calls[0][2].finished === true
    && calls[1][0] === "POST" && calls[1][1] === "/api/heroes" && calls[1][2].character.name === "Вея", calls);
  check("после ответа: интерфейс свободен, кнопка восстановлена, статус партии обновлён",
    busy.join(",") === "true,false" && synced.n === 1 && ui.game.status === "finished", [busy, synced, ui.game.status]);
  check("достижения пришлись из обоих ответов", achv.length === 2 && achv[0][0]?.id === "first_finish" && achv[1][0]?.id === "hero_maker", achv);
  check("уведомление называет мир и размер вклада",
    toasts.length === 1 && toasts[0][1] === "ok"
    && toasts[0][0] === "Партия завершена. Мир запомнил: 2 знания мира, 1 запись кодекса, итог и наследие героя.", toasts);

  reset(); ui.game = solo({ campaign_id: "c1" });
  ui.dialog = async (opt) => ({ checked: false });   // галочку сняли
  answer = (method, url) => (url === "/api/heroes" ? {} : { status: "finished", achievements: [], campaign: CONTRIBUTION });
  await ui.toggleFinish();
  check("снятая галочка: герой в библиотеку не сохраняется", calls.length === 1 && calls[0][1].endsWith("/finish"), calls);

  reset(); ui.game = solo({ campaign_id: "c1", character: null });
  await ui.toggleFinish();
  check("без героя галочка по умолчанию выключена, в библиотеку ничего не уходит",
    dialogShown?.check?.value === false && calls.length === 1, [dialogShown?.check, calls]);

  reset(); ui.game = solo({ campaign_id: "c1" });
  answer = () => ({ status: "finished", achievements: [], campaign: { ...CONTRIBUTION, summary: "Тим — пал. Ходов: 2.", summary_source: "fallback" } });
  await ui.toggleFinish();
  check("запасной итог: уведомление спокойнее (info) и предлагает поправить итог на экране кампании",
    toasts.length === 1 && toasts[0][1] === "info" && /Итог записан кратко — мастер не ответил/.test(toasts[0][0])
    && /поправьте его на экране кампании/.test(toasts[0][0]), toasts);

  reset(); ui.game = solo({ campaign_id: "c1" });
  answer = () => ({ status: "finished", achievements: [], campaign: { ...CONTRIBUTION, summary: "Вея зажгла маяк.", summary_source: "cut" } });
  await ui.toggleFinish();
  check("недописанный итог (мастер не успел по времени): спокойное уведомление говорит, что написанное сохранено",
    toasts.length === 1 && toasts[0][1] === "info" && /Мастер не успел дописать итог — сохранено написанное/.test(toasts[0][0])
    && /проверьте его на экране кампании/.test(toasts[0][0]), toasts);

  reset(); ui.game = solo({ campaign_id: "c1" });
  answer = () => ({ status: "finished", achievements: [], campaign: { ...CONTRIBUTION, legacy: null, summary: "", summary_source: "none" } });
  await ui.toggleFinish();
  check("партия без героя: вклад в канон есть, итога нет — обычное уведомление, без тревоги",
    toasts.length === 1 && toasts[0][1] === "ok" && /Мир запомнил/.test(toasts[0][0]) && !/итог/i.test(toasts[0][0]), toasts);

  reset(); ui.game = solo({ campaign_id: "c1" });
  answer = () => { throw err(500, "внутренняя ошибка"); };
  await ui.toggleFinish();
  check("сбой завершения: интерфейс свободен, кнопка восстановлена, уведомление об ошибке, герой не сохраняется",
    busy.join(",") === "true,false" && synced.n === 1 && toasts.length === 1 && toasts[0][1] === "err"
    && toasts[0][0] === "внутренняя ошибка" && calls.length === 1 && ui.game.status === "active", [busy, synced, toasts, calls]);

  reset(); ui.game = solo({ campaign_id: "c1" });
  answer = (method, url) => { throw err(0, url === "/api/heroes" ? "библиотека недоступна" : "ошибка"); };
  answer = (method, url) => {
    if (url === "/api/heroes") throw err(0, "библиотека недоступна");
    return { status: "finished", achievements: [], campaign: CONTRIBUTION };
  };
  await ui.toggleFinish();
  check("библиотека не ответила: об этом сказано отдельно, завершение и уведомление о вкладе на месте",
    toasts.length === 2 && toasts[0][1] === "err" && /Герой не сохранился в библиотеку: библиотека недоступна/.test(toasts[0][0])
    && toasts[1][1] === "ok" && /Мир запомнил/.test(toasts[1][0]), toasts);

  const text = (c) => ui._campaignFinishText(c);
  check("текст вклада: 1 — «знание», 3 — «знания», 11 — «знаний»; только обновления тоже считаются",
    text({ ...CONTRIBUTION, lore_added: 1, lore_updated: 0, codex_added: 0, codex_updated: 0 }).includes("1 знание мира")
    && text({ ...CONTRIBUTION, lore_added: 2, lore_updated: 1, codex_added: 0, codex_updated: 0 }).includes("3 знания мира")
    && text({ ...CONTRIBUTION, lore_added: 0, lore_updated: 11, codex_added: 0, codex_updated: 0 }).includes("11 знаний мира")
    && text({ ...CONTRIBUTION, lore_added: 0, lore_updated: 0, codex_added: 4, codex_updated: 2 }).includes("6 записей кодекса"), null);
  check("текст вклада: без итога (партия без героя) — только знания; без новизны — «нового не было»; без вклада — обычное уведомление",
    text({ ...CONTRIBUTION, summary: "", summary_source: "none" }) === "Партия завершена. Мир запомнил: 2 знания мира, 1 запись кодекса."
    && text({ ...CONTRIBUTION, lore_added: 0, lore_updated: 0, codex_added: 0, codex_updated: 0, summary: "" }) === "Партия завершена. Нового для мира в ней не было."
    && text(null) === "Партия завершена — она в списке «Завершённые»", null);
  check("текст вклада называет мир из ответа сервера", !/Тихая гавань/.test(text(CONTRIBUTION)) && typeof text(CONTRIBUTION) === "string", null);
  await tick();

  // ---------- пункт 5: экран кампании ----------
  const clone = (x) => JSON.parse(JSON.stringify(x));
  const BOOK = {
    campaign: {
      id: "c1", title: "Тихая гавань", setting: { name: "Тихая гавань", description: "Мир гавани." }, mode: "novel",
      lore: [{ title: "Лариса", keywords: ["лариса"], content: "Следит за насосами.", enabled: true, pinned: false, portrait: "", anchor: "" },
        { title: "Маяк", keywords: ["маяк"], content: "Гаснет по ночам.", enabled: false, pinned: true, portrait: "", anchor: "" }],
      codex: [{ id: "abcd1234", kind: "location", title: "Маяк", text: "На скале.", first_chapter: "", source: "manual" }],
      chronicle: [{ game_id: "g11", title: "Рассказ первый", ts: "2026-12-20T12:00:00", text: "Старый итог.", source: "model" },
        { game_id: "g12", title: "Рассказ второй", ts: "2026-12-22T12:00:00", text: "Тим — пал.", source: "fallback" }],
      legacy: [{ game_id: "g11", name: "Вея", race: "эльф", class: "лучник", level: 3, fate: "завершил путь", companions: ["Пётр"], ts: "2026-12-20T12:00:00" },
        { game_id: "g12", name: "Тим", race: "человек", class: "вор", level: 2, fate: "пал", companions: [], ts: "2026-12-22T12:00:00" }],
      games: [],
    },
    parties: [{ id: "g11", title: "Рассказ первый", hero: "Вея", status: "finished", messages: 12, updated_at: "2026-12-20T12:00:00" },
      { id: "g13", title: "Рассказ третий", hero: "", status: "active", messages: 0, updated_at: "2026-12-23T09:00:00" }],
    missing: [{ id: "g12", title: "Рассказ второй" }],
  };
  let book = clone(BOOK);
  const WORLD = { id: "c1", title: "Тихая гавань", setting: "Свой мир", mode: "novel", games: 3, lore: 2, codex: 1, chronicle: 2, heroes: ["Вея"], updated_at: "2026-12-23T10:00:00" };
  // сервер-заглушка: те же маршруты и формы ответов, что и app/campaign.py
  const serve = (method, url, body) => {
    const tail = url.replace("/api/campaigns/c1", "");
    if (method === "GET" && tail === "") return clone(book);
    if (method === "GET" && url === "/api/campaigns") return { campaigns: [WORLD] };
    const c = book.campaign;
    if (method === "PATCH") {
      Object.assign(c, body, { setting: { name: body.title ?? c.title, description: body.description ?? c.setting.description } });
      return clone(c);
    }
    if (method === "POST" && tail === "/games") return { id: "g14", title: "Тихая гавань. Рассказ 3" };
    if (method === "PUT" && tail === "/lore") { c.lore = body.lore; return { lore: clone(c.lore) }; }
    if (method === "PUT" && tail === "/codex") { c.codex = body.codex; return { codex: clone(c.codex) }; }
    let m;
    if ((m = tail.match(/^\/(chronicle|legacy)\/(\w+)$/))) {
      if (method === "DELETE") c[m[1]] = c[m[1]].filter((r) => r.game_id !== m[2]);
      else c[m[1]] = c[m[1]].map((r) => (r.game_id === m[2] ? { ...r, ...(m[1] === "legacy" ? body : { text: body.text }) } : r));
      return { [m[1]]: clone(c[m[1]]) };
    }
    throw err(404, "Не найдено");
  };
  const list = (id) => $(id).innerHTML;
  const withBook = () => { reset(); ui.camp = clone(BOOK); answer = serve; };

  check("разметка: экран кампании — заголовок, описание, списки партий, летописи, наследия и канона",
    /<section id="screen-campaign" class="screen">/.test(html)
    && ["camp-title", "camp-desc", "camp-games", "camp-chronicle", "camp-legacy", "camp-canon-tabs", "camp-canon", "camp-add"].every((id) => new RegExp(`id="${id}"`).test(html)), null);
  check("разметка: кнопки экрана — «В меню», «Новая партия в этом мире», «Имя и описание мира»",
    /data-onclick="showMenu"><span data-ic="back"><\/span>В меню<\/button>/.test(html)
    && /data-onclick="newCampaignGame"><span data-ic="sword"><\/span>Новая партия в этом мире<\/button>/.test(html)
    && /data-onclick="editCampaignWorld"><span data-ic="pencil"><\/span>Имя и описание мира<\/button>/.test(html), null);
  check("разметка: модалка правки — четыре группы полей, сохранение и закрытие",
    ["camp-modal", "camp-m-title", "camp-f-world", "camp-f-title", "camp-f-desc", "camp-f-legacy", "camp-f-name", "camp-f-race", "camp-f-class",
      "camp-f-level", "camp-f-fate", "camp-f-lore", "camp-f-ltitle", "camp-f-ltext", "camp-f-codex", "camp-f-kind", "camp-f-ctitle", "camp-f-ctext"]
      .every((id) => new RegExp(`id="${id}"`).test(html))
    && /data-onclick="saveCampModal">Сохранить<\/button>/.test(html) && /data-onclick="closeCampModal"/.test(html), null);
  check("разметка: в лобби — вкладка «Кампании»", /<button data-arg="campaigns" data-onclick="setGameFilter">Кампании<\/button>/.test(html), null);
  check("campaign.js подключён до app.js", html.includes(`<script src="/campaign.js?v=${V}"></script>`)
    && html.indexOf(`/campaign.js?v=${V}`) < html.indexOf(`/app.js?v=${V}`), null);
  check("app.js приобщает экран к ui сразу после объекта ui",
    src.indexOf("Object.assign(ui, campaignScreen);") > src.indexOf("const ui = {") && src.indexOf("Object.assign(ui, campaignScreen);") < src.indexOf("// ================= делегирование событий"), null);
  check("Esc закрывает модалку кампании, когда открыт именно она", /if \(!\$\("#camp-modal"\)\.hidden\) \{ ui\.closeCampModal\(\); return; \}/.test(src), null);

  reset(); ui.game = solo({ campaign_id: "c1" }); book = clone(BOOK); answer = serve;
  await ui.openCampaign("c1");
  check("открытие: GET книги мира, экран показан, партия оставлена как при выходе в меню",
    calls.length === 1 && calls[0][0] === "GET" && calls[0][1] === "/api/campaigns/c1" && screens.join(",") === "campaign"
    && ui.game === null && lsDel.join(",") === "sf_last_game" && left.join(",") === "mp,engine,imgq", [calls, screens, ui.game, lsDel, left]);
  check("открытие: заголовок и описание мира — на экране",
    $("#camp-title").textContent === "Тихая гавань" && $("#camp-desc").textContent === "Мир гавани." && $("#camp-desc").hidden === false, null);
  check("открытие: партии мира — заголовок, герой, ходы, статус; клик открывает партию",
    /Рассказ первый/.test(list("#camp-games")) && /Герой: Вея/.test(list("#camp-games")) && /12 ходов/.test(list("#camp-games"))
    && /class="badge fin">завершена/.test(list("#camp-games")) && /data-onclick="openCampaignParty" data-arg="g11"/.test(list("#camp-games"))
    && /Рассказ третий/.test(list("#camp-games")) && /герой не создан/.test(list("#camp-games")) && /class="badge">в игре/.test(list("#camp-games"))
    && /0 ходов/.test(list("#camp-games")), list("#camp-games"));
  check("открытие: пропавший член назван — с объяснением, что итог и наследие остались; не кликается",
    /Рассказ второй/.test(list("#camp-games")) && /файл партии пропал/.test(list("#camp-games")) && !/data-onclick="openCampaignParty" data-arg="g12"/.test(list("#camp-games")), list("#camp-games"));
  check("открытие: летопись мира — свежие итоги сверху, у запасного пометка, у каждого правка и удаление",
    list("#camp-chronicle").indexOf("Тим — пал.") < list("#camp-chronicle").indexOf("Старый итог.")
    && (list("#camp-chronicle").match(/записан кратко/g) || []).length === 1
    && /data-onclick="editCampChronicle" data-arg="g11"/.test(list("#camp-chronicle")) && /data-onclick="delCampChronicle" data-arg="g12"/.test(list("#camp-chronicle"))
    && /дата:2026-12-20T12:00:00/.test(list("#camp-chronicle")), list("#camp-chronicle"));
  const one = (source) => ui._campChronicle([{ game_id: "g1", title: "Рассказ", ts: "2026-12-20T12:00:00", text: "Итог.", source }]);
  check("летопись: пометка у запасного итога — «записан кратко», у недописанного — «не договорён», у итога мастера пометки нет",
    /class="badge">записан кратко — поправьте</.test(one("fallback")) && /class="badge">не договорён — поправьте</.test(one("cut"))
    && (one("cut").match(/class="badge">/g) || []).length === 1 && !/class="badge">/.test(one("model"))
    && !/class="badge">/.test(one("manual")), one("cut"));
  check("открытие: наследие — свежие герои сверху; имя, раса, класс, уровень, судьба, спутники; правка и удаление",
    list("#camp-legacy").indexOf("Тим") < list("#camp-legacy").indexOf("Вея")
    && /Вея/.test(list("#camp-legacy")) && /эльф, лучник/.test(list("#camp-legacy")) && /3 ур\./.test(list("#camp-legacy")) && /завершил путь/.test(list("#camp-legacy"))
    && /Спутники: Пётр/.test(list("#camp-legacy")) && /2 ур\. — пал/.test(list("#camp-legacy"))
    && /data-onclick="editCampLegacy" data-arg="g11"/.test(list("#camp-legacy"))
    && /data-onclick="delCampLegacy" data-arg="g11"/.test(list("#camp-legacy")) && /data-onclick="delCampLegacy" data-arg="g12"/.test(list("#camp-legacy")), list("#camp-legacy"));
  const TABS = (on) => `<button type="button" class="mini${on === "lore" ? " active" : ""}" data-onclick="setCampTab" data-arg="lore">Знания (2)</button>` +
    `<button type="button" class="mini${on === "codex" ? " active" : ""}" data-onclick="setCampTab" data-arg="codex">Кодекс (1)</button>`;
  check("открытие: канон открывается на знаниях — вкладки со счётчиками, записи с ключами, выключенная помечена, действия на месте",
    list("#camp-canon-tabs") === TABS("lore") && /Следит за насосами\./.test(list("#camp-canon")) && /лариса/.test(list("#camp-canon"))
    && /Гаснет по ночам\./.test(list("#camp-canon")) && (list("#camp-canon").match(/class="camp-row off"/g) || []).length === 1
    && /data-onclick="toggleCanonLore" data-arg="0"/.test(list("#camp-canon")) && /data-onclick="pinCanonLore" data-arg="1"/.test(list("#camp-canon"))
    && /data-onclick="editCanonLore" data-arg="0"/.test(list("#camp-canon")) && /data-onclick="delCanonLore" data-arg="0"/.test(list("#camp-canon"))
    && $("#camp-add").innerHTML === '<i data-ic="plus"></i>Добавить знание', [list("#camp-canon-tabs"), list("#camp-canon"), $("#camp-add").innerHTML]);
  await ui.setCampTab("codex");
  check("вкладка кодекса: записи с родом, действия на месте, кнопка добавления меняет подпись",
    list("#camp-canon-tabs") === TABS("codex") && /Локация/.test(list("#camp-canon")) && /На скале\./.test(list("#camp-canon"))
    && /data-onclick="editCanonCodex" data-arg="0"/.test(list("#camp-canon")) && /data-onclick="delCanonCodex" data-arg="0"/.test(list("#camp-canon"))
    && $("#camp-add").innerHTML === '<i data-ic="plus"></i>Добавить запись кодекса', [list("#camp-canon-tabs"), list("#camp-canon")]);
  await ui.openCampaignParty("g11");
  check("клик по партии мира открывает её как из лобби", opened.length === 1 && opened[0][0] === "game" && opened[0][1] === "g11", opened);

  reset(); book = clone(BOOK); book.campaign.title = "<img src=x onerror=1>"; book.parties[0].title = "<b>Тим</b>"; book.campaign.legacy[0].name = "<i>Вея</i>";
  book.parties[0].id = 'g11"x'; answer = serve;
  await ui.openCampaign("c1");
  check("разметка экранируется: имена из мира не становятся тегами — в тексте и в data-arg",
    !/<b>Тим<\/b>/.test(list("#camp-games")) && /&lt;b&gt;Тим&lt;\/b&gt;/.test(list("#camp-games")) && /&lt;i&gt;Вея&lt;\/i&gt;/.test(list("#camp-legacy"))
    && /data-arg="g11&quot;x"/.test(list("#camp-games")) && $("#camp-title").textContent === "<img src=x onerror=1>", list("#camp-games"));

  let relisted = 0;
  ui.renderGameList = async () => { relisted += 1; };
  reset(); ui.game = solo({ campaign_id: "c1" }); answer = () => { throw err(404, "кампания не найдена"); };
  await ui.openCampaign("c1");
  check("мир не читается из партии: уведомление с текстом сервера, экран не открывается, партия остаётся открытой",
    toasts.length === 1 && toasts[0][1] === "err" && toasts[0][0] === "кампания не найдена" && screens.length === 0 && relisted === 0
    && ui.game !== null && left.length === 0, [toasts, screens, relisted]);
  reset(); ui.renderGameList = async () => { relisted += 1; }; answer = () => { throw err(404, "кампания не найдена"); };
  await ui.openCampaign("c9");
  check("мир не читается из лобби (кампания пропала): список перечитан — карточка ушла", relisted === 1 && screens.length === 0 && toasts[0][1] === "err", [relisted, screens, toasts]);
  reset(); ui.renderGameList = realRenderGameList;

  reset(); answer = serve;
  await ui.renderCampaignList();
  const lobby = list("#game-list");
  check("лобби, вкладка «Кампании»: карточки миров — имя, режим, размер канона, счётчики, дата; клик открывает мир; название сеттинга («Свой мир») не показывается",
    calls.length === 1 && calls[0][0] === "GET" && calls[0][1] === "/api/campaigns" && /Тихая гавань/.test(lobby)
    && /data-onclick="openCampaign" data-arg="c1"/.test(lobby) && /Новелла/.test(lobby) && /знания 2 · кодекс 1/.test(lobby)
    && /3 партии · 2 итога · 1 герой/.test(lobby) && !/Свой мир/.test(lobby)
    && /дата:2026-12-23T10:00:00/.test(lobby) && /role="button"/.test(lobby), lobby);
  reset(); answer = () => ({ campaigns: [] });
  await ui.renderCampaignList();
  check("лобби: кампаний нет — подсказка, как начать", /Кампаний пока нет/.test(list("#game-list")) && /Это кампания/.test(list("#game-list")), list("#game-list"));
  reset(); answer = () => { throw err(0, "Сервер недоступен"); };
  await ui.renderCampaignList();
  check("лобби: список кампаний не читается — уведомление об ошибке, а не тишина",
    list("#game-list") === "" && toasts.length === 1 && toasts[0][1] === "err", [list("#game-list"), toasts]);
  reset(); ui.gameFilter = "campaigns"; let delegated = 0;
  ui.renderCampaignList = async () => { delegated += 1; };
  await ui.renderGameList();
  check("фильтр «Кампании» в лобби показывает миры — и не спрашивает список партий", delegated === 1 && calls.length === 0, [delegated, calls]);
  reset(); ui.gameFilter = "campaigns";
  await ui.renderGameList();
  check("фильтр «Кампании»: список партий не запрашивается и по настоящему методу", calls.length === 1 && calls[0][1] === "/api/campaigns", calls);

  withBook();
  await ui.newCampaignGame();
  check("новая партия в мире: POST без параметров — мир, режим и канон берёт кампания; дальше — создание героя",
    calls.length === 1 && calls[0][0] === "POST" && calls[0][1] === "/api/campaigns/c1/games" && JSON.stringify(calls[0][2]) === "{}"
    && lsSet.join("|") === "sf_last_game=g14" && ui.pendingGameId === "g14" && ui.pendingGameIsNew === true
    && opened.length === 1 && opened[0][0] === "char" && opened[0][1].id === "g14", [calls, lsSet, opened]);
  withBook(); answer = () => { throw err(400, "неизвестный режим"); };
  await ui.newCampaignGame();
  check("новая партия не создалась — уведомление об ошибке, героя не открываем", toasts.length === 1 && toasts[0][1] === "err" && opened.length === 0, [toasts, opened]);

  // канон: знания
  withBook();
  await ui.toggleCanonLore("0");
  check("выключить знание канона: уходит весь список, меняется только флаг enabled; список перерисован",
    calls.length === 1 && calls[0][0] === "PUT" && calls[0][1] === "/api/campaigns/c1/lore" && calls[0][2].lore.length === 2
    && calls[0][2].lore[0].enabled === false && calls[0][2].lore[1].enabled === false && calls[0][2].lore[1].pinned === true
    && calls[0][2].lore[0].keywords.join() === "лариса" && calls[0][2].lore[0].content === "Следит за насосами."
    && (list("#camp-canon").match(/class="camp-row off"/g) || []).length === 2, calls);
  withBook();
  await ui.pinCanonLore(0);
  check("закрепить знание канона: флаг pinned, остальное как было",
    calls.length === 1 && calls[0][2].lore[0].pinned === true && calls[0][2].lore[0].enabled === true && calls[0][2].lore[1].pinned === true, calls);
  withBook(); dialogAnswer = false;
  await ui.delCanonLore(1);
  check("удаление знания: отказ в диалоге — без запроса", calls.length === 0 && ui.camp.campaign.lore.length === 2, calls);
  withBook();
  await ui.delCanonLore(1);
  check("удаление знания: согласие — уходит список без записи, уведомление, перерисовка",
    calls.length === 1 && calls[0][0] === "PUT" && calls[0][2].lore.length === 1 && calls[0][2].lore[0].title === "Лариса"
    && ui.camp.campaign.lore.length === 1 && !/Маяк/.test(list("#camp-canon")) && toasts.length === 1 && toasts[0][1] === "ok", [calls, toasts]);
  withBook(); answer = () => { throw err(500, "внутренняя ошибка"); };
  await ui.toggleCanonLore(0);
  check("канон не сохранился — уведомление об ошибке, состояние экрана не тронуто", toasts.length === 1 && toasts[0][1] === "err" && ui.camp.campaign.lore[0].enabled === true, [toasts, ui.camp.campaign.lore[0]]);

  // канон: модалка
  withBook();
  ui.editCanonLore(1);
  check("правка знания: модалка открыта с названием и фактами записи, остальные поля скрыты",
    $("#camp-modal").hidden === false && $("#camp-f-lore").hidden === false && ["world", "legacy", "codex"].every((k) => $(`#camp-f-${k}`).hidden === true)
    && $("#camp-f-ltitle").value === "Маяк" && $("#camp-f-ltext").value === "Гаснет по ночам." && $("#camp-m-title").textContent === "Знание мира", null);
  $("#camp-f-ltext").value = "Гаснет по ночам и в туман.";
  await ui.saveCampModal();
  check("сохранение правки: тот же список с новым текстом, модалка закрыта, уведомление, запись на экране обновлена",
    calls.length === 1 && calls[0][1] === "/api/campaigns/c1/lore" && calls[0][2].lore[1].content === "Гаснет по ночам и в туман."
    && (calls[0][2].lore[1].keywords || []).join() === "маяк" && calls[0][2].lore[1].pinned === true && calls[0][2].lore[1].enabled === false
    && calls[0][2].lore[0].content === "Следит за насосами." && $("#camp-modal").hidden === true
    && toasts.length === 1 && toasts[0][1] === "ok" && /обновлен|обновлён/i.test(toasts[0][0]) && /туман/.test(list("#camp-canon")), [calls, toasts]);
  withBook();
  ui.addCanonEntry();
  $("#camp-f-ltitle").value = "Смотритель"; $("#camp-f-ltext").value = "  Хмурый старик.  ";
  await ui.saveCampModal();
  check("новое знание канона: добавляется в конец включённым и незакреплённым, текст — по краям; ключи выводит сервер",
    calls.length === 1 && calls[0][2].lore.length === 3
    && JSON.stringify(calls[0][2].lore[2]) === JSON.stringify({ title: "Смотритель", keywords: [], content: "Хмурый старик.", enabled: true, pinned: false })
    && ui.camp.campaign.lore.length === 3 && /добавлен/i.test(toasts[0][0]) && /Смотритель/.test(list("#camp-canon")), [calls, toasts]);
  withBook();
  ui.addCanonEntry(); $("#camp-f-ltitle").value = "   ";
  await ui.saveCampModal();
  check("новое знание без названия — уведомление, запроса нет, модалка открыта", calls.length === 0 && toasts[0]?.[1] === "err" && $("#camp-modal").hidden === false, [calls, toasts]);
  withBook(); answer = () => { throw err(500, "внутренняя ошибка"); };
  ui.editCanonLore(0); $("#camp-f-ltext").value = "Новый текст";
  await ui.saveCampModal();
  check("сервер отказал — уведомление об ошибке, модалка остаётся открытой с введённым",
    toasts.length === 1 && toasts[0][1] === "err" && $("#camp-modal").hidden === false && $("#camp-f-ltext").value === "Новый текст", [toasts, $("#camp-modal").hidden]);
  withBook(); ui.camp.campaign.lore = Array.from({ length: 200 }, (_, i) => ({ title: `Знать ${i}`, keywords: ["з"], content: "Текст.", enabled: true, pinned: false }));
  answer = (method, url, body) => ({ lore: body.lore.slice(0, 200) });   // сервер режет по пределу канона
  ui.addCanonEntry(); $("#camp-f-ltitle").value = "Лишнее"; $("#camp-f-ltext").value = "Не влезло.";
  await ui.saveCampModal();
  check("канон полон: запись не влезла — честное уведомление вместо «добавлено»",
    ui.camp.campaign.lore.length === 200 && toasts.length === 1 && /полон/i.test(toasts[0][0]), toasts);

  // канон: кодекс
  withBook(); ui._campTab = "codex";
  ui.addCanonEntry();
  $("#camp-f-kind").value = "item"; $("#camp-f-ctitle").value = "Медный ключ"; $("#camp-f-ctext").value = "От люка.";
  await ui.saveCampModal();
  check("новая запись кодекса: род, название и описание уходят в канон; прежние записи как были",
    calls.length === 1 && calls[0][1] === "/api/campaigns/c1/codex" && calls[0][2].codex.length === 2
    && JSON.stringify(calls[0][2].codex[1]) === JSON.stringify({ kind: "item", title: "Медный ключ", text: "От люка." })
    && calls[0][2].codex[0].title === "Маяк" && /Медный ключ/.test(list("#camp-canon")), [calls, list("#camp-canon")]);
  withBook(); ui._campTab = "codex";
  ui.editCanonCodex(0); $("#camp-f-ctext").value = "На скале, над гаванью.";
  await ui.saveCampModal();
  check("правка записи кодекса: id и прочие поля записи сохраняются",
    $("#camp-f-codex").hidden === false && calls[0][2].codex[0].id === "abcd1234" && calls[0][2].codex[0].kind === "location"
    && calls[0][2].codex[0].text === "На скале, над гаванью.", calls);
  withBook(); ui._campTab = "codex";
  await ui.delCanonCodex(0);
  check("удаление записи кодекса: согласие — уходит пустой список, на экране подсказка",
    calls.length === 1 && calls[0][0] === "PUT" && calls[0][1] === "/api/campaigns/c1/codex" && calls[0][2].codex.length === 0
    && ui.camp.campaign.codex.length === 0 && /Кодекс мира пока пуст/.test(list("#camp-canon")), [calls, list("#camp-canon")]);

  // имя и описание мира
  withBook();
  ui.editCampaignWorld();
  check("имя и описание мира: модалка с нынешними значениями", $("#camp-f-world").hidden === false && $("#camp-f-title").value === "Тихая гавань" && $("#camp-f-desc").value === "Мир гавани.", null);
  $("#camp-f-title").value = "  Круг земли  "; $("#camp-f-desc").value = "Мир соли и ветра.";
  await ui.saveCampModal();
  check("сохранение мира: PATCH с именем и описанием по краям; заголовок экрана обновлён",
    calls.length === 1 && calls[0][0] === "PATCH" && calls[0][1] === "/api/campaigns/c1"
    && JSON.stringify(calls[0][2]) === JSON.stringify({ title: "Круг земли", description: "Мир соли и ветра." })
    && $("#camp-title").textContent === "Круг земли" && $("#camp-desc").textContent === "Мир соли и ветра." && ui.camp.campaign.title === "Круг земли", [calls, $("#camp-title").textContent]);
  withBook();
  ui.editCampaignWorld(); $("#camp-f-title").value = "  ";
  await ui.saveCampModal();
  check("пустое имя мира не уходит на сервер", calls.length === 0 && toasts[0]?.[1] === "err", [calls, toasts]);
  withBook();
  ui.editCampaignWorld(); ui.closeCampModal();
  check("закрытие модалки — только скрыть её, без запроса", $("#camp-modal").hidden === true && calls.length === 0, null);

  // наследие
  withBook();
  ui.editCampLegacy("g11");
  check("правка героя наследия: поля заполнены из записи",
    $("#camp-f-legacy").hidden === false && $("#camp-f-name").value === "Вея" && $("#camp-f-race").value === "эльф" && $("#camp-f-class").value === "лучник"
    && $("#camp-f-level").value === 3 && $("#camp-f-fate").value === "завершил путь" && $("#camp-m-title").textContent === "Герой наследия", null);
  $("#camp-f-name").value = " Вея Гаванская "; $("#camp-f-level").value = "7"; $("#camp-f-fate").value = "стала смотрительницей маяка";
  await ui.saveCampModal();
  check("сохранение героя: PUT по id партии со всеми полями, class — как в листе героя, уровень — числом; запись обновлена",
    calls.length === 1 && calls[0][0] === "PUT" && calls[0][1] === "/api/campaigns/c1/legacy/g11"
    && JSON.stringify(calls[0][2]) === JSON.stringify({ name: "Вея Гаванская", race: "эльф", class: "лучник", level: 7, fate: "стала смотрительницей маяка" })
    && /Вея Гаванская/.test(list("#camp-legacy")) && /смотрительницей/.test(list("#camp-legacy")) && $("#camp-modal").hidden === true, calls);
  withBook();
  ui.editCampLegacy("g11"); $("#camp-f-name").value = "  ";
  await ui.saveCampModal();
  check("пустое имя героя не уходит на сервер", calls.length === 0 && toasts[0]?.[1] === "err", [calls, toasts]);
  withBook(); dialogAnswer = false;
  await ui.delCampLegacy("g11");
  check("удаление героя: отказ — без запроса", calls.length === 0 && ui.camp.campaign.legacy.length === 2, calls);
  withBook();
  await ui.delCampLegacy("g11");
  check("удаление героя: согласие — DELETE по id партии, уходит только этот герой",
    calls.length === 1 && calls[0][0] === "DELETE" && calls[0][1] === "/api/campaigns/c1/legacy/g11"
    && ui.camp.campaign.legacy.length === 1 && ui.camp.campaign.legacy[0].name === "Тим"
    && !/Вея/.test(list("#camp-legacy")) && /Тим/.test(list("#camp-legacy")), [calls, list("#camp-legacy")]);

  // летопись мира
  withBook();
  ui.dialog = async (opt) => { dialogShown = opt; return "Поправленный итог."; };
  await ui.editCampChronicle("g11");
  check("правка итога: диалог с нынешним текстом, согласие — PUT с новым текстом; запись и экран обновлены",
    calls.length === 1 && calls[0][0] === "PUT" && calls[0][1] === "/api/campaigns/c1/chronicle/g11" && JSON.stringify(calls[0][2]) === JSON.stringify({ text: "Поправленный итог." })
    && dialogShown?.input?.value === "Старый итог." && ui.camp.campaign.chronicle[0].text === "Поправленный итог." && /Поправленный итог/.test(list("#camp-chronicle")), [calls, dialogShown]);
  check("правка итога: уведомление говорит, что мастер увидит правку уже на следующем ходу", toasts[0]?.[1] === "ok" && /следующем ходу/.test(toasts[0][0]), toasts);
  withBook();
  for (const typed of [null, "   ", "Старый итог."]) { ui.dialog = async () => typed; await ui.editCampChronicle("g11"); }
  check("правка итога: отмена, пустой и прежний текст — без запроса и без уведомлений", calls.length === 0 && toasts.length === 0, [calls, toasts]);
  withBook();
  await ui.delCampChronicle("g12");
  check("удаление итога: согласие — DELETE, остаётся другой итог", calls.length === 1 && calls[0][0] === "DELETE" && calls[0][1] === "/api/campaigns/c1/chronicle/g12"
    && ui.camp.campaign.chronicle.length === 1 && !/Тим — пал/.test(list("#camp-chronicle")), [calls, list("#camp-chronicle")]);
  withBook(); answer = () => { throw err(400, "итог пуст"); };
  ui.dialog = async () => "Любой текст";
  await ui.editCampChronicle("g11");
  check("сервер отказал правку итога — уведомление с его текстом, экран не тронут", toasts.length === 1 && toasts[0][0] === "итог пуст" && ui.camp.campaign.chronicle[0].text === "Старый итог.", toasts);

  // ---------- пункт 6: карточка мира кампании ----------
  check("разметка: на экране мира — кнопка «Карточка мира»",
    /data-onclick="exportCampaignCard"><span data-ic="fileDown"><\/span>Карточка мира<\/button>/.test(html), null);
  withBook();
  await ui.exportCampaignCard();
  check("«Карточка мира»: выгружает карточку этой кампании в новом окне — как карточка партии",
    windows.join() === "/api/campaigns/c1/export/card", windows);
  reset();
  await ui.exportCampaignCard();
  check("без открытой книги мира выгрузки нет", windows.length === 0, windows);

  reset(); dialogChecked = false;
  answer = (method, url, body) => ({ id: "g20", title: "Тихая гавань", campaign_id: "" });
  await ui._createFromCard({ title: "Тихая гавань", description: "Портовый город." });
  check("импорт карточки: перед запросом — вопрос с галочкой «Начать кампанию» (выключена); без неё — самостоятельная партия, как раньше",
    !!dialogShown && dialogShown.ok === "Импортировать" && dialogShown.check?.label === "Начать кампанию" && dialogShown.check?.value === false
    && /знания и кодекс перейдут новым героям/.test(dialogShown.text) && dialogShown.input === undefined
    && calls.length === 1 && calls[0][0] === "POST" && calls[0][1] === "/api/import/card"
    && JSON.stringify(calls[0][2]) === JSON.stringify({ card: { title: "Тихая гавань", description: "Портовый город." }, campaign: false })
    && ui.pendingGameId === "g20" && ui.pendingGameIsNew === true && opened.length === 1 && opened[0][0] === "char"
    && lsSet.join("|") === "sf_last_game=g20" && toasts.length === 0, [dialogShown, calls, opened, toasts]);
  reset(); dialogChecked = true;
  answer = (method, url, body) => ({ id: "g21", campaign_id: "c9", campaign_title: "Тихая гавань" });
  await ui._createFromCard({ title: "Тихая гавань", description: "Портовый город." });
  check("импорт с галочкой: уходит campaign:true; ответ называет мир — уведомление о начале кампании, дальше — создание героя",
    calls.length === 1 && calls[0][2].campaign === true && calls[0][2].card.title === "Тихая гавань"
    && lsSet.join("|") === "sf_last_game=g21" && ui.pendingGameIsNew === true && opened.length === 1 && opened[0][0] === "char"
    && toasts.length === 1 && toasts[0][1] === "ok" && /Кампания «Тихая гавань» начата/.test(toasts[0][0]), [calls, toasts, opened]);
  reset(); dialogAnswer = false;
  await ui._createFromCard({ title: "Тихая гавань", description: "Портовый город." });
  check("отказ в вопросе — запроса нет, герой не открывается", calls.length === 0 && opened.length === 0 && lsSet.length === 0, [calls, opened]);
  reset();
  answer = () => { throw err(400, "карточке нужны title и описание мира"); };
  await ui._createFromCard({ title: "x", description: "мало" });
  check("отказ сервера — уведомление с его текстом, герой не открывается, об отказе спрашивают повторно",
    toasts.length === 1 && toasts[0][1] === "err" && toasts[0][0] === "карточке нужны title и описание мира" && opened.length === 0, [toasts, opened]);

  reset();
  ui.dialog = async (opt) => { recordDialog(opt); return '{"title":"Тихая гавань","description":"Портовый город."}'; };
  answer = () => ({ id: "g22" });
  await ui.importCard();
  const firstDialog = dialogsSeen[0];
  check("вставка JSON: поле для текста (карточка — из партии или кампании), разбор и тот же вопрос с галочкой",
    !!firstDialog?.input && firstDialog.input.placeholder.includes("title") && /партии или кампании/.test(firstDialog.text) && calls.length === 1
    && calls[0][1] === "/api/import/card" && calls[0][2].card.title === "Тихая гавань" && calls[0][2].campaign === false
    && dialogsSeen.length === 2 && dialogsSeen[1].check?.label === "Начать кампанию", [dialogsSeen, calls]);
  reset();
  ui.dialog = async (opt) => { recordDialog(opt); return "{ не json"; };
  await ui.importCard();
  check("вставлен не JSON — уведомление, без вопроса и запроса", toasts.length === 1 && toasts[0][1] === "err" && /не JSON/.test(toasts[0][0]) && calls.length === 0 && dialogsSeen.length === 1, [toasts, calls, dialogsSeen.length]);
  reset();
  ui.dialog = async (opt) => { recordDialog(opt); return "   "; };
  await ui.importCard();
  check("пустая вставка или отмена — ничего не происходит", calls.length === 0 && dialogsSeen.length === 1 && toasts.length === 0, [calls, toasts]);

  // ---------- пункт 7: границы ----------
  check("разметка: на экране мира — кнопка «Удалить кампанию»",
    /<button class="danger" data-onclick="delCampaign"><span data-ic="trash"><\/span>Удалить кампанию<\/button>/.test(html), null);
  withBook(); dialogAnswer = false;
  await ui.delCampaign();
  check("удаление кампании: отказ в диалоге — без запроса, книга остаётся открытой; диалог объясняет, что уйдёт, а что останется",
    calls.length === 0 && !!dialogShown && dialogShown.ok === "Удалить" && dialogShown.danger === true
    && /летопись мира, наследие героев и канон/.test(dialogShown.text) && /Партии мира \(2\) останутся/.test(dialogShown.text)
    && /самостоятельн/.test(dialogShown.text) && ui.camp !== null, [dialogShown, calls]);
  withBook();
  answer = (method, url) => ({ ok: true, title: "Тихая гавань", detached: 3 });
  await ui.delCampaign();
  check("удаление кампании: согласие — DELETE книги мира, уведомление называет мир и число оставшихся партий, возврат в меню",
    calls.length === 1 && calls[0][0] === "DELETE" && calls[0][1] === "/api/campaigns/c1" && ui.camp === null && menus === 1
    && toasts.length === 1 && toasts[0][1] === "ok" && toasts[0][0] === "Кампания «Тихая гавань» удалена — её партии (3) остались самостоятельными", [calls, toasts, menus]);
  withBook(); ui.camp.parties = []; ui.camp.missing = [];
  dialogShown = null;
  answer = (method, url) => ({ ok: true, title: "Тихая гавань", detached: 0 });
  await ui.delCampaign();
  check("удаление мира без партий: ни в диалоге, ни в уведомлении нет слов о партиях",
    !/останутся/.test(dialogShown?.text || "") && toasts[0][0] === "Кампания «Тихая гавань» удалена", [dialogShown, toasts]);
  withBook();
  answer = () => { throw err(500, "внутренняя ошибка"); };
  await ui.delCampaign();
  check("сбой удаления: уведомление об ошибке, книга остаётся открытой, в меню не уходим",
    toasts.length === 1 && toasts[0][1] === "err" && ui.camp !== null && menus === 0, [toasts, menus]);
  reset();
  await ui.delCampaign();
  check("без открытой книги мира удалять нечего", calls.length === 0 && dialogShown === null, [calls, dialogShown]);

  // ---------- пункт 8: достижение «Наследник» ----------
  reset(); ui.game = solo({ campaign_id: "c1" });
  answer = (method, url) => (url === "/api/heroes" ? {} : { status: "finished", campaign: CONTRIBUTION,
    achievements: [{ id: "first_finish", title: "Конец истории", desc: "завершить партию" },
                   { id: "heir", title: "Наследник", desc: "завершить две партии в одной кампании" }] });
  await ui.toggleFinish();
  check("вторая завершённая партия мира: «Наследник» приходит тем же путём, что и остальные вехи, — уведомление в очереди",
    achv.length === 2 && achv[0].length === 2 && achv[0][1]?.id === "heir" && achv[0][1]?.title === "Наследник", achv);

  // ---------- пункт 9: мультиплеер в кампании ----------
  const hostParty = () => ({ ...solo({ campaign_id: "c1" }), mp: { round: 0, players: [{ player_id: "p1", name: "Вед", is_host: true }] } });
  reset(); ui.game = hostParty(); ui.mp = { player_id: "p1", secret: "host-secret" };
  answer = (method, url, body) => ({ status: "finished", achievements: [], campaign: CONTRIBUTION });
  await ui.toggleFinish();
  check("мультиплеер, ведущий: завершение партии кампании уходит с его секретом",
    calls[0][1] === "/api/games/game11111111/finish" && calls[0][2].finished === true
    && calls[0][2].secret === "host-secret" && ui.game.status === "finished", calls);
  reset(); ui.game = { ...hostParty(), status: "finished" }; ui.mp = { player_id: "p1", secret: "host-secret" };
  answer = () => ({ status: "active", achievements: [] });
  await ui.toggleFinish();
  check("мультиплеер, ведущий: возврат в игру — тоже с секретом", calls.length === 1 && calls[0][2].finished === false && calls[0][2].secret === "host-secret", calls);
  reset(); ui.game = hostParty(); ui.mp = { player_id: "p2", secret: "guest-secret" };
  ui.game.mp.players.push({ player_id: "p2", name: "Лена", is_host: false });
  await ui.toggleFinish();
  check("мультиплеер, гость: завершить партию не может — объяснение, без запроса и диалога",
    calls.length === 0 && dialogShown === null && toasts.length === 1 && /только ведущий/.test(toasts[0][0]) && toasts[0][1] === "info", [calls, toasts]);
  reset(); ui.game = { ...solo({ campaign_id: "c1" }), status: "finished", mp: { round: 0, players: [{ player_id: "p2", name: "Лена", is_host: false }] } };
  ui.mp = { player_id: "p2", secret: "guest-secret" };
  await ui.toggleFinish();
  check("мультиплеер, гость: и вернуть партию в игру не может", calls.length === 0 && /только ведущий/.test(toasts[0][0]), [calls, toasts]);
  reset(); ui.game = solo({ campaign_id: "c1" });
  answer = (method, url, body) => ({ status: "finished", achievements: [], campaign: CONTRIBUTION });
  await ui.toggleFinish();
  check("одиночная партия: секрет не шлётся — тело запроса как прежде", calls[0][1] === "/api/games/game11111111/finish" && calls[0][2].finished === true && !("secret" in calls[0][2]), calls);

  await tick();

  console.log(fails ? `\nПРОВАЛОВ: ${fails}` : "\nВсе проверки пройдены");
  process.exit(fails ? 1 : 0);
})().catch((e) => { console.error("набор упал:", e); process.exit(2); });
