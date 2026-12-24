// E2E-сценарий в настоящем браузере (Playwright): новая партия, герой вручную,
// ход со сбоем посреди ответа, «Продолжить», другой вариант, откат истории.
// Сервер — stack/e2e/server.py: настоящее приложение, фейковый движок.
// Запуск: node stack/e2e/scenario.js http://127.0.0.1:<порт>   (обычно — через run.py)
"use strict";
let chromium;
try {
  ({ chromium } = require("playwright"));
} catch (e) {
  ({ chromium } = require("playwright-core"));   // локально можно без установки браузера
}

const base = process.argv[2];
if (!base) {
  console.error("укажите адрес сервера: node stack/e2e/scenario.js http://127.0.0.1:8470");
  process.exit(2);
}

let fails = 0;
const check = (name, cond, extra) => {
  const ok = cond === true;
  if (!ok) fails++;
  console.log(`[${ok ? "ok" : "FAIL"}] ${name}` + (extra !== undefined && !ok ? ` · ${JSON.stringify(extra).slice(0, 300)}` : ""));
};

// ответ приложения — из Node, тем же API, каким пользуется интерфейс
const api = async (method, path, body) => {
  const r = await fetch(base + path, {
    method, headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  return { status: r.status, json: await r.json().catch(() => null) };
};

const CUT = "Ты входишь в таверну и видишь пустой зал, освещённый фонарями.";
const TAIL = "За стойкой появляется хозяйка и молча ставит перед тобой кружку.";
const ALT = "Дверь распахнута настежь, внутри гул и запах дыма.";
const WORDS_BEFORE_CUT = 6;                                   // рассказ оборвётся на шестом слове
const cutPrefix = CUT.split(" ").slice(0, WORDS_BEFORE_CUT).join(" ");

async function run(page, api, errors) {
  // 1) новая партия
  await page.goto(base + "/");
  await page.waitForSelector("#screen-menu.active");
  await page.click('[data-onclick="showSetup"]');
  await page.waitForSelector("#screen-setup.active");
  await page.fill("#game-title", "E2E: обрыв и продолжение");
  await page.click('[data-onclick="createGame"]');
  await page.waitForSelector("#screen-char.active");
  check("новая партия: после выбора мира — экран героя", true);

  // 2) герой вручную: «Создать с помощью ИИ» зовёт модель, сценарию она не нужна
  await page.click('[data-onclick="toggleManual"]');
  await page.fill("#m-name", "Вея");
  await page.fill("#m-race", "человек");
  await page.fill("#m-class", "следопыт");
  await page.click('[data-onclick="saveManualCharacter"]');
  await page.waitForSelector("#screen-game.active", { timeout: 20000 });
  const gid = await page.evaluate(() => ui.game.id);
  const fresh = (await api("GET", `/api/games/${gid}`)).json;
  check("герой сохранён, история пуста",
    !!gid && fresh.character?.name === "Вея" && fresh.messages.length === 0, fresh.character?.name);

  // 3) ход со сбоем посреди ответа
  await api("POST", "/_e2e/script", { steps: [
    { text: CUT + " " + TAIL, fail_after: WORDS_BEFORE_CUT },   // первый рассказ оборвётся
    { text: TAIL },                                             // «Продолжить» допишет
  ] });
  await page.fill("#action", "открыть дверь таверны");
  await page.press("#action", "Enter");
  await page.waitForSelector(".msg.cut [data-onclick='continueTurn']", { timeout: 20000 });
  const cutBar = await page.textContent(".msg.cut .cutbar");
  check("сбой посреди ответа: пометка «ответ оборван» и кнопка «Продолжить»", /ответ оборван/.test(cutBar), cutBar);
  const cutBody = await page.textContent(".msg.cut .body");
  check("обрывок показан до места сбоя", cutBody.trim().startsWith(cutPrefix), cutBody);
  let g = (await api("GET", `/api/games/${gid}`)).json;
  const cutMsg = g.messages.at(-1);
  check("сервер: действие игрока и обрывок сохранены, обрывок помечен",
    g.messages.length === 2 && g.messages[0].role === "user" && cutMsg.interrupted === true
    && cutMsg.content.startsWith(cutPrefix),
    g.messages.map((x) => [x.role, !!x.interrupted, x.content?.slice(0, 40)]));

  // 4) «Продолжить»
  await page.click(".msg.cut [data-onclick='continueTurn']");
  await page.waitForFunction(() => !document.querySelector(".msg.cut"), null, { timeout: 20000 });
  g = (await api("GET", `/api/games/${gid}`)).json;
  const whole = g.messages.at(-1);
  check("«Продолжить»: ответ дописан до конца, пометка снята",
    g.messages.length === 2 && !whole.interrupted && whole.content.startsWith(cutPrefix)
    && whole.content.includes("хозяйка"),
    whole.content);
  const lastAi = () => page.locator("#chat .msg.ai .body").last().textContent();
  check("«Продолжить»: в чате — целый ответ", (await lastAi()).includes("хозяйка"), await lastAi());

  // 5) другой вариант (свайп)
  await api("POST", "/_e2e/script", { steps: [{ text: ALT }] });
  await page.click("#btn-regen");
  await page.waitForFunction(() => /вариант 2 из 2/.test(document.querySelector(".swipebar")?.textContent || ""),
    null, { timeout: 20000 });
  g = (await api("GET", `/api/games/${gid}`)).json;
  const swiped = g.messages.at(-1);
  check("другой вариант: у ответа два варианта, текущий — новый",
    swiped.swipes?.length === 2 && (swiped.swipes[swiped.swipe_id ?? 1] || "").includes("Дверь распахнута"),
    { n: swiped.swipes?.length, cur: swiped.swipe_id });
  check("другой вариант: в чате — новый текст", (await lastAi()).includes("Дверь распахнута"), await lastAi());
  await page.click(".swipebar [data-onclick='doSwipe'][data-arg='0']");
  await page.waitForFunction(() => /вариант 1 из 2/.test(document.querySelector(".swipebar")?.textContent || ""),
    null, { timeout: 10000 });
  const back = await lastAi();
  check("стрелка возвращает первый вариант", back.includes("хозяйка") && !back.includes("Дверь распахнута"), back);

  // 6) откат истории к первому действию игрока
  await page.hover("#chat .msg.user");
  await page.click("#chat .msg.user [data-onclick='rewindTo']");
  await page.waitForSelector("#dialog:not([hidden])");
  const dlgText = await page.textContent("#dlg-text");
  check("откат: диалог объясняет, что будет удалено", /1 сообщение/.test(dlgText), dlgText);
  await page.click("#dlg-ok");
  await page.waitForFunction(() => !!ui.game && ui.game.messages.length === 1, null, { timeout: 10000 });
  g = (await api("GET", `/api/games/${gid}`)).json;
  check("откат: ответ мастера удалён, действие игрока осталось",
    g.messages.length === 1 && g.messages[0].role === "user", g.messages.map((x) => x.role));

  const calls = (await api("GET", "/_e2e/calls")).json;
  // журнал стрима очищается при каждом перезадании сценария: после последнего
  // (другой вариант) в нём ровно один исполненный шаг
  check("другой вариант: журнал стрима — единственный исполненный шаг сценария",
    Array.isArray(calls) && calls.length === 1 && calls[0].text === ALT, calls);
  check("за сценарий — ни одной ошибки страницы", errors.length === 0, errors);
}

(async () => {
  // сторож: зависший шаг не должен выглядеть зелёным
  const watchdog = setTimeout(() => { console.error("e2e завис: сценарий не дошёл до конца"); process.exit(3); }, 180000);
  watchdog.unref();
  const browser = await chromium.launch({ channel: process.env.E2E_CHANNEL || undefined, headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 860 } });
  page.setDefaultTimeout(15000);
  const errors = [];
  page.on("pageerror", (e) => errors.push("pageerror: " + e.message));
  page.on("console", (msg) => { if (msg.type() === "error") errors.push("console: " + msg.text()); });
  try {
    await run(page, api, errors);
  } catch (e) {
    fails++;
    console.log(`[FAIL] сценарий прерван: ${String(e.message).split("\n")[0]}`);
    const path = require("path");
    const shot = path.join(__dirname, "artifacts", "failure.png");
    require("fs").mkdirSync(path.dirname(shot), { recursive: true });
    await page.screenshot({ path: shot, fullPage: true }).catch(() => {});
    console.log("снимок экрана: " + shot);
  } finally {
    await browser.close();
    clearTimeout(watchdog);
  }
  console.log(`\nE2E в браузере: ${fails ? "провалов " + fails : "всё в порядке"}`);
  process.exit(fails ? 1 : 0);
})();
