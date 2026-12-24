// Отказ без ошибки на клиенте: галочка «отказ внешней модели — запасной ветке»
// в блоке смешанного режима мастера, читается с сервера и уходит с прочими флагами.
// Серверная часть (буфер начала ответа, эвристика) — stack/test_refusal.py.
// Запуск: node stack/test_refusal.js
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

const open = cut("  async openSettings() {");
const save = cut("  async saveSettings() {");
check("настройки: галочка читается с сервера",
  open.includes('$("#set-refusal").checked = !!s.external_refusal_fallback'));
const flagsAt = save.indexOf('"/api/settings/flags"');
check("настройки: галочка уходит вместе с флагом авто-портретов — тем же запросом flags",
  flagsAt > 0 && save.indexOf('external_refusal_fallback: $("#set-refusal").checked') > flagsAt
  && save.indexOf('auto_npc_portraits: $("#set-npc").checked') < save.indexOf('external_refusal_fallback: $("#set-refusal").checked')
  && save.indexOf('auto_npc_portraits: $("#set-npc").checked') > flagsAt);

function block(id, nextId) {
  const a = html.indexOf(`<div id="${id}"`);
  const b = html.indexOf(`<div id="${nextId}"`, a);
  return a < 0 || b < 0 ? "" : html.slice(a, b);
}
const hybrid = block("prov-text-hybrid", "img-external");
const external = block("prov-external", "prov-text-hybrid");
check("разметка: галочка — в блоке смешанного режима мастера (виден только с ним: запасная ветка есть лишь там)",
  hybrid.length > 0 && hybrid.includes('type="checkbox" id="set-refusal"') && !external.includes("set-refusal"),
  hybrid.length);
check("разметка: подпись говорит, что это про отказ внешней модели",
  /id="set-refusal">Отказ внешней модели — запасной ветке</.test(html));
check("разметка: подсказка честно называет это эвристикой",
  hybrid.includes("эвристика, не гарантия") && hybrid.includes("не могу помочь"));
check("разметка: галочка в строке-флажке, как прочие флажки настроек (класс есть в стилях)",
  /<label class="checkline"><input type="checkbox" id="set-refusal">/.test(html));

console.log(fails ? "\nПРОВАЛОВ: " + fails : "\nВсе проверки пройдены");
process.exit(fails ? 1 : 0);
