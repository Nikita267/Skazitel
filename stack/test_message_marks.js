// Пометки у сообщений: «изменено» у правленого сообщения. Поле edited сервер
// хранит с давних пор (и ставит его тестом test_interrupted), но в интерфейсе
// оно никак не показывалось. Запуск: node stack/test_message_marks.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "..", "app", "static", "app.js"), "utf8");
const start = src.indexOf("  _editedMark(m) {");
const end = src.indexOf("\n  },", start);
if (start < 0 || end < 0) { console.error("не найден метод _editedMark"); process.exit(2); }
const ctx = {};
vm.createContext(ctx);
const mark = vm.runInContext("({" + src.slice(start, end + 4) + "})._editedMark", ctx);

let fails = 0;
const check = (name, got, want) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) fails++;
  console.log((ok ? "  ok  " : " FAIL ") + name + (ok ? "" : "\n        Got:  " + JSON.stringify(got) + "\n        Want: " + JSON.stringify(want)));
};

check("правленое сообщение: пометка «изменено» с классом medit",
  /^<span class="medit"[^>]*>изменено<\/span>$/.test(mark({ role: "user", content: "правка", edited: true })), true);
check("неправленое сообщение: пометки нет", mark({ role: "user", content: "как было" }), "");
check("нет сообщения: пометки нет", mark(null), "");
check("ложное значение поля: пометки нет", mark({ edited: false }), "");

// связка: шапку сообщения собирает renderMsg — пометка должна ставиться в ней,
// иначе помощник мёртвый (как само поле edited было мёртвым год)
const rs = src.indexOf("  renderMsg(m, idx) {");
const re = src.indexOf("\n  },", rs);
check("renderMsg ставит пометку в шапку сообщения",
  rs > 0 && re > rs && src.slice(rs, re).includes("${this._editedMark(m)}"), true);

console.log(fails ? "\nПРОВАЛОВ: " + fails : "\nВсе проверки пройдены");
process.exit(fails ? 1 : 0);
