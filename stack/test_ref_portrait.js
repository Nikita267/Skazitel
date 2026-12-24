// Опорный портрет героя на клиенте (сцена 3, пункт 3): в просмотре картинки — кнопка «Сделать
// опорным портретом героя» / «убрать», в галерее — бейдж «опора». Серверная часть —
// stack/test_ref_portrait.py. Запуск: node stack/test_ref_portrait.js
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

const makeEl = () => {
  const el = { className: "", children: [], hidden: false, title: "", src: "", value: "", _text: "", append(...n) { this.children.push(...n); } };
  Object.defineProperty(el, "textContent", { get() { return el._text; }, set(v) { el._text = String(v); if (el._text === "") el.children.length = 0; } });
  return el;
};
const nodes = {};
const $ = (sel) => (nodes[sel] ||= makeEl());
const calls = [];
let answer = null;
const toasts = [];
const rerenders = [];
const api = { req: async (method, url, body) => { calls.push([method, url, body]); return answer(method, url, body); } };
const ui = vm.runInContext("({" + ["  openLightbox(src, file = \"\") {", "  closeLightbox() {", "  _renderLightboxRef() {",
  "  async refPortraitToggle() {"].map(cut).join(",\n") + ",\n  toast(text, kind) { __toast(text, kind); }})",
  vm.createContext({ $, api, __toast: (text, kind) => toasts.push([text, kind]) }));
ui.renderGallery = () => rerenders.push("gallery");
const REF = "portrait_120000_ab12cd.png";
const reset = (g = { id: "game11111111", ref_portrait: null, images: [] }) => {
  calls.length = 0; toasts.length = 0; rerenders.length = 0; answer = null; ui.game = g; ui._lightboxFile = "";
};
const btn = () => $("#lightbox-ref");

(async () => {
  // ---------- просмотр картинки ----------
  reset();
  ui.openLightbox("/images/game11111111/" + REF, REF);
  check("просмотр: открыт с именем файла — кнопка предлагает сделать опорным",
    ui._lightboxFile === REF && btn().hidden === false && btn().textContent === "Сделать опорным портретом героя" &&
    /портрет/i.test(btn().title) && /сцен/i.test(btn().title), [ui._lightboxFile, btn().hidden, btn().textContent, btn().title]);
  ui.openLightbox("/images/game11111111/npc_1.png");
  check("просмотр картинки НПС (имени файла нет) — кнопки опоры нет", btn().hidden === true && ui._lightboxFile === "", btn().hidden);
  reset({ id: "game11111111", ref_portrait: REF, images: [] });
  ui.openLightbox("/images/game11111111/" + REF, REF);
  check("просмотр: это уже опора — кнопка предлагает убрать", btn().textContent.startsWith("Это опорный портрет героя") && btn().hidden === false, btn().textContent);
  ui.closeLightbox();
  check("просмотр закрыт — имя файла забыто", ui._lightboxFile === "", ui._lightboxFile);

  // ---------- назначение и снятие ----------
  reset();
  ui.openLightbox("/images/game11111111/" + REF, REF);
  answer = (method, url, body) => ({ ref_portrait: body.file || null });
  await ui.refPortraitToggle();
  check("назначить: PUT с именем файла, опора сохраняется в игре, галерея перерисована — бейдж «опора»",
    calls.length === 1 && calls[0][0] === "PUT" && calls[0][1] === "/api/games/game11111111/ref-portrait" &&
    calls[0][2].file === REF && ui.game.ref_portrait === REF && rerenders.join() === "gallery", [calls, rerenders]);
  check("назначить: игроку сказано, что опора касается портретов, а сцены — нет",
    toasts.length === 1 && toasts[0][1] === "ok" && /портрет/i.test(toasts[0][0]) && /сцен/i.test(toasts[0][0]), toasts);
  check("назначить: кнопка тут же сменилась на «убрать»", btn().textContent.startsWith("Это опорный портрет героя"), btn().textContent);
  reset();
  await ui.refPortraitToggle();
  check("просмотр не открыт — ничего не происходит", calls.length === 0, calls);

  reset({ id: "game11111111", ref_portrait: REF, images: [] });
  ui.openLightbox("/images/game11111111/" + REF, REF);
  answer = (method, url, body) => ({ ref_portrait: body.file || null });
  await ui.refPortraitToggle();
  check("снять: PUT с пустым именем, опора сброшена спокойным уведомлением",
    calls[0][2].file === "" && ui.game.ref_portrait === null && toasts[0][1] === "info" && btn().textContent === "Сделать опорным портретом героя",
    [calls, toasts, btn().textContent]);

  reset();
  ui.openLightbox("/images/game11111111/" + REF, REF);
  answer = () => { throw Object.assign(new Error("картинка не найдена в этой партии"), { status: 404 }); };
  await ui.refPortraitToggle();
  check("сбой сервера: ошибка уведомлением, состояние игры не изменилось, без перерисовки",
    toasts.length === 1 && toasts[0][1] === "err" && ui.game.ref_portrait === null && rerenders.length === 0, [toasts, rerenders]);

  // ---------- галерея и разметка ----------
  const gallery = cut("  renderGallery() {");
  check("галерея: клик передаёт имя файла в просмотр; у опорной картинки бейдж «опора»",
    gallery.includes("this.openLightbox(b.querySelector(\"img\").src, im.file)") &&
    /im\.file === this\.game\.ref_portrait \? `<span class="gref"[^`]*>/.test(gallery), gallery.slice(gallery.indexOf("b.innerHTML"), gallery.indexOf("b.innerHTML") + 420));
  const gen = cut("  async genImage(mode, promptText, silent) {");
  check("свежая картинка открывается в просмотре тоже с именем файла — опорой можно сделать сразу",
    gen.includes("this.openLightbox(`/images/${gid}/${meta.file}`, meta.file)"), gen.slice(gen.indexOf("openLightbox") - 20, gen.indexOf("openLightbox") + 70));
  const lb = html.slice(html.indexOf('<div id="lightbox"'), html.indexOf("</div>", html.indexOf('<div id="lightbox"')));
  check("разметка: кнопка опоры внутри просмотра, по умолчанию скрыта",
    /<button[^>]*id="lightbox-ref"[^>]*data-onclick="refPortraitToggle"[^>]*hidden/.test(lb) ||
    /<button[^>]*data-onclick="refPortraitToggle"[^>]*id="lightbox-ref"[^>]*hidden/.test(lb), lb);
  check("стили: бейдж «опора» в галерее и кнопка в просмотре оформлены",
    /\.gref\s*\{/.test(css) && /\.lightbox-ref\s*\{/.test(css));
  check("картинка в просмотре вписывается в окно (пределы от окна, а не от ячейки сетки) и с кнопкой опоры оставляет ей место",
    /\.lightbox img \{[^}]*max-height: calc\(100vh - 48px\)/.test(css) &&
    /\.lightbox:has\(\.lightbox-ref:not\(\[hidden\]\)\) img \{[^}]*max-height: calc\(100vh - 124px\)/.test(css));

  console.log(fails ? `\nПРОВАЛОВ: ${fails}` : "\nВсе проверки пройдены");
  process.exit(fails ? 1 : 0);
})();
