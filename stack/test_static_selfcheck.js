// Проверка того, что test_static.js действительно ЛОВИТ дефекты (мета-тест).
// Каждую проверку прогоняем на специально испорченной копии статики.
// Запуск: node stack/test_static_selfcheck.js
"use strict";
const fs = require("fs");
const os = require("os");
const path = require("path");
const { execFileSync, spawnSync } = require("child_process");

const root = path.join(__dirname, "..");
const test = path.join(__dirname, "test_static.js");
const files = ["index.html", "app.js", "campaign.js", "style.css", "icons.js"];
const original = Object.fromEntries(files.map((f) => [f, fs.readFileSync(path.join(root, "app", "static", f), "utf8")]));

// (имя, файл, что испортить, какое слово обязано появиться в выводе теста)
const MUTATIONS = [
  // иконки попадают в код двумя путями — проверяем оба
  ["иконка из JS (ic(…)) отсутствует в наборе", "app.js", (s) => s.replace('ic("sparkles")', 'ic("nosuchicon")'), "есть в наборе"],
  ["иконка из HTML (data-ic) отсутствует в наборе", "index.html", (s) => s.replace('data-ic="send"', 'data-ic="nosuchicon"'), "есть в наборе"],
  ["иконка из MODE_META отсутствует в наборе", "app.js", (s) => s.replace('icon: "dice", name: "Классика"', 'icon: "nosuchicon", name: "Классика"'), "есть в наборе"],
  ["иконка без фигуры", "icons.js", (s) => s.replace(/send: '[^']*'/, "send: ''"), "содержит фигуру"],
  ["эмодзи в разметке", "index.html", (s) => s.replace("Новая партия", "\u2694 Новая партия"), "эмодзи"],
  ["эмодзи в JS", "app.js", (s) => s + '\nui.toast("\uD83C\uDF89");', "эмодзи"],
  ["обработчик без метода", "index.html", (s) => s.replace('data-onclick="showSetup"', 'data-onclick="showSetupX"'), "существующий метод"],
  ["кнопка вообще без действия", "index.html", (s) => s.replace('id="btn-vn" data-onclick="openVN"', 'id="btn-vn"'), "есть действие"],
  ["обработчик в JS-шаблоне без метода", "app.js", (s) => s.replace('data-onclick="patchSheet"', 'data-onclick="patchSheetX"'), "существующий метод"],
  ["id используется, но его нет в разметке", "index.html", (s) => s.replace('id="btn-send"', 'id="btn-send2"'), "существуют в разметке"],
  ["id диагностики из шаблона отсутствует", "index.html", (s) => s.replace('id="diag-llm"', 'id="diag-llm2"'), "#diag-"],
  ["дубль id", "index.html", (s) => s.replace("</body>", '<i id="btn-send"></i></body>'), "дублей id"],
  ["класс без стилей (HTML)", "index.html", (s) => s.replace('class="topbar"', 'class="topbar zzz-unstyled"'), "имеют стили"],
  ["класс без стилей (JS, className = …)", "app.js", (s) => s.replace('bar.className = "swipebar"', 'bar.className = "swipebar zzz-unstyled"'), "имеют стили"],
  ["класс без стилей (JS, class= в шаблоне)", "app.js", (s) => s.replace('class="who"', 'class="who zzz-unstyled"'), "имеют стили"],
  ["класс без стилей (JS, classList.add)", "app.js", (s) => s + '\ndocument.body.classList.add("zzz-unstyled");', "имеют стили"],
  ["мёртвое правило в CSS", "style.css", (s) => s + "\n.zzz-dead { color: red; }\n", "классов, которых нет в коде"],
  // настройки провайдеров
  ["радио режима с кривым значением", "index.html", (s) => s.replace('name="prov" value="hybrid"', 'name="prov" value="banana"'), "радио режимов"],
  ["селект приоритета потерял option", "index.html", (s) => s.replace('<option value="local">Локальная, внешняя — запас</option>', '<option value="banana">x</option>'), "селекты приоритета"],
  ["кривой data-arg у кнопки применения", "index.html", (s) => s.replace('data-onclick="applyProvider" data-arg="text"', 'data-onclick="applyProvider" data-arg="tex"'), "допустимых множеств"],
  ["бейдж внешней картинки без стилей", "style.css", (s) => s.replace(".gext {", ".zzg {"), "имеют стили"],
  // экран кампании живёт во втором файле — те же ловушки обязаны работать и там
  ["иконка из campaign.js отсутствует в наборе", "campaign.js", (s) => s.replace('ic("plus", 14)', 'ic("nosuchicon", 14)'), "есть в наборе"],
  ["обработчик в шаблоне campaign.js без метода", "campaign.js", (s) => s.replace('data-onclick="setCampTab"', 'data-onclick="setCampTabX"'), "существующий метод"],
  ["id из campaign.js без разметки", "campaign.js", (s) => s.replace('$("#camp-legacy")', '$("#camp-legacy2")'), "существуют в разметке"],
  ["класс без стилей (campaign.js)", "campaign.js", (s) => s.replace('class="camp-row"', 'class="camp-row zzz-unstyled"'), "имеют стили"],
];

let caught = 0;
for (const [name, file, mutate, expect] of MUTATIONS) {
  for (const f of files) fs.writeFileSync(path.join(root, "app", "static", f), original[f]);   // восстановить
  const mutated = mutate(original[file]);
  if (mutated === original[file]) { console.log(" SKIP " + name + " (мутация не применилась — проверка не проверена!)"); continue; }
  fs.writeFileSync(path.join(root, "app", "static", file), mutated);
  const r = spawnSync(process.execPath, [test], { encoding: "utf8" });
  const out = (r.stdout || "") + (r.stderr || "");
  const ok = r.status !== 0 && out.includes("FAIL") && out.includes(expect);
  caught += ok ? 1 : 0;
  console.log((ok ? "  ok  " : " FAIL ") + name + (ok ? "" : "\n        тест не заметил порчу; вывод:\n" + out.split("\n").filter((l) => /FAIL/.test(l)).join("\n")));
}
for (const f of files) fs.writeFileSync(path.join(root, "app", "static", f), original[f]);       // восстановить всё

// после восстановления — тест должен быть зелёным
const clean = spawnSync(process.execPath, [test], { encoding: "utf8" });
const restoredOk = clean.status === 0 && fs.readFileSync(path.join(root, "app", "static", "app.js"), "utf8") === original["app.js"];
console.log((restoredOk ? "  ok  " : " FAIL ") + "после восстановления файлы целы и тест зелёный");

const total = MUTATIONS.length;
console.log(`\nпоймано дефектов: ${caught} из ${total}`);
process.exit(caught === total && restoredOk ? 0 : 1);
