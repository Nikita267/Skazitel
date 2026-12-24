// Сбойный ход на клиенте: что уцелело, решает сверка с сервером, а не догадки.
// Проверяется решение _afterFailedTurn (app.js): вернуть действие в поле ввода,
// подсказать про «Продолжить» или показать только причину.
// Запуск: node stack/test_interrupted.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "..", "app", "static", "app.js"), "utf8");
const start = src.indexOf("  _afterFailedTurn(url, userText, nBefore, sentFrom, detail) {");
const end = src.indexOf("  async consumeSSE(resp, onEvent) {");
if (start < 0 || end < 0 || end <= start) { console.error("не найден блок _afterFailedTurn"); process.exit(2); }
const method = src.slice(start, end).trim().replace(/,$/, "");
const grewStart = src.indexOf("  _replyGrew(nBefore, lastText) {");
const grewEnd = src.indexOf("  // Сбойный ход сверен с сервером");   // комментарий перед следующим методом
if (grewStart < 0 || grewEnd < 0 || grewEnd <= grewStart || grewStart >= start) { console.error("не найден блок _replyGrew"); process.exit(2); }
const grewMethod = src.slice(grewStart, grewEnd).trim().replace(/,$/, "");

const ctx = { fits: 0, vnFits: 0, fitAction: () => { ctx.fits++; }, fitVnAction: () => { ctx.vnFits++; } };
vm.createContext(ctx);
const decide = vm.runInContext("({" + method + "})._afterFailedTurn", ctx);
const replyGrew = vm.runInContext("({" + grewMethod + "})._replyGrew", ctx);

let fails = 0;
const check = (name, got, want) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) fails++;
  console.log((ok ? "  ok  " : " FAIL ") + name + (ok ? "" : "\n        Got:  " + JSON.stringify(got) + "\n        Want: " + JSON.stringify(want)));
};

// серверская история: пролог + (ход что-то записал?)
const game = (msgs, master) => ({ messages: msgs, master_mode: master || "ai" });
// -> { toasts: [[kind, text]], fits, vnFits }: что сказал клиент и какое поле подогнал по высоте
const run = (g, url, userText, nBefore, box, detail = "нет связи") => {
  ctx.fits = 0; ctx.vnFits = 0;
  const toasts = [];
  decide.call({ game: g, toast: (text, kind) => toasts.push([kind, text]) }, url, userText, nBefore, box, detail);
  return { toasts, fits: ctx.fits, vnFits: ctx.vnFits };
};
const box = (value, id = "action") => ({ id, value });
const CUT = { role: "assistant", content: "обрывок", interrupted: true };
const PLAIN = { role: "assistant", content: "целый ответ" };

// 1) мастер не ответил вовсе: ход не записан — действие возвращается в поле
let b = box("");
let out = run(game([{ role: "assistant" }]), "/api/games/x/turn", "иду в таверну", 1, b);
check("не ответил: действие вернулось в поле ввода", [b.value, out.fits], ["иду в таверну", 1]);
check("не ответил: уведомление объясняет возврат", out.toasts[0][1].startsWith("Мастер не ответил — действие возвращено в поле ввода."), true);
check("не ответил: причина сбоя — в скобках", out.toasts[0][1].endsWith("(нет связи)"), true);
check("не ответил: уведомление об ошибке", out.toasts[0][0], "err");

// 2) за время хода игрок успел набрать новое — его текст не затирается
b = box("новое действие");
run(game([{ role: "assistant" }]), "/api/games/x/turn", "иду", 1, b);
check("не ответил: набранное за время хода сохранено", b.value, "иду\nновое действие");

// 3) действие ушло из новеллы — туда и возвращается
b = box("", "vn-action");
out = run(game([{ role: "assistant" }]), "/api/games/x/turn", "иду", 1, b);
check("не ответил: возврат в поле новеллы", [b.value, out.vnFits, out.fits], ["иду", 1, 0]);

// 4) обрывок сохранён: действие не возвращается, подсказка про «Продолжить»
b = box("");
out = run(game([{ role: "assistant" }, { role: "user" }, CUT]), "/api/games/x/turn", "иду", 1, b);
check("обрывок сохранён: поле ввода не тронуто", [b.value, out.fits], ["", 0]);
check("обрывок сохранён: подсказка про «Продолжить»", out.toasts[0][1].startsWith("Ответ оборван, но обрывок сохранён — нажмите «Продолжить» у него."), true);

// 5) режим «вы ведёте»: реплику героя не продолжают — правят или перегенерируют
out = run(game([{ role: "assistant" }, { role: "user" }, CUT], "human"), "/api/games/x/master-turn", "сцена", 1, box(""));
check("мастер-режим: подсказка про правку и перегенерацию", out.toasts[0][1].startsWith("Реплика героя оборвана, но сохранена — отредактируйте"), true);
b = box("");
out = run(game([{ role: "assistant" }], "human"), "/api/games/x/master-turn", "сцена", 1, b);
check("мастер-режим: без реплики сцена возвращена в поле", [b.value, out.toasts[0][1].startsWith("Герой не ответил")], ["сцена", true]);

// 6) сбой свайпа: прежний ответ на месте, в поле ничего не подкладывается
b = box("");
out = run(game([{ role: "assistant" }]), "/api/games/x/regenerate", undefined, 1, b);
check("сбой свайпа: поле пусто, прежний ответ остался", [b.value, out.fits, out.toasts[0][1].startsWith("Другой вариант не получен — прежний ответ остался.")], ["", 0, true]);
// перегенерировали действие, на которое мастер так и не ответил: действие в истории
b = box("");
out = run(game([{ role: "assistant" }, { role: "user" }]), "/api/games/x/regenerate", undefined, 2, b);
check("перегенерация без ответа: действие остаётся в истории", [b.value, out.toasts[0][1].startsWith("Мастер не ответил — действие остаётся в истории")], ["", true]);

// 7) ход записан целиком, сбой случился после (например, в достижениях): только причина
out = run(game([{ role: "assistant" }, { role: "user" }, PLAIN]), "/api/games/x/turn", "иду", 1, box(""), "достижения сломались");
check("ход записан: уведомление — только причина", [out.toasts.length, out.toasts[0][1]], [1, "достижения сломались"]);

// 8) то же действие уже встречалось в истории раньше: решает число сообщений, а не текст
b = box("");
run(game([{ role: "user", content: "иду" }, { role: "assistant" }]), "/api/games/x/turn", "иду", 2, b);
check("сверка по числу сообщений, не по тексту", b.value, "иду");

// 9) «Продолжить» при сбое: написал ли сервер хоть что-то. Пометка «оборван» могла
//    стоять и до запроса — по одной ней судить нельзя (поймано проверкой в браузере)
const grew = (g, nBefore, lastText) => replyGrew.call({ game: g }, nBefore, lastText);
check("Продолжить: реплика не изменилась — ничего не записано", grew(game([CUT]), 1, "обрывок"), false);
check("Продолжить: обрывок стал длиннее — записано", grew(game([{ ...CUT, content: "обрывок и ещё" }]), 1, "обрывок"), true);
check("Продолжить: дописанное отдельным сообщением — записано", grew(game([PLAIN, CUT]), 1, "целый ответ"), true);
check("Продолжить: сервер недоступен (игры нет) — не записано", grew(null, 1, "обрывок"), false);
check("Продолжить: реплику удалили в другой вкладке — не «сохранено»", grew(game([]), 1, "обрывок"), false);
check("Продолжить: реплику правили в другой вкладке — не «сохранено»", grew(game([{ ...CUT, content: "совсем другой текст" }]), 1, "обрывок"), false);

console.log(fails ? "\nПРОВАЛОВ: " + fails : "\nВсе проверки пройдены");
process.exit(fails ? 1 : 0);
