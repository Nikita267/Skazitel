// Карточки SillyTavern на клиенте (сцена 4, пункт 1): «НПС из карточки» в панели знаний и
// «Заполнить из карточки» в окне спутника выбирают файл (PNG, JSON, CHARX), двоичные уходят
// base64, при вопросе о замене (409) игрок подтверждает; окно спутника показывает портрет
// из карточки; в лобби карточку мира можно выбрать файлом, карточка персонажа там
// объясняет, что её место — внутри партии. Серверная часть — stack/test_stcard.py.
// Запуск: node stack/test_stcard.js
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
  const el = { files: null, value: "", hidden: false, src: "", clicks: 0 };
  el.click = () => { el.clicks += 1; clicks.push(el); };
  el.focus = () => {};
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl());
const calls = [];
const toasts = [];
const rerenders = [];
const ls = [];
let answer = null;      // что отвечает сервер на очередной запрос
const api = { req: async (method, url, body) => {
  calls.push([method, url, body]);
  return answer(method, url, body);
} };
const methods = ["  importCharCard(who) {", "  async fileB64(file) {", "  async importCharCardFile() {", "  importCardPick() {",
  "  async importCardFile() {", "  async _createFromCard(card) {", "  editComp() {"];
const ui = vm.runInContext("({" + methods.map(cut).join(",\n") + ",\n  toast(text, kind) { __toast(text, kind); }})",
  vm.createContext({ $, api, LS: { set: (k, v) => ls.push([k, v]) }, nextFrame: (fn) => fn(),
    btoa: (s) => Buffer.from(s, "binary").toString("base64"), __toast: (text, kind) => toasts.push([text, kind]) }));
const opened = [];
const realEditComp = ui.editComp;
ui.renderLore = () => rerenders.push("lore");
ui.openCharScreen = (game) => opened.push(game);
let dialogAnswer = false;
let checkAnswer = { checked: false };   // диалог с галочкой («Начать кампанию») — как настоящий, возвращает объект
const dialogs = [];
ui.dialog = async (opt) => { dialogs.push(opt); return opt.check ? checkAnswer : dialogAnswer; };
const file = (name, bytesOrText) => {
  if (typeof bytesOrText === "string") return { name, text: async () => bytesOrText };
  const bytes = Uint8Array.from(bytesOrText);
  return { name, arrayBuffer: async () => bytes.buffer };
};
const PNG_BYTES = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3, 250];
const OK = (extra = {}) => ({ who: "npc", name: "Лариса", portrait: "card_ab12cd34.png", lore_added: 4, version: "v3",
  backfilled: false, lore: [{ title: "Лариса" }], companion: null, ...extra });
const URL_ = "/api/games/game11111111/import/character";
const reset = (f, who = "npc") => {
  clicks.length = 0; calls.length = 0; toasts.length = 0; rerenders.length = 0; ls.length = 0; opened.length = 0;
  dialogs.length = 0; dialogAnswer = false; checkAnswer = { checked: false }; answer = null;
  for (const k of Object.keys(nodes)) delete nodes[k];
  ui.game = { id: "game11111111", lore: [{ title: "Бор" }] };
  ui._cardWho = who;
  // как в браузере: input.files — список, а не один файл
  const picked = f === undefined ? null : [f];
  $("#stcard-file").files = picked;
  $("#stcard-file").value = f ? "C:\\fakepath\\x" : "";
  $("#card-file").files = picked;
  $("#card-file").value = f ? "C:\\fakepath\\x" : "";
};

(async () => {
  // ---------- выбор файла ----------
  reset(null, undefined);
  ui.importCharCard("npc");
  check("«НПС из карточки»: запоминает адресата и открывает выбор файла",
    ui._cardWho === "npc" && $("#stcard-file").clicks === 1 && clicks[0] === $("#stcard-file"));
  ui.importCharCard("companion");
  check("«Заполнить из карточки» в окне спутника — тот же выбор файла, адресат — спутник", ui._cardWho === "companion");
  ui.importCharCard("герой");
  check("незнакомый адресат — как НПС", ui._cardWho === "npc");

  // ---------- base64 файла ----------
  check("файл в base64: короткий", await ui.fileB64(file("a.png", [1, 2, 3])) === "AQID");
  const big = Array.from({ length: 70000 }, (_, i) => (i * 7 + 3) % 256);
  check("файл в base64: длинный (поблочно, без переполнения стека)",
    await ui.fileB64(file("a.png", big)) === Buffer.from(big).toString("base64"));

  // ---------- импорт НПС ----------
  reset(file("larisa.png", PNG_BYTES));
  answer = () => OK();
  await ui.importCharCardFile();
  check("PNG уходит base64 с адресатом «НПС»",
    calls.length === 1 && calls[0][0] === "POST" && calls[0][1] === URL_ &&
    JSON.stringify(calls[0][2]) === JSON.stringify({ data: Buffer.from(PNG_BYTES).toString("base64"), who: "npc" }), calls);
  check("после импорта: знания перерисованы из ответа, выбор сброшен, окно спутника не открыто",
    ui.game.lore[0].title === "Лариса" && rerenders.join() === "lore" && $("#stcard-file").value === "");
  check("игроку сказано: кого добавили, сколько записей, что портрет из карточки",
    toasts.length === 1 && toasts[0][1] === "ok" && toasts[0][0] === "«Лариса» добавлен в знания мира: записей 4, портрет из карточки", toasts);

  reset(file("card.json", '{"spec":"chara_card_v3","data":{"name":"Кай"}}'));
  answer = () => OK({ name: "Кай", portrait: "", lore_added: 1, backfilled: true, version: "v2" });
  await ui.importCharCardFile();
  check("JSON уходит текстом как есть",
    calls[0][2].data === '{"spec":"chara_card_v3","data":{"name":"Кай"}}' && calls[0][2].who === "npc", calls[0][2]);
  check("карточка V2 из чанка chara: без портрета и с пометкой о происхождении данных",
    toasts[0][0] === "«Кай» добавлен в знания мира: записей 1, портрета нет — карточка без картинки (данные из чанка chara — карточка V2)", toasts[0][0]);

  reset(file("x.charx", PNG_BYTES), "companion");
  answer = () => OK({ who: "companion", name: "Бор", portrait: "card_00000000.png", lore_added: 1, companion: { name: "Бор", portrait: "card_00000000.png" } });
  ui.editComp = () => rerenders.push("comp");
  await ui.importCharCardFile();
  check("спутник из CHARX: файл base64, адресат «спутник»",
    calls[0][2].who === "companion" && calls[0][2].data === Buffer.from(PNG_BYTES).toString("base64"), calls[0][2]);
  check("спутник: запись в игре, окно спутника открыто, уведомление про спутника",
    ui.game.companion.name === "Бор" && rerenders.join() === "lore,comp" &&
    toasts[0][0] === "«Бор» теперь спутник героя: записей знаний 1, портрет из карточки", [rerenders, toasts]);

  // ---------- вопрос о замене ----------
  reset(file("larisa.png", PNG_BYTES));
  let n = 0;
  answer = () => { n += 1; if (n === 1) throw Object.assign(new Error("в знаниях мира уже есть «Лариса» — заменить эту запись карточкой?"), { status: 409 }); return OK(); };
  await ui.importCharCardFile();
  check("409, отказ от замены: вопрос показан, второго запроса нет, ничего не изменено",
    dialogs.length === 1 && dialogs[0].ok === "Заменить" && dialogs[0].danger === true && calls.length === 1 && toasts.length === 0, [dialogs, calls.length, toasts]);
  reset(file("larisa.png", PNG_BYTES));
  n = 0; dialogAnswer = true;
  answer = () => { n += 1; if (n === 1) throw Object.assign(new Error("заменить?"), { status: 409 }); return OK(); };
  await ui.importCharCardFile();
  check("409, согласие: повторный запрос с replace, знания обновлены",
    calls.length === 2 && calls[1][2].replace === true && calls[1][2].who === "npc" && ui.game.lore[0].title === "Лариса", calls.map((c) => c[2]));

  reset(file("larisa.png", PNG_BYTES));
  answer = () => { throw Object.assign(new Error("в PNG нет встроенной карточки"), { status: 400 }); };
  await ui.importCharCardFile();
  check("иной отказ: причина — игроку, без вопроса о замене",
    toasts.length === 1 && toasts[0][1] === "err" && toasts[0][0] === "Карточка не импортирована: в PNG нет встроенной карточки" && dialogs.length === 0, [toasts, dialogs]);

  reset(file("larisa.png", PNG_BYTES), "companion");
  n = 0; dialogAnswer = true;
  answer = () => { n += 1; if (n === 1) throw Object.assign(new Error("у героя уже есть спутник «Бор»"), { status: 409 }); throw Object.assign(new Error("сервер молчит"), { status: 500 }); };
  await ui.importCharCardFile();
  check("согласие на замену, а повтор не прошёл: причина — игроку", toasts.length === 1 && toasts[0][1] === "err" && /сервер молчит/.test(toasts[0][0]), toasts);

  reset(null);
  await ui.importCharCardFile();
  check("файл не выбран — запроса нет", calls.length === 0 && toasts.length === 0);

  // ---------- окно спутника: портрет из карточки ----------
  reset(null);
  ui.editComp = realEditComp;
  ui.game.companion = { name: "Бор", appearance: "", personality: "", anchor: "", portrait: "card_00000000.png" };
  ui.editComp();
  check("окно спутника с портретом из карточки: картинка показана",
    $("#comp-portrait").hidden === false && $("#comp-portrait").src === "/images/game11111111/card_00000000.png", [$("#comp-portrait").hidden, $("#comp-portrait").src]);
  ui.game.companion = { name: "Бор", appearance: "", personality: "", anchor: "" };
  ui.editComp();
  check("окно спутника без портрета: картинка скрыта", $("#comp-portrait").hidden === true);

  // ---------- лобби: карточка мира из файла ----------
  reset(null);
  ui.importCardPick();
  check("«Карточка из файла» открывает выбор JSON", $("#card-file").clicks === 1);
  const world = { title: "Тихая гавань", description: "Портовый город на краю мира.", lore: [{ title: "Мэр", content: "Хитёр." }] };
  reset(file("world.json", JSON.stringify(world)));
  answer = () => ({ id: "abc123def456", ...world });
  await ui.importCardFile();
  check("карточка мира из файла: уходит на сервер как есть (галочка «Начать кампанию» выключена), партия открывается как при вставке текстом",
    calls.length === 1 && calls[0][1] === "/api/import/card" && JSON.stringify(calls[0][2]) === JSON.stringify({ card: world, campaign: false }) &&
    dialogs.length === 1 && dialogs[0].check?.label === "Начать кампанию" && dialogs[0].check?.value === false &&
    ls.join() === "sf_last_game,abc123def456" && ui.pendingGameId === "abc123def456" && ui.pendingGameIsNew === true && opened.length === 1, [calls, dialogs, ui.pendingGameId]);
  reset(file("world.json", JSON.stringify(world)));
  checkAnswer = { checked: true };
  answer = () => ({ id: "abc123def457", campaign_title: "Тихая гавань" });
  await ui.importCardFile();
  check("галочка «Начать кампанию»: уходит campaign:true, о начале кампании сказано, партия открыта",
    calls.length === 1 && JSON.stringify(calls[0][2]) === JSON.stringify({ card: world, campaign: true }) && toasts.length === 1
    && toasts[0][1] === "ok" && /Кампания «Тихая гавань» начата/.test(toasts[0][0]) && ui.pendingGameId === "abc123def457" && opened.length === 1, [calls, toasts, ui.pendingGameId]);
  reset(file("hero.png.json", JSON.stringify({ spec: "chara_card_v3", data: { name: "Кай", description: "Маг." } })));
  await ui.importCardFile();
  check("карточка персонажа в лобби: объяснено, что её импортируют внутри партии — партии не создано",
    calls.length === 0 && toasts.length === 1 && toasts[0][1] === "info" && /внутри партии/.test(toasts[0][0]) && /НПС из карточки/.test(toasts[0][0]), [calls.length, toasts]);
  reset(file("flat.json", JSON.stringify({ name: "Кай", description: "Маг.", first_mes: "Привет." })));
  await ui.importCardFile();
  check("плоская карточка персонажа без обёртки — та же подсказка", calls.length === 0 && toasts.length === 1 && /внутри партии/.test(toasts[0][0]), [calls.length, toasts]);
  const wi = { entries: { "0": { key: "кот", content: "Кот." }, "1": { key: "пёс", content: "Пёс." } } };
  reset(file("Мир котов.json", JSON.stringify(wi)));
  answer = () => ({ id: "abc123def456" });
  await ui.importCardFile();
  check("мировые данные SillyTavern: партия из лорбука — имя из файла, черновое описание, сам лорбук — в знания",
    JSON.stringify(calls[0][2]) === JSON.stringify({ card: { title: "Мир котов", description: "Мир собран из лорбука «Мир котов.json»: 2 записей знаний", lore: wi }, campaign: false }),
    calls[0][2]);
  check("про черновое описание сказано", toasts.some((t) => t[1] === "info" && /черновое/.test(t[0])), toasts);
  const book = { spec: "lorebook_v3", data: { name: "Старый лес", description: "Лес держит своих.", entries: [{ keys: ["лес"], content: "Лес." }] } };
  reset(file("book.json", JSON.stringify(book)));
  await ui.importCardFile();
  check("лорбук V3 с именем и описанием: они и берутся",
    JSON.stringify(calls[0][2]) === JSON.stringify({ card: { title: "Старый лес", description: "Лес держит своих.", lore: book.data }, campaign: false }), calls[0][2]);
  reset(file("broken.json", "{ не json"));
  await ui.importCardFile();
  check("файл не JSON — уведомление, запроса нет", calls.length === 0 && toasts.length === 1 && toasts[0][1] === "err" && /не JSON/.test(toasts[0][0]), toasts);

  // ---------- разметка ----------
  const lore = html.slice(html.indexOf('id="lore-list"'), html.indexOf('id="lore-form"'));
  const comp = html.slice(html.indexOf('id="comp-modal"'), html.indexOf('class="modal-foot"', html.indexOf('id="comp-modal"')));
  const lobby = html.slice(html.indexOf('class="menu-actions"'), html.indexOf('id="menu-version"'));
  check("знания мира: кнопка «НПС из карточки» и скрытый выбор PNG, JSON, CHARX",
    /<button class="mini" data-onclick="importCharCard" data-arg="npc"[^>]*>/.test(lore) &&
    /<input type="file" id="stcard-file" accept="\.png,\.json,\.charx" hidden data-onchange="importCharCardFile">/.test(lore), lore.replace(/\s+/g, " ").slice(0, 400));
  check("окно спутника: портрет из карточки и кнопка «Заполнить из карточки»",
    /<img id="comp-portrait" class="compface"[^>]*hidden>/.test(comp) &&
    /<button class="mini" data-onclick="importCharCard" data-arg="companion"[^>]*>/.test(comp), comp.replace(/\s+/g, " ").slice(-400));
  check("лобби: «Карточка из файла» и скрытый выбор JSON",
    /<button class="mini" data-onclick="importCardPick">/.test(lobby) &&
    /<input type="file" id="card-file" accept="\.json,application\/json" hidden data-onchange="importCardFile">/.test(lobby), lobby.replace(/\s+/g, " ").slice(0, 500));

  console.log(fails ? `\nКарточки на клиенте: FAIL ${fails}` : "\nКарточки на клиенте: все проверки пройдены");
  process.exit(fails ? 1 : 0);
})();
