// Статическая целостность интерфейса: иконки, обработчики, id, CSS-классы.
// Запуск: node stack/test_static.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const dir = path.join(__dirname, "..", "app", "static");
const html = fs.readFileSync(path.join(dir, "index.html"), "utf8");
const js = fs.readFileSync(path.join(dir, "app.js"), "utf8");
const camp = fs.readFileSync(path.join(dir, "campaign.js"), "utf8");
const assets = [...html.matchAll(/(?:src|href)="\/([\w-]+\.(?:js|css))\?v=(\d+)"/g)];
const modules = assets.map(m=>m[1]).filter(x=>x.endsWith(".js") && !["app.js","icons.js","campaign.js"].includes(x));
const extra = modules.map(f=>fs.readFileSync(path.join(dir,f),"utf8")).join("\n");
const all = [js,camp,extra].join("\n");
const css = assets.filter(m=>m[1].endsWith(".css")).map(m=>fs.readFileSync(path.join(dir,m[1]),"utf8")).join("\n");
const iconsSrc = fs.readFileSync(path.join(dir, "icons.js"), "utf8");

let fails = 0;
function report(name, problems) {
  const list = problems.filter(Boolean);
  if (list.length) fails++;
  console.log((list.length ? " FAIL " : "  ok  ") + name + (list.length ? "\n        " + list.join(", ") : ""));
}

/* ---------- 1. иконки ---------- */
report("общая версия статики",new Set(assets.map(m=>m[2])).size === 1 ? [] : ["смешаны версии"]);
for (const file of modules) {
  const name=file.slice(0,-3)+"Screen";
  report("подключён модуль "+file, js.includes("Object.assign(ui, "+name+");") && html.indexOf("/"+file+"?")<html.indexOf("/app.js?") ? [] : [name]);
  new vm.Script(fs.readFileSync(path.join(dir,file),"utf8"));
}
const sandbox = { window: {} };
vm.runInNewContext(iconsSrc, sandbox);
const ICONS = sandbox.window.IC;
const ic = sandbox.window.ic;

// (а) каждая иконка набора — это тело svg с хотя бы одной фигурой
{
  const bad = [];
  for (const [name, body] of Object.entries(ICONS)) {
    const hasShape = /<(path|circle|rect|line|polyline|polygon)\b/.test(String(body));
    if (!hasShape) bad.push(name);
  }
  report("каждая иконка набора содержит фигуру", bad);
}
// (б) ic(name) возвращает svg ровно с этим телом
{
  const bad = [];
  for (const name of Object.keys(ICONS)) {
    const out = String(ic(name));
    if (!out.startsWith("<svg") || !out.includes(String(ICONS[name])) || !out.endsWith("</svg>")) bad.push(name);
  }
  report("ic(name) оборачивает тело в <svg>", bad);
}
// (в) какие имена иконок реально запрашивает код — точечные, а не «любое слово в кавычках»
const usedIcons = new Set();
for (const m of html.matchAll(/data-ic="(\w+)"/g)) usedIcons.add(m[1]);
for (const m of all.matchAll(/\bic\(\s*["'](\w+)["']/g)) usedIcons.add(m[1]);          // ic("name"…
for (const m of all.matchAll(/\bic\([a-zA-Z_.?]+\s*\?\s*["'](\w+)["']\s*:\s*["'](\w+)["']/g)) { // ic(cond ? "a" : "b")
  usedIcons.add(m[1]); usedIcons.add(m[2]);
}
for (const m of js.matchAll(/^\s*(\w+):\s*\{\s*icon:\s*["'](\w+)["']/gm)) usedIcons.add(m[2]);      // MODE_META
const si = js.match(/const SETTING_ICONS\s*=\s*\{([^}]*)\}/);
if (si) for (const m of si[1].matchAll(/:\s*["'](\w+)["']/g)) usedIcons.add(m[1]);
report("все используемые иконки есть в наборе (" + usedIcons.size + " имён)", [...usedIcons].filter((n) => !ICONS[n]));

/* ---------- 2. эмодзи ---------- */
{
  const emoji = [...(html + all).matchAll(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{2B00}-\u{2BFF}\u{2190}-\u{21FF}\u{25A0}-\u{25FF}]/gu)];
  report("в разметке и коде не осталось эмодзи/псевдографики", emoji.map((m) => m[0] + " U+" + m[0].codePointAt(0).toString(16).toUpperCase()));
}

/* ---------- 3. обработчики -> методы ui ---------- */
const delegationAt = js.indexOf("// ================= делегирование событий");
const uiSrc = js.slice(js.indexOf("const ui = {"), delegationAt);
// экран кампании — отдельный объект в campaign.js; он обязан быть приобщён к ui сразу после объекта ui
if (!/Object\.assign\(ui, campaignScreen\);/.test(js.slice(delegationAt - 120, delegationAt))) {
  console.log(" FAIL экран кампании не приобщён к ui: нет Object.assign(ui, campaignScreen) после объекта ui\n");
  fails++;
}
const campSrc = camp.slice(camp.indexOf("const campaignScreen = {"));
const methodNames = [...(uiSrc + "\n" + campSrc + "\n" + extra).matchAll(/^\s{2}(?:async\s+)?(\w+)\(/gm)].map((m) => m[1]);
const methods = new Set(methodNames);
report("модули не затирают методы ui", methodNames.filter((name,i)=>methodNames.indexOf(name)!==i));
const handlers = new Set();
for (const m of html.matchAll(/data-on(?:click|change)="(\w+)"/g)) handlers.add(m[1]);
for (const m of all.matchAll(/data-on(?:click|change)=\\?"(\w+)/g)) handlers.add(m[1]);
report("каждый обработчик указывает на существующий метод ui (" + handlers.size + ")", [...handlers].filter((h) => !methods.has(h)));

/* ---------- 3b. кнопки без действия ----------
   Каждая <button> в статической разметке должна иметь привязку:
   data-onclick / data-onchange / type="submit", либо динамическую привязку в app.js
   (onclick в dialog() / addEventListener) — такие перечислены явно.
   Ловит «кнопка выглядит живой, но клик ничего не делает». */
{
  const DYNAMIC = new Set(["dlg-ok", "dlg-cancel", "btn-key-eye", "btn-img-key-eye"]); // привязываются в app.js
  const dynamicMissing = [...DYNAMIC].filter((id) => !new RegExp(`id="${id}"`).test(html));
  report("кнопки из списка динамических существуют в разметке", dynamicMissing);
  const jsBindsDynamic = ["dlg-ok", "dlg-cancel", "btn-key-eye", "btn-img-key-eye"]
    .every((id) => new RegExp(`getElementById\\("${id}"\\)|\\$\\("#${id}"\\)`).test(js));
  report("динамические кнопки действительно привязываются в app.js", jsBindsDynamic ? [] : ["нет привязки в app.js"]);
  const bare = [...html.matchAll(/<button\b([^>]*)>/g)].map((m) => m[1]).filter((attrs) => {
    if (/data-on(?:click|change)=/.test(attrs)) return false;
    if (/type="submit"/i.test(attrs)) return false;
    const id = (attrs.match(/id="([\w-]+)"/) || [])[1];
    return !DYNAMIC.has(id);
  });
  report("у каждой кнопки разметки есть действие", bare.map((a) => {
    const id = (a.match(/id="([\w-]+)"/) || [])[1];
    return id || "(кнопка без id): " + a.trim().slice(0, 50);
  }));
}

/* ---------- 4. статические id ---------- */
const htmlIds = new Set([...html.matchAll(/\sid="([\w-]+)"/g)].map((m) => m[1]));
report("в разметке нет дублей id", (() => {
  const all = [...html.matchAll(/\sid="([\w-]+)"/g)].map((m) => m[1]);
  return [...new Set(all.filter((id, i) => all.indexOf(id) !== i))];
})());
{
  // только ПОЛНЫЕ литеральные id: $("#x"), getElementById("x"), querySelector("#x").
  // Обрывки шаблонов ("#diag-" + kind) не считаются: имя не может заканчиваться дефисом.
  const isFullId = (id) => /[a-z0-9]$/.test(id);
  const usedIds = new Set();
  const dynamicIds = new Set([...extra.matchAll(/\sid="([\w-]+)"/g)].map(m=>m[1]));
  for (const m of all.matchAll(/\$\(\s*"#([\w-]+)"/g)) usedIds.add(m[1]);
  for (const m of all.matchAll(/getElementById\(\s*"([\w-]+)"/g)) usedIds.add(m[1]);
  for (const m of all.matchAll(/querySelector\(\s*"#([\w-]+)"/g)) usedIds.add(m[1]);
  const fragments = [...usedIds].filter((id) => !isFullId(id));
  report("id из кода существуют в разметке (" + usedIds.size + ")", [...usedIds].filter((id) => isFullId(id) && !htmlIds.has(id) && !dynamicIds.has(id)));
  // а для шаблонных — проверяем, что при подстановке реальных значений id существует
  const diagBad = ["server", "llm", "sd"].filter((k) => !htmlIds.has("diag-" + k));
  report("id, собираемые из шаблона (#diag-…), существуют", diagBad.map((k) => "#diag-" + k));
  const screenBad = ["menu", "setup", "char", "game", "join", "campaign"].filter((s) => !htmlIds.has("screen-" + s));
  report("id экранов (screen-…) существуют", screenBad.map((s) => "screen-" + s));
  report("фрагменты-префиксы учтены и не являются забытыми id (инфо)", fragments.filter((f) => !["diag-", "screen-"].includes(f)));
}

/* ---------- 5. CSS-классы ---------- */
// классы, для которых есть правило в CSS
const cssClasses = new Set();
{
  const noComments = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const noStrings = noComments.replace(/url\((["']?)[^)]*\1\)/g, "url()");
  for (const m of noStrings.matchAll(/\.([a-zA-Z_][\w-]*)/g)) cssClasses.add(m[1]);
}
// классы, которые реально ставятся в разметке и коде
const usedClasses = new Set();
for (const m of html.matchAll(/class="([^"]+)"/g)) m[1].split(/\s+/).forEach((c) => c && usedClasses.add(c));
// className = "..." | class = "..."  (литерал без ${…})
for (const m of all.matchAll(/\bclass(?:Name)?\s*=\s*(["'`])((?:(?!\$\{)[^"'\`])*)\1/g)) m[2].split(/\s+/).forEach((c) => c && usedClasses.add(c));
// class="…" внутри template-литералов: берём только те куски атрибута, где нет ${…}
for (const m of all.matchAll(/class="([^"]*)"/g)) {
  if (m[1].includes("${")) continue;
  m[1].split(/\s+/).forEach((c) => c && usedClasses.add(c));
}
// classList.add("x") / toggle("x", …) / remove("x") / contains("x"):
// имя класса — ТОЛЬКО первый аргумент; у toggle второй аргумент — булево выражение,
// из него имён классов брать нельзя (туда попадают обрывки вроде "screen-" + id)
for (const m of all.matchAll(/classList\.(?:add|toggle|remove|contains)\(\s*(["'])([\w-]+)\1/g)) usedClasses.add(m[2]);
// классы-состояния, которые код ставит через интерполяцию в class="… ${…}"
for (const c of ["fail", "low", "warn", "crit", "off", "done", "failed", "editing", "show", "ok", "err", "info",
  "empty", "last", "on", "danger", "primary", "active", "muted", "wide", "grow", "inline", "system", "user", "ai", "rollmsg",
  "up", "down"]) usedClasses.add(c);
// Базовые классы, которые ставятся на элемент вместе с состоянием и потому
// встречаются в коде только внутри интерполяций (class="portrait ${…}",
// class="quest ${…}", class="cube ${…}"). Перечислены явно: если добавить в CSS
// мёртвый класс, проверка ниже его увидит.
for (const c of ["portrait", "quest", "cube", "ic", "msg", "loree", "swipebar", "comp"]) usedClasses.add(c);

report("классы из разметки/кода имеют стили", [...usedClasses].filter((c) => !cssClasses.has(c)));
report("в CSS нет правил для классов, которых нет в коде", [...cssClasses].filter((c) => !usedClasses.has(c)));

/* ---------- 6. настройки провайдеров ---------- */
{
  // радио режимов: у мастера (prov) и художника (imgprov) ровно local/external/hybrid
  const byName = {};
  for (const m of html.matchAll(/name="(prov|imgprov)"[^>]*value="(\w+)"/g)) (byName[m[1]] = byName[m[1]] || []).push(m[2]);
  const bad = [];
  for (const n of ["prov", "imgprov"]) {
    const got = byName[n] || [];
    if (got.length !== 3 || ["local", "external", "hybrid"].some((v) => !got.includes(v)))
      bad.push(`${n}: [${got.join(", ")}]`);
  }
  report("радио режимов содержат local/external/hybrid (мастер и художник)", bad);
}
{
  // селекты приоритета гибрида: ровно external и local
  const bad = [];
  for (const id of ["set-text-primary", "set-img-primary"]) {
    const start = html.indexOf(`id="${id}"`);
    const chunk = start >= 0 ? html.slice(start, html.indexOf("</select>", start)) : "";
    const vals = [...chunk.matchAll(/<option value="(\w+)"/g)].map((m) => m[1]).sort().join(",");
    if (vals !== "external,local") bad.push(`${id}: [${vals}]`);
  }
  report("селекты приоритета содержат external и local", bad);
}
{
  // data-arg кнопок применения и диагностики — из допустимых множеств
  const bad = [];
  for (const m of html.matchAll(/data-onclick="applyProvider" data-arg="(\w+)"/g))
    if (!["text", "image"].includes(m[1])) bad.push("applyProvider:" + m[1]);
  for (const m of html.matchAll(/data-onclick="diag" data-arg="(\w+)"/g))
    if (!["server", "llm", "sd"].includes(m[1])) bad.push("diag:" + m[1]);
  report("data-arg применения/диагностики из допустимых множеств", bad);
}

console.log(fails ? "\nПРОВАЛОВ: " + fails : "\nВсе проверки пройдены");
console.log(`(иконок в наборе: ${Object.keys(ICONS).length}, используется: ${usedIcons.size}, обработчиков: ${handlers.size}, классов: ${usedClasses.size})`);
process.exit(fails ? 1 : 0);
