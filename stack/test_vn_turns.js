// Фон по ходам в визуальной новелле (сцена 3, пункт 4): новелла листается по репликам
// мастера, у каждого хода свой фон — сцена этого хода, за неимением последняя сцена более
// раннего хода; смена фона — кросс-фейд на двух слоях. Метку хода у картинки ставит сервер
// (stack/test_image_turn.py). Проверяются решения app.js: блок «визуальная новелла».
// Запуск: node stack/test_vn_turns.js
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

function cut(signature) {
  const start = src.indexOf(signature);
  const end = src.indexOf("\n  },", start);
  if (start < 0 || end < 0) { console.error("не найден метод " + signature.trim()); process.exit(2); }
  return src.slice(start, end + 4);
}

// ---- минимальная среда: DOM из нужных узлов, кадры и таймеры по команде, управляемая загрузка картинок ----
const mkEl = () => {
  const el = { children: [], hidden: false, style: {}, dataset: {}, cls: "", _text: "", _html: "" };
  el.appendChild = (c) => { el.children.push(c); return c; };
  el.classList = { toggle(c, on) { el.cls = on ? c : ""; } };
  Object.defineProperty(el, "textContent", { get: () => el._text, set: (v) => { el._text = String(v); el.children.length = 0; } });
  Object.defineProperty(el, "innerHTML", { get: () => el._html, set: (v) => { el._html = v; el.children.length = 0; } });
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= mkEl());
let chatChoices = [];                 // кнопки выборов в чате — новелла копирует их на последний ход
const $$ = (sel) => (sel === ".choices > button" ? chatChoices : []);
const frames = [];                    // nextFrame
const timers = [];                    // setTimeout: {fn, ms}
const loads = [];                     // картинки, которые клиент начал загружать
const IMG = { mode: "ok" };           // ok — загрузится сразу; hang — ждёт команды теста; fail — ошибка
class FakeImage {
  set src(v) { this._src = v; loads.push(this); if (IMG.mode === "ok") this.onload(); else if (IMG.mode === "fail") this.onerror(); }
}
const toasts = [];
const ctx = {
  $, $$, nextFrame: (fn) => frames.push(fn),
  setTimeout: (fn, ms) => { const t = { fn, ms }; timers.push(t); return t; },
  Image: FakeImage,
  document: { createElement: () => mkEl() },
  __toast: (text, kind) => toasts.push([text, kind]),
};
vm.createContext(ctx);
const SIGN = ["  openVN() {", "  _vnTurns() {", "  updateVN() {", "  _vnBackground(turns, at) {",
  "  _vnSetBg(src) {", "  _vnNav(total) {", "  vnPrev() {", "  vnNext() {", "  vnLatest() {"];
const ui = vm.runInContext("({" + SIGN.map(cut).join(",\n") + ",\n  closeVN() { $(\"#vn-overlay\").hidden = true; },\n"
  + "  toast(text, kind) { __toast(text, kind); }})", ctx);
ui.renderRich = (el, content) => { el.innerHTML = content; };

const runFrames = () => { while (frames.length) frames.shift()(); };
const runTimers = () => { while (timers.length) timers.shift().fn(); };
const settle = () => { runFrames(); runTimers(); };   // анимация доходит до конца
const GID = "game33333333";
const msg = (content, ts, extra = {}) => ({ role: "assistant", content, ts, ...extra });
const user = (text, ts) => ({ role: "user", content: text, ts });
const im = (file, mode, turn) => ({ file, mode, origin: "local", ts: "", ...(turn ? { turn } : {}) });
const shown = () => ({ text: $("#vn-text").innerHTML, hist: $("#vn-text").cls, count: $("#vn-count").textContent,
  prev: $("#vn-prev").disabled, next: $("#vn-next").disabled, nav: $("#vn-nav").hidden,
  choices: $("#vn-choices").children.map((b) => b.textContent) });
const layer = (name) => $("#vn-bg-" + name).style;
// что сейчас на экране: слой поверх (у него больший z-index), его картинка и прозрачность; нижний скрыт?
const screen = () => {
  const a = layer("a"), b = layer("b");
  const top = (+a.zIndex || 0) >= (+b.zIndex || 0) ? "a" : "b";
  return { top, bg: (top === "a" ? a : b).backgroundImage, topOpacity: (top === "a" ? a : b).opacity,
    lowOpacity: (top === "a" ? b : a).opacity };
};
const reset = (g, choices = []) => {
  for (const k of Object.keys(nodes)) delete nodes[k];
  frames.length = 0; timers.length = 0; loads.length = 0; toasts.length = 0; IMG.mode = "ok";
  chatChoices = choices;
  $("#vn-overlay").hidden = true;
  ui.game = g; ui._vnBack = 0; ui._vnLatest = undefined; ui._vnBgSrc = undefined; ui._vnBgLayer = undefined;
};
const openAt = (g, back, choices) => {   // открыть новеллу и отлистать на back ходов назад
  reset(g, choices);
  ui.openVN();
  for (let i = 0; i < back; i++) ui.vnPrev();
};
const url = (f) => `url("/images/${GID}/${f}")`;
const GRAD = "linear-gradient(160deg,#151a26,#05060a)";
const CHOICES = ["Пойти в лес", "Вернуться в таверну", "Позвать спутника"].map((t) => {
  const b = { clicked: 0, textContent: t, click() { this.clicked++; } };
  return b;
});

// партия: четыре хода, сцены у второго и четвёртого, портрет героя
const T = ["20:01", "20:02", "20:03", "20:04"];
const STORY = [user("а", "u1"), msg("Таверна.", T[0]), user("б", "u2"), msg("Лес.", T[1]),
  user("в", "u3"), msg("Брод.", T[2]), user("г", "u4"), msg("Замок.", T[3])];
const IMAGES = [im("portrait_1.png", "portrait"), im("scene_2.png", "scene", T[1]), im("scene_4.png", "scene", T[3])];
const game = (messages = STORY, images = IMAGES) => ({ id: GID, messages, images, character: { name: "Арина" } });

(async () => {
  // ---------- свой фон у каждого хода ----------
  openAt(game(), 0, CHOICES); settle();
  check("открыли: последний ход, счётчик «ход 4 из 4», вперёд нельзя, назад можно",
    shown().text === "Замок." && shown().count === "ход 4 из 4" && shown().prev === false && shown().next === true
    && shown().nav === false && $("#vn-overlay").hidden === false, shown());
  check("последний ход: выборы чата перенесены в новеллу", shown().choices.join("|") === CHOICES.map((b) => b.textContent).join("|"), shown());
  check("последний ход: фон — своя сцена (четвёртого хода), без старых слоёв под ним",
    screen().top === "b" && screen().bg === url("scene_4.png") && screen().topOpacity === "1" && screen().lowOpacity === "0", screen());
  $("#vn-choices").children[0].onclick();
  check("выбор в новелле: закрывает её и нажимает кнопку чата",
    $("#vn-overlay").hidden === true && CHOICES[0].clicked === 1, [$("#vn-overlay").hidden, CHOICES[0].clicked]);
  $("#vn-overlay").hidden = false;

  ui.vnPrev(); settle();
  check("ход назад: текст третьего хода, помечен как история, вместо выборов — «Вернуться к последнему ходу»",
    shown().text === "Брод." && shown().hist === "history" && shown().count === "ход 3 из 4"
    && shown().choices.join("|") === "Вернуться к последнему ходу" && shown().prev === false && shown().next === false, shown());
  check("у хода нет своей сцены: фон — последняя сцена более раннего хода",
    screen().bg === url("scene_2.png") && screen().top === "a" && screen().topOpacity === "1" && screen().lowOpacity === "0", screen());

  const loadsBefore = loads.length;
  ui.vnPrev();
  check("второй ход: своя сцена — та же картинка, что уже на экране: без перезагрузки и анимации",
    shown().text === "Лес." && ui._vnBgSrc.endsWith("scene_2.png") && loads.length === loadsBefore && frames.length === 0,
    { s: shown(), loads: loads.length, loadsBefore, frames: frames.length });

  ui.vnPrev(); settle();
  check("первый ход: раньше сцен не было — как прежде, последняя прочая картинка (портрет)",
    shown().text === "Таверна." && shown().count === "ход 1 из 4" && shown().prev === true && shown().next === false
    && screen().bg === url("portrait_1.png") && screen().top === "b" && screen().topOpacity === "1" && screen().lowOpacity === "0", { s: screen(), sh: shown() });
  ui.vnPrev();
  check("в начале истории дальше не листается", shown().count === "ход 1 из 4", shown());

  ui.vnNext(); ui.vnNext();
  check("вперёд: снова третий ход", shown().text === "Брод." && shown().count === "ход 3 из 4", shown());
  $("#vn-choices").children[0].onclick();
  check("«Вернуться к последнему ходу»: последний ход, выборы на месте, пометка истории снята",
    shown().text === "Замок." && shown().hist === "" && shown().count === "ход 4 из 4" && shown().choices.length === 3, shown());
  check("снова свой фон последнего хода", screen().bg === url("scene_4.png"), screen());

  openAt(game(), 2);
  $("#vn-overlay").hidden = true;
  ui.openVN();
  check("закрыли и открыли снова: с последнего хода, не там, где листали", shown().count === "ход 4 из 4" && shown().hist === "", shown());
  ui.vnPrev(); ui.vnPrev();
  ui.game = game(STORY.map((m) => ({ ...m })), IMAGES.map((x) => ({ ...x })));   // партию перечитали (боковое сохранение)
  ui.updateVN();
  check("партию перечитали — место в истории не потеряно", shown().text === "Лес." && shown().count === "ход 2 из 4", shown());
  ui.game = game([...STORY, user("д", "u5"), msg("Башня.", "20:05")], IMAGES);
  ui.updateVN();
  check("пришёл новый ход, пока листали историю: показан новый ход",
    shown().text === "Башня." && shown().count === "ход 5 из 5" && shown().hist === "", shown());
  check("у нового хода сцены ещё нет: фон — последняя сцена более раннего хода", screen().bg === url("scene_4.png"), screen());

  // ---------- кросс-фейд ----------
  reset(game()); ui.openVN(); settle();
  check("первый фон: слой b поверх и непрозрачен, слой a пуст и скрыт",
    screen().top === "b" && screen().bg === url("scene_4.png") && screen().topOpacity === "1" && screen().lowOpacity === "0", screen());
  ui.vnPrev();            // третий ход: фон — сцена второго
  const a1 = layer("a"), b1 = layer("b");
  check("смена фона: новый слой выше и с новой картинкой, но до кадра прозрачен — старый виден целиком",
    a1.zIndex === "2" && b1.zIndex === "1" && a1.backgroundImage === url("scene_2.png") && a1.opacity === "0" && b1.opacity === "1",
    { a: a1, b: b1 });
  runFrames();
  check("смена фона: после кадра новый слой проявляется, старый держится до конца проявления",
    a1.opacity === "1" && b1.opacity === "1" && timers[timers.length - 1].ms === 900, { a: a1, b: b1, timers: timers.map((t) => t.ms) });
  runTimers();
  check("смена фона: проявление кончилось — старый слой скрыт", a1.opacity === "1" && b1.opacity === "0", { a: a1, b: b1 });

  reset(game()); ui.openVN(); settle();
  IMG.mode = "hang";
  ui.vnPrev();            // картинка второго хода «висит»
  check("картинка ещё грузится: прежний фон остаётся на экране целиком",
    screen().top === "b" && screen().bg === url("scene_4.png") && screen().topOpacity === "1" && frames.length === 0, screen());
  loads[loads.length - 1].onload(); settle();
  check("картинка загрузилась: новый слой проявился и закрыл старый",
    screen().top === "a" && screen().bg === url("scene_2.png") && screen().topOpacity === "1" && screen().lowOpacity === "0", screen());

  reset(game()); ui.openVN(); settle();
  IMG.mode = "hang";
  ui.vnPrev();
  runTimers();            // загрузка затянулась дольше 2,5 с
  check("картинка не грузится дольше 2,5 с: смена не застревает, прежний фон не держится вечно",
    layer("a").backgroundImage === url("scene_2.png") && frames.length === 1 && timers.length === 0,
    { a: layer("a"), frames: frames.length, timers: timers.map((t) => t.ms) });
  runFrames();
  check("…новый слой проявился и без загрузки", layer("a").opacity === "1", layer("a"));

  reset(game()); ui.openVN(); settle();
  IMG.mode = "fail";
  ui.vnPrev(); runFrames();
  check("картинка не загрузилась (ошибка): слой всё равно сменяется",
    layer("a").opacity === "1" && layer("a").backgroundImage === url("scene_2.png"), layer("a"));

  reset(game()); ui.openVN(); settle();
  IMG.mode = "hang";
  ui.vnPrev();            // третий ход: картинка грузится…
  const stale = loads[loads.length - 1];
  IMG.mode = "ok";
  ui.vnLatest();          // …а игрок вернулся на последний ход: его картинка уже в кэше
  settle();
  const mid = screen();
  stale.onload();         // поздняя загрузка отменённой картинки
  check("поздняя загрузка отменённой картинки не перебивает текущий фон",
    mid.top === "a" && mid.bg === url("scene_4.png") && JSON.stringify(screen()) === JSON.stringify(mid), { mid, now: screen() });

  // ---------- без своих сцен ----------
  openAt(game(STORY, []), 0); settle();
  check("картинок нет: фон — прежний градиент", screen().bg === GRAD && screen().topOpacity === "1", screen());
  openAt(game(STORY, [im("scene_old1.png", "scene"), im("portrait_1.png", "portrait"), im("scene_old2.png", "scene")]), 3);
  check("старый сейв без меток: как раньше — последняя сцена у любого хода",
    screen().bg === url("scene_old2.png") && shown().text === "Таверна.", { s: screen(), sh: shown() });
  openAt(game(STORY, [im("scene_old.png", "scene"), im("scene_4.png", "scene", T[3])]), 2);
  const mixed = [screen().bg];
  ui.vnNext(); mixed.push(screen().bg);
  ui.vnNext(); mixed.push(screen().bg);
  check("старый сейв плюс новые сцены: до первой привязанной — прежняя, дальше — своя",
    mixed.join() === [url("scene_old.png"), url("scene_old.png"), url("scene_4.png")].join(), mixed);

  const same = [user("а", "u1"), msg("Раунд.", "20:01"), msg("Мастер.", "20:01"), msg("Дальше.", "20:02")];
  openAt(game(same, [im("scene_1.png", "scene", "20:01")]), 0);
  const sameBgs = [screen().bg];
  ui.vnPrev(); sameBgs.push(screen().bg);
  ui.vnPrev(); sameBgs.push(screen().bg);
  check("реплики одной секунды (раунд мультиплеера): сцена принадлежит последней из них",
    sameBgs.join() === [url("scene_1.png"), url("scene_1.png"), GRAD].join(), sameBgs);
  openAt(game(STORY, [im("scene_x.png", "scene", "19:59"), im("scene_4.png", "scene", T[3])]), 1);
  check("сцена чужого хода (реплику удалили) фоном не служит", screen().bg === GRAD, screen());

  openAt(game([msg("Единственный ход.", T[0], { interrupted: true })], []), 0);
  check("один ход: листать нечего, пейджер скрыт; оборванная реплика с пометкой, как раньше",
    shown().nav === true && $("#vn-text").children.some((c) => c.className === "vncut" && /оборван/.test(c.textContent)), shown());

  reset({ id: GID, messages: [{ role: "system", content: "Начало." }], images: [] });
  ui.openVN();
  check("мастер ещё ничего не рассказал: новелла не открывается, спокойное уведомление",
    $("#vn-overlay").hidden === true && toasts.length === 1 && toasts[0][1] === "info", toasts);

  // ---------- разметка, стили, клавиатура ----------
  const vn = html.slice(html.indexOf('<div id="vn-overlay"'), html.indexOf("</div>", html.indexOf('class="vn-input"')));
  check("разметка: фон из двух слоёв, пейджер с кнопками назад/вперёд",
    /<div class="vn-bg" id="vn-bg"><div class="vn-layer" id="vn-bg-a"><\/div><div class="vn-layer" id="vn-bg-b"><\/div><\/div>/.test(vn) &&
    /<div class="vn-nav" id="vn-nav" hidden>/.test(vn) && /data-onclick="vnPrev"/.test(vn) && /id="vn-count"/.test(vn) &&
    /data-onclick="vnNext"/.test(vn), vn.slice(0, 700));
  check("стили: слои фона сменяются прозрачностью, у пейджера, счётчика и истории есть правила",
    /\.vn-layer\s*\{[^}]*transition:\s*opacity/.test(css) && /\.vn-nav\s*\{/.test(css) && /\.vn-count\s*\{/.test(css) &&
    /\.vn-text\.history\s*\{/.test(css));
  const keyAt = src.indexOf("// стрелки");
  const key = keyAt < 0 ? "" : src.slice(keyAt, keyAt + 900);
  check("стрелки влево и вправо листают ходы: только при открытой новелле, не в поле ввода и не под другим слоем",
    /e\.key !== "ArrowLeft" && e\.key !== "ArrowRight"/.test(key) && /#vn-overlay"\)\.hidden/.test(key) &&
    /INPUT\|TEXTAREA/.test(key) && /#dialog"\)\.hidden \|\| !\$\("#lightbox"\)\.hidden/.test(key) &&
    /e\.key === "ArrowLeft"\) ui\.vnPrev\(\); else ui\.vnNext\(\);/.test(key), key);
  check("прежний «последний рисунок любой сцены» убран — у фона один хозяин, ход", !src.includes("_lastSceneSrc"));

  console.log(fails ? `\nПРОВАЛОВ: ${fails}` : "\nВсе проверки пройдены");
  process.exit(fails ? 1 : 0);
})();
