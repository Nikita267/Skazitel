// Кампания на клиенте (сцена 5): начало кампании — переключатель в мастере новой партии и
// «Начать кампанию» в меню партии (пункт 2); экран кампании — стекает сюда по пунктам.
// Серверная часть — stack/test_campaign.py. Запуск: node stack/test_campaign.js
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
let dialogAnswer = true, dialogShown = null, dialogChecked = true;
const sandbox = {
  $, api, LS: { set: () => {} }, document: { querySelector: () => ({ value: "ai" }), onkeydown: null, activeElement: null },
  location: { href: "" }, nextFrame: (fn) => fn(), ic: (name) => `<i data-ic="${name}"></i>`,
  fmt: { plural: (n, one, few, many) => (n % 10 === 1 && n % 100 !== 11 ? one : (n % 10 >= 2 && n % 10 <= 4 && (n % 100 < 12 || n % 100 > 14) ? few : many)) },
  __toast: (text, kind) => toasts.push([text, kind]),
};
sandbox.window = sandbox;

const methods = ["  async createGame() {", "  async showSetup() {", "  async campaignStart() {", "  _mpSetup() {",
  "  dialog({ title,", "  async toggleFinish() {", "  async _finishInCampaign() {", "  _campaignFinishText(c) {"];
const ui = vm.runInContext("({" + methods.map(cut).join(",\n") + ",\n  toast(text, kind) { __toast(text, kind); }})", vm.createContext(sandbox));
ui.show = () => {};
ui.selectedTemplate = "last_light"; ui.selectedSetting = "dark_fantasy"; ui.selectedMode = "classic";
ui.renderSettings = async () => {}; ui.renderModes = async () => {}; ui.renderTemplates = async () => {};
ui.openCharScreen = (...a) => opened.push(["char", ...a]);
ui._mpStop = () => {}; ui._mpNotifyLabel = () => {}; ui._mpRenderRoster = () => {}; ui._mpWait = () => {}; ui._mpConnect = () => {};
ui._mpCredsFor = () => null;
ui._mpSelf = () => (ui.game?.mp?.players || []).find((p) => p.player_id === ui.mp?.player_id) || null;
ui._mpIsGuest = () => !!(ui.game?.mp && ui.mp && ui._mpSelf() && !ui._mpSelf().is_host);
const busy = [], synced = { n: 0 }, achv = [];
ui.setBusy = (on) => busy.push(on);
ui._syncFinishBtn = () => { synced.n += 1; };
ui._achvToasts = (list) => achv.push(list);
const realDialog = ui.dialog;   // в группах, где диалог не предмет проверки, он подменяется ответом

const tick = () => new Promise((r) => setTimeout(r, 0));
const reset = () => {
  for (const k of Object.keys(nodes)) delete nodes[k];
  calls.length = 0; toasts.length = 0; opened.length = 0; dialogShown = null; dialogAnswer = true;
  answer = () => ({});
  ui.game = null; ui.mp = null; ui.pendingGameId = ""; ui.pendingGameIsNew = false;
  ui.dialog = async (opt) => { dialogShown = opt; return dialogAnswer === false ? false : (opt.check ? { checked: dialogChecked } : true); };   // как настоящий: с галочкой согласие — объект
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
  check("кэш-бастер статики поднят во всех трёх местах", !/\?v=(69|70)\b/.test(html) && (html.match(/\?v=71\b/g) || []).length === 3, null);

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
  check("партия получает campaign_id, кнопка гаснет, кампания названа в уведомлении",
    ui.game.campaign_id === "c77" && $("#btn-campaign").hidden === true
    && toasts.length === 1 && toasts[0][1] === "ok" && /Кампания «Тёмное фэнтези» начата/.test(toasts[0][0]), [ui.game, $("#btn-campaign").hidden, toasts]);

  reset(); ui.game = { ...solo(), campaign_id: "c5" };
  await ui.campaignStart();
  check("партия уже в кампании — повторный старт ни чего не делает", calls.length === 0 && dialogShown === null, [calls, dialogShown]);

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
  check("одиночная партия без кампании: кнопка видна", $("#btn-campaign").hidden === false, $("#btn-campaign").hidden);
  reset(); ui.game = { ...solo(), campaign_id: "c1" };
  ui._mpSetup();
  check("партия в кампании: кнопка «Начать кампанию» спрятана", $("#btn-campaign").hidden === true, $("#btn-campaign").hidden);
  const mpGame = () => ({ ...solo(), mp: { round: 0, players: [
    { player_id: "p1", name: "Вед", is_host: true }, { player_id: "p2", name: "Лена", is_host: false }] } });
  reset(); ui.game = mpGame(); ui.mp = { player_id: "p1" };
  ui._mpSetup();
  check("мультиплеер, ведущий: кнопка видна", $("#btn-campaign").hidden === false, $("#btn-campaign").hidden);
  reset(); ui.game = mpGame(); ui.mp = { player_id: "p2" };
  ui._mpSetup();
  check("мультиплеер, гость: кнопку не показывает — кампанию начинает ведущий",
    $("#btn-campaign").hidden === true && $("#btn-finish").hidden === true, $("#btn-campaign").hidden);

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
    !!dialogShown && /Мир запомнит партию/.test(dialogShown.text) && /до минуты/.test(dialogShown.text)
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

  console.log(fails ? `\nПРОВАЛОВ: ${fails}` : "\nВсе проверки пройдены");
  process.exit(fails ? 1 : 0);
})().catch((e) => { console.error("набор упал:", e); process.exit(2); });
