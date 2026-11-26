// Модульный тест рендера разметки и подсветки имён (без браузера).
// Запуск: node stack/test_rich.js
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const src = fs.readFileSync(path.join(__dirname, "..", "app", "static", "app.js"), "utf8");
const start = src.indexOf("  // Отрисовать текст мастера с базовой разметкой");
const end = src.indexOf("  highlightNpcs(html) {");
if (start < 0 || end < 0 || end <= start) { console.error("не найден блок рендера"); process.exit(2); }
const block = src.slice(start, end);

// Заглушка DOM с поведением браузера для textContent:
//   element.textContent = "x"  -> создаёт ОДИН дочерний текстовый узел
//   element.textContent = ""   -> очищает детей
//   textNode.textContent       -> само значение
class N {
  constructor(nodeType, tag) { this.nodeType = nodeType; this.tagName = tag || "#text"; this.childNodes = []; this._text = ""; this.className = ""; this.dataset = {}; }
  set textContent(v) {
    if (this.nodeType === 3) { this._text = String(v); return; }
    this.childNodes = [];
    if (String(v) !== "") this.childNodes.push(makeText(String(v)));
  }
  get textContent() {
    return this.nodeType === 3 ? this._text : this.childNodes.map((c) => c.textContent).join("");
  }
  appendChild(c) { this.childNodes.push(c); return c; }
  replaceChild(n, o) { const i = this.childNodes.indexOf(o); this.childNodes[i] = n; return n; }
}
const makeText = (s) => { const n = new N(3); n._text = String(s); return n; };

const ctx = { Node: { TEXT_NODE: 3, ELEMENT_NODE: 1 }, document: {
  createElement: (tag) => new N(1, tag),
  createTextNode: makeText,
  createDocumentFragment: () => new N(11, "#fragment") } };
vm.createContext(ctx);
const ui = vm.runInContext("({" + block + "})", ctx);
ui.game = { lore: [{ title: "Марта", keywords: ["хозяйка"], enabled: true }, { title: "Старый дуб", keywords: [], enabled: false }] };

let fails = 0;
const check = (name, got, want) => {
  const ok = JSON.stringify(got) === JSON.stringify(want);
  if (!ok) fails++;
  console.log((ok ? "  ok  " : " FAIL ") + name + (ok ? "" : "\n        Got:  " + JSON.stringify(got) + "\n        Want: " + JSON.stringify(want)));
};
const render = (text) => { const c = new N(1, "div"); ui.renderRich(c, text); return c; };
const shape = (n) => {
  if (n.nodeType === 3) return n._text;                              // текст — как есть
  if (n.nodeType === 11) return n.childNodes.map(shape).join("");    // фрагмент — прозрачно
  if (n.className === "npc") return "npc(" + n.textContent + ")";
  return n.tagName + "[" + n.childNodes.map(shape).join("") + "]";
};

// 1) курсив из реального ответа мастера (звёздочки должны исчезнуть)
let out = shape(render('*«Ты — тот, кто пришёл не вовремя.»*'));
check("курсив без звёздочек", [out.includes("em[«Ты"), out.includes("*")], [true, false]);
check("курсив целиком (внутри абзаца)", out, "div[p[em[«Ты — тот, кто пришёл не вовремя.»]]]");

// 2) смешанная строка
out = shape(render('Он сказал **громко** и *тихо*, потом `код`.'));
check("смешанная разметка", out, "div[p[Он сказал strong[громко] и em[тихо], потом code[код].]]");

// 3) ложные срабатывания: одиночная звезда, подчёркивание в слове
check("одиночная звезда не курсив", shape(render("2 * 3 = 6, some_var_name")), "div[p[2 * 3 = 6, some_var_name]]");

// 4) списки, заголовок, цитата, разделитель, абзацы
out = shape(render("## Ночь\nТьма.\n\n- первый\n- второй\n\n> цитата\n\n---\nФинал."));
check("блочная разметка", out, "div[h4[Ночь]p[Тьма.]ul[li[первый]li[второй]]blockquote[цитата]hr[]p[Финал.]]");

// 5) подсветка имён: только включённые записи, по границе слова, без разрыва уже размеченного
out = shape(render("Марта кивнула, хозяйка ушла. Мартаплюс — нет. МАРТА — да. У Старый дуб ничего."));
check("подсветка НПС", out,
  "div[p[npc(Марта) кивнула, npc(хозяйка) ушла. Мартаплюс — нет. npc(МАРТА) — да. У Старый дуб ничего.]]");

// 6) НПС внутри курсива тоже подсвечивается, звёздочки не остаются
out = shape(render("*Марта улыбнулась*"));
check("НПС внутри курсива", out, "div[p[em[npc(Марта) улыбнулась]]]");

// 7) HTML в тексте мастера НЕ исполняется (безопасность)
out = shape(render('<img src=x onerror=alert(1)><b>жирно</b>'));
check("HTML экранируется", out, "div[p[<img src=x onerror=alert(1)><b>жирно</b>]]");

// 8) пустой и null
check("пустой текст", shape(render("")), "div[]");
check("null", shape(render(null)), "div[]");

// 9) кэш regex сбрасывается при смене лора
ui.renderRich(new N(1, "div"), "Марта");
ui._npcRe = null;                      // так делает renderLore()
ui.game.lore = [{ title: "Бруно", keywords: [], enabled: true }];
check("смена лора сбрасывает имена", shape(render("Марта и Бруно")), "div[p[Марта и npc(Бруно)]]");

// 10) реальный фрагмент из партии
const real = "Голос был тихий, как стекло:\n*«Ты — тот, кто пришёл не вовремя. Нет — слишком поздно. Ты — тот, кто пришёл вовремя.»*";
out = shape(render(real));
check("реальный фрагмент", out, "div[p[Голос был тихий, как стекло:\nem[«Ты — тот, кто пришёл не вовремя. Нет — слишком поздно. Ты — тот, кто пришёл вовремя.»]]]");

console.log(fails ? "\nПРОВАЛОВ: " + fails : "\nВсе проверки пройдены");
process.exit(fails ? 1 : 0);
