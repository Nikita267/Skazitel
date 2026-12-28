/* =====================================================================
   Сказитель — клиент
   Маршрутизация обработчиков: data-onclick / data-onchange + data-arg
   (без inline-onclick в шаблонах — меньше шансов на битые ссылки).
   ===================================================================== */
"use strict";

const $ = (sel, root) => (root || document).querySelector(sel);
const $$ = (sel, root) => [...(root || document).querySelectorAll(sel)];

// Понятный текст ошибки из ответа API: FastAPI при 422 возвращает detail-массив
// вида [{loc: ["body","prompt"], msg: "Input should be a valid string"}, ...]
function readableError(status, detail) {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length) {
    const parts = detail.slice(0, 3).map((d) => {
      const field = Array.isArray(d?.loc) ? d.loc.filter((x) => x !== "body").join(".") : "";
      return field ? `${field} — ${d.msg}` : String(d.msg ?? d);
    });
    return `HTTP ${status}: ${parts.join("; ")}`;
  }
  return `HTTP ${status}`;
}

const api = {
  async req(method, url, body, headers) {
    const opt = { method, headers: { "Content-Type": "application/json", ...(headers || {}) } };
    const part = url.match(/^\/api\/games\/([a-f0-9]{12})(?:\/|$)/);
    if (part && !opt.headers["X-Mp-Secret"]) {
      const creds = ui._mpCredsFor(part[1]);
      if (creds?.secret) opt.headers["X-Mp-Secret"] = creds.secret;
    }
    if (body !== undefined) opt.body = JSON.stringify(body);
    let r;
    try {
      r = await fetch(url, opt);
    } catch (e) {
      throw new Error("нет связи с приложением — запущен ли start_game.bat?");
    }
    if (!r.ok) {
      const detail = (await r.json().catch(() => ({}))).detail;
      // status при ошибке: «отменено» (409) и «уже рисует» caller различает по коду
      throw Object.assign(new Error(readableError(r.status, detail)), { status: r.status });
    }
    return r.json();
  },
};

// Отложить действие «на следующий кадр» — но гарантированно выполнить:
// rAF не тикает в фоновой вкладке / без отрисовки, поэтому подстраховываемся таймером.
function nextFrame(fn) {
  let done = false;
  const run = () => { if (!done) { done = true; fn(); } };
  try { requestAnimationFrame(run); } catch (e) { /* rAF недоступен */ }
  setTimeout(run, 60);
}

const LS = {
  // try/catch: браузер с «блокировать все cookie» кидает SecurityError —
  // приложение живёт с дефолтами, а не белым экраном
  get(key, def) {
    try { const v = localStorage.getItem(key); return v === null ? def : v; }
    catch (e) { return def; }
  },
  set(key, val) { try { localStorage.setItem(key, String(val)); } catch (e) { /* quota/private */ } },
  del(key) { try { localStorage.removeItem(key); } catch (e) { /* — */ } },
};

const fmt = {
  date(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d)) return iso;
    const today = new Date();
    const sameDay = d.toDateString() === today.toDateString();
    const hm = d.toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
    if (sameDay) return `сегодня, ${hm}`;
    const diff = (today - new Date(d.toDateString())) / 86400000;
    if (diff < 2) return `вчера, ${hm}`;
    return d.toLocaleDateString("ru-RU", { day: "numeric", month: "short" }) + ", " + hm;
  },
  plural(n, one, few, many) {
    const m10 = n % 10, m100 = n % 100;
    if (m10 === 1 && m100 !== 11) return one;
    if (m10 >= 2 && m10 <= 4 && !(m100 >= 12 && m100 <= 14)) return few;
    return many;
  },
};

// Живые подписи фаз хода: 2–3 варианта на фазу, выбор случайный
const PHASE_FLAVOR = {
  memory: ["листает летопись…", "перечитывает былые главы…"],
  judge: ["взвешивает шансы…", "приглядывается к проверке…", "вертит кубик в пальцах…"],
  companion: ["спутник раздумывает…", "спутник оглядывается по сторонам…"],
  ai_players: ["сопартийцы решают…", "ИИ-герои совещаются…"],
  narrate: ["мастер пишет главу…", "выводит пером строку за строкой…", "слагает слова…"],
  master: ["сцена записана в летопись…"],
  hero: ["герой обдумывает ответ…", "герой прикидывает, что делать…"],
  settle: ["записывает итоги в журнал…", "подбивает добычу и раны…"],
};

const MODE_META = {
  classic: { icon: "dice", name: "Классика" },
  novel: { icon: "book", name: "Новелла" },
  hardcore: { icon: "skull", name: "Хардкор" },
};
const SETTING_ICONS = { dark_fantasy: "sword", steampunk: "wrench", scifi: "rocket", horror: "flame", custom: "sparkles" };
const QUEST_RU = { active: "в пути", done: "выполнен", failed: "провален" };
const STAT_RU = { str: "Сила", dex: "Ловкость", con: "Телосложение", int: "Интеллект", wis: "Мудрость", cha: "Харизма" };

// ---------- рендер иконок в статической разметке ----------
function renderStaticIcons(root) {
  $$("[data-ic]", root).forEach((el) => { el.outerHTML = ic(el.dataset.ic); });
}

// Тема «гравюра»: день (бумага) по умолчанию, ночь — по выбору
function syncThemeButtons() {
  const night = document.body.dataset.theme === "night";
  $$(".theme-toggle").forEach((b) => { b.innerHTML = ic(night ? "moon" : "sun"); });
}
(function initTheme() {
  if (LS.get("sf_theme", "day") === "night") document.body.dataset.theme = "night";
  document.addEventListener("DOMContentLoaded", syncThemeButtons);
})();

const ui = {
  game: null,
  settingsList: null,
  modesList: null,
  templatesList: null,
  selectedSetting: "dark_fantasy",
  selectedMode: "classic",
  selectedTemplate: "",
  gameFilter: LS.get("sf_gfilter", "all"),
  busy: false,
  _imgqJob: null,        // id своей ручной заявки на картинку (одна в полёте)
  _imgqAuto: 0,          // сколько моих авто-артов ждут ответа
  _imgqTimer: null,
  _imgqGen: 0,
  pendingGameId: null,
  mp: null,              // мои креды в мультиплеере {player_id, secret, name, spectator?}
  pendingMp: null,       // {game_id, secret} — гость создаёт героя
  _joinToken: "",
  _joinInfo: null,
  _charGuest: false,
  _mpAbort: null,
  _mpReconn: null,
  _mpBody: null,
  _mpText: "",
  _mpRoster: null,
  _mpNarrating: false,
  _mpLive: false,        // мастер ведёт раунд: с первой фазы до развязки — ходов не ждём
  _mpTurnOn: false,      // сейчас наш ход (раунд разомкнут, действие ещё не подано)
  _mpBaseTitle: "",      // заголовок вкладки без пометки «ваш ход»
  _mpPinged: "",         // «id партии:раунд», в котором уведомление о ходе уже приходило
  autoImage: LS.get("sf_autoimg", "0") === "1",
  tts: LS.get("sf_tts", "0") === "1",
  autoScroll: LS.get("sf_autoscroll", "1") !== "0",
  _toastTimer: null,

  // ================= навигация =================
  show(id) {
    if (!$("#vn-overlay").hidden) this.closeVN();
    if (!$("#book-layer").hidden) this.closeBook();
    $$(".screen").forEach((s) => s.classList.toggle("active", s.id === "screen-" + id));
    $(".screen.active").scrollTop = 0;
  },
  async showMenu() {
    // гость не гуляет по хозяйскому меню: у него только своя партия
    if (this.game?.mp && this.mp && !this._mpSelf()?.is_host) {
      this.toast("Гости не выходят в меню — покиньте партию кнопкой в панели «Игроки»", "info");
      return;
    }
    this._mpStop();
    this._engineStop();
    this._imgqStop();
    this.game = null;
    LS.del("sf_last_game");   // осознанный уход в меню: после F5 показываем меню, а не партию
    this.show("menu");
    await this.renderGameList();
  },
  async showSetup() {
    this.show("setup");
    $("#game-title").value = "";
    $("#custom-desc").value = "";
    $("#campaign-on").checked = false;
    this.selectedSetting = "dark_fantasy";
    this.selectedMode = "classic";
    this.selectedTemplate = "";
    await Promise.all([this.renderSettings(), this.renderModes(), this.renderTemplates()]);
  },

  toast(text, kind) {
    const t = $("#toast");
    const iconName = kind === "ok" ? "check" : kind === "err" ? "alert" : "info";
    t.className = "toast show " + (kind || "info");
    t.innerHTML = ic(iconName) + "<span></span>";
    t.lastChild.textContent = text;
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => t.classList.remove("show"), kind === "err" ? 7000 : 4200);
  },

  esc(s) {
    const d = document.createElement("div");
    d.textContent = s ?? "";
    // кавычки экранируем поверх сериализации: в текстовых узлах &quot;
    // при парсинге вернётся в ", а в атрибутах закрыть дыру обрыва —
    // единственный безопасный esc и для текста, и для data-аргументов
    return d.innerHTML.replace(/"/g, "&quot;");
  },

  // ---------- день / ночь и выдвижные панели ----------
  toggleTheme() {
    const night = document.body.dataset.theme === "night";
    if (night) delete document.body.dataset.theme;
    else document.body.dataset.theme = "night";
    LS.set("sf_theme", night ? "day" : "night");
    syncThemeButtons();
  },

  toggleLeftPanel() {
    $("#screen-game").querySelector(".game-grid").classList.toggle("panel-left");
  },

  toggleRightPanel() {
    $("#screen-game").querySelector(".game-grid").classList.toggle("panel-right");
  },

  // ================= диалоги (вместо confirm/prompt) =================
  dialog({ title, text, ok = "ОК", danger = false, input = null, check = null }) {
    return new Promise((resolve) => {
      const modal = $("#dialog");
      const ta = $("#dlg-input");
      const checkRow = $("#dlg-check-row"), checkEl = $("#dlg-check"), checkLabel = $("#dlg-check-label");
      $("#dlg-title").textContent = title;
      $("#dlg-text").textContent = text || "";
      $("#dlg-text").hidden = !text;
      const okBtn = $("#dlg-ok");
      okBtn.textContent = ok;
      okBtn.classList.toggle("danger", danger);
      if (input) {
        ta.hidden = false; ta.value = input.value || "";
        ta.placeholder = input.placeholder || "";
      } else ta.hidden = true;
      // галочка под текстом ({label, value}): согласие возвращает её состояние объектом {checked}
      if (check) {
        checkLabel.textContent = check.label || "";
        checkEl.checked = check.value !== false;
        checkRow.hidden = false;
      } else checkRow.hidden = true;
      modal.hidden = false;
      const prevKeydown = document.onkeydown;
      const prevFocus = document.activeElement;
      const done = (val) => {
        modal.hidden = true;
        okBtn.onclick = $("#dlg-cancel").onclick = modal.onclick = null;
        document.onkeydown = prevKeydown;
        prevFocus?.focus?.();
        resolve(val);
      };
      okBtn.onclick = () => done(input ? ta.value : (check ? { checked: checkEl.checked } : true));
      $("#dlg-cancel").onclick = () => done(input ? null : false);
      modal.onclick = (e) => { if (e.target === modal) done(input ? null : false); };
      document.onkeydown = (e) => {
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopPropagation();   // глобальный Esc не должен закрыть и подлежащую модалку
          done(input ? null : false);
        }
      };
      okBtn.onkeydown = ta.onkeydown = (ev) => {
        if (ev.key === "Enter" && (!input || ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); done(input ? ta.value : true); }
      };
      // фокус и каретка — только после того как модалка реально отрисована
      const focusTarget = input ? ta : okBtn;
      nextFrame(() => {
        if (modal.hidden) return; // диалог уже закрыли
        focusTarget.focus();
        if (input) { ta.selectionStart = ta.selectionEnd = ta.value.length; }
      });
    });
  },

  // ================= меню =================
  setGameFilter(arg) {
    this.gameFilter = arg;
    LS.set("sf_gfilter", arg);
    this.renderGameList();
  },

  _syncGameTabs() {
    $$("#game-tabs button").forEach((b) => {
      const on = b.dataset.arg === this.gameFilter;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on);
    });
  },

  async _showVersion() {
    if (this._versionShown) return;
    try {
      const s = await api.req("GET", "/api/settings");
      const el = $("#menu-version");
      if (el && s.app_version) {
        el.textContent = "v" + s.app_version;
        el.hidden = false;
        this._versionShown = true;
      }
    } catch (e) { /* версия не критична */ }
  },

  async renderGameList() {
    const box = $("#game-list");
    this._syncGameTabs();
    this._showVersion();
    if (this.gameFilter === "campaigns") return this.renderCampaignList();   // вкладка миров — не список партий
    let games;
    try { games = await api.req("GET", "/api/games"); }
    catch (e) { box.innerHTML = ""; this.toast(e.message, "err"); return; }
    const f = this.gameFilter;
    if (f === "active") games = games.filter((g) => g.status !== "finished");
    else if (f === "finished") games = games.filter((g) => g.status === "finished");
    else if (f === "fav") games = games.filter((g) => g.favorite);
    box.innerHTML = "";
    if (!games.length) {
      const hints = { active: "Нет партий в игре.", finished: "Завершённых партий пока нет.",
                      fav: "В избранном пусто — отметьте партию звёздочкой." };
      box.innerHTML = `<div class="empty-note">${hints[f] || "Партий пока нет — начните первую."}</div>`;
      return;
    }
    for (const g of games) {
      const meta = MODE_META[g.mode] || MODE_META.classic;
      // карточка — div role=button; внутри настоящие кнопки (вкладывать button в button нельзя)
      const el = document.createElement("div");
      el.className = "game-card";
      el.dataset.spine = g.mode || "classic";   // корешок «книги» цветом режима
      el.setAttribute("role", "button");
      el.tabIndex = 0;
      el.setAttribute("aria-label", `Открыть партию: ${g.title}, ${g.setting}, ${g.character ? "герой " + g.character : "герой не создан"}`);
      el.innerHTML = `
        <div class="t">${this.esc(g.title)}${g.status === "finished" ? ` <span class="badge fin">завершена</span>` : ""}</div>
        <div class="m">${ic(meta.icon, 14)}${this.esc(g.setting)} <span class="badge">${meta.name}</span>${g.campaign ? ` <span class="badge">${this.esc(g.campaign)}</span>` : ""}</div>
        <div class="m">${g.character ? "Герой: " + this.esc(g.character) : "<em>герой не создан</em>"} · ${g.messages} ${fmt.plural(g.messages, "ход", "хода", "ходов")}</div>
        <div class="m">${ic("clock", 13)}${fmt.date(g.updated_at)}</div>
        <button type="button" class="fav" title="${g.favorite ? "Убрать из избранного" : "В избранное"}" aria-label="${g.favorite ? "Убрать из избранного" : "Добавить в избранное"}" aria-pressed="${g.favorite}">${ic("star", 14)}</button>
        <button type="button" class="del" title="Удалить партию" aria-label="Удалить партию">${ic("close", 14)}</button>`;
      el.onclick = (e) => { if (!e.target.closest(".del") && !e.target.closest(".fav")) this.openGame(g.id); };
      el.onkeydown = (e) => {
        if (e.target !== el) return; // Enter на кнопках — их own-обработчики
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); this.openGame(g.id); }
      };
      $(".del", el).onclick = (e) => { e.stopPropagation(); this.deleteGame(g); };
      $(".fav", el).onclick = (e) => { e.stopPropagation(); this.toggleFavorite(g); };
      box.appendChild(el);
    }
  },

  async toggleFavorite(g) {
    try {
      const r = await api.req("PUT", `/api/games/${g.id}/favorite`, { favorite: !g.favorite });
      g.favorite = r.favorite;
      await this.renderGameList();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async toggleFinish() {
    const g = this.game;
    if (!g) return;
    // в мультиплеере завершение — действие ведущего (оно подводит итог и вписывает партию в мир):
    // сервер проверяет его секрет, гость получает отказ
    if (g.mp && this._mpIsGuest()) { this.toast("Завершить партию может только ведущий", "info"); return; }
    const creds = g.mp && this.mp ? { secret: this.mp.secret } : {};
    const finished = (g.status || "active") === "finished";
    if (!finished && g.campaign_id) return this._finishInCampaign();   // мир запоминает партию — мастер подводит итог
    try {
      const r = await api.req("PUT", `/api/games/${g.id}/finish`, { finished: !finished, ...creds });
      g.status = r.status;
      this._syncFinishBtn();
      this._achvToasts(r.achievements || []);
      this.toast(finished ? "Партия снова в игре" : "Партия завершена — она в списке «Завершённые»", "ok");
    } catch (e) { this.toast(e.message, "err"); }
  },

  async _finishInCampaign() {
    const g = this.game;
    const ok = await this.dialog({
      title: "Завершить партию?", ok: "Завершить",
      text: "Мир запомнит партию: знания и кодекс пополнят канон, а в летописи мира останутся итог и наследие героя. Мастер подводит итог — это может занять до полутора минут.",
      check: { label: "Сохранить героя в библиотеку", value: !!g.character },
    });
    if (!ok) return;
    const btn = $("#btn-finish");
    btn.innerHTML = ic("flag") + "Завершаем — мастер подводит итог…";
    this.setBusy(true);
    let r;
    try {
      // в мультиплеере партию завершает ведущий — с его секретом, как в toggleFinish
      const creds = g.mp && this.mp ? { secret: this.mp.secret } : {};
      r = await api.req("PUT", `/api/games/${g.id}/finish`, { finished: true, ...creds });
    } catch (e) {
      this.setBusy(false);
      this._syncFinishBtn();
      this.toast(e.message, "err");
      return;
    }
    g.status = r.status;
    this.setBusy(false);
    this._syncFinishBtn();
    this._achvToasts(r.achievements || []);
    if (ok.checked && g.character?.name) {
      try {
        const h = await api.req("POST", "/api/heroes", { character: g.character });
        this._achvToasts(h.achievements || []);
      } catch (e) { this.toast(`Герой не сохранился в библиотеку: ${e.message}`, "err"); }
    }
    // спокойное уведомление — когда итог писали не до конца или не мастер; без героя (none) — как обычно
    const src = r.campaign?.summary_source;
    this.toast(this._campaignFinishText(r.campaign), src === "fallback" || src === "cut" ? "info" : "ok");
  },

  _campaignFinishText(c) {
    if (!c) return "Партия завершена — она в списке «Завершённые»";
    const total = (a, b) => (a || 0) + (b || 0);
    const what = [];
    const lore = total(c.lore_added, c.lore_updated), codex = total(c.codex_added, c.codex_updated);
    if (lore) what.push(`${lore} ${fmt.plural(lore, "знание", "знания", "знаний")} мира`);
    if (codex) what.push(`${codex} ${fmt.plural(codex, "запись", "записи", "записей")} кодекса`);
    if (c.summary) what.push("итог и наследие героя");
    let text = what.length ? `Партия завершена. Мир запомнил: ${what.join(", ")}.`
                           : "Партия завершена. Нового для мира в ней не было.";
    if (c.summary_source === "fallback") {
      text += " Итог записан кратко — мастер не ответил; поправьте его на экране кампании.";
    } else if (c.summary_source === "cut") {
      text += " Мастер не успел дописать итог — сохранено написанное; проверьте его на экране кампании.";
    }
    return text;
  },

  _syncFinishBtn() {
    const btn = $("#btn-finish");
    if (!btn || !this.game) return;
    const finished = (this.game.status || "active") === "finished";
    btn.innerHTML = ic(finished ? "refresh" : "flag") + (finished ? "Вернуть в игру" : "Завершить партию");
  },

  async campaignStart() {
    const g = this.game;
    if (!g) return;
    if (g.campaign_id) return this.openCampaign(g.campaign_id);   // в кампании кнопка ведёт в книгу мира
    const ok = await this.dialog({
      title: "Начать кампанию?", ok: "Начать кампанию",
      text: "Мир запомнит эту партию и следующие в нём: знания и кодекс перейдут новым героям, а завершённые партии оставят в летописи мира итог и наследие героя.",
    });
    if (!ok) return;
    try {
      const r = await api.req("POST", "/api/campaigns", { game_id: g.id });
      g.campaign_id = r.campaign.id;
      $("#btn-campaign").innerHTML = ic("book") + "Мир кампании";   // кнопка меняет смысл: ведёт в книгу мира
      this.toast(`Кампания «${r.campaign.title}» начата — мир запомнит эту партию`, "ok");
    } catch (e) { this.toast(e.message, "err"); }
  },

  _achvToasts(list) {
    const items = (list || []).filter(Boolean);
    if (!items.length) return;
    // несколько вех за раз — одним тостом, иначе каждый затирает предыдущий
    if (items.length === 1) {
      this.toast(`Достижение: «${items[0].title}» — ${items[0].desc}`, "ok");
    } else {
      this.toast(`Достижения (${items.length}): ` + items.map((a) => `«${a.title}»`).join(", "), "ok");
    }
  },

  // ================= мультиплеер: раунды и приглашения =================
  async showJoin(token) {
    this._joinToken = token;
    this.show("join");
    $("#join-name").value = "";
    try { this._joinInfo = await api.req("GET", `/api/mp/join/${token}`); }
    catch (e) { this._joinInfo = null; }
    const box = $("#join-info");
    if (!this._joinInfo) {
      box.innerHTML = "";
      $("#join-sub").textContent = "Приглашение недействительно или устарело.";
      $("#btn-join").disabled = true;
      $("#btn-watch").disabled = true;
      return;
    }
    const info = this._joinInfo;
    const full = info.players >= info.max_players;
    $("#join-sub").textContent = full
      ? "Игровых мест не осталось — можно войти наблюдателем и читать рассказ"
      : "Вас позвали в партию — займите место и создайте героя";
    const meta = MODE_META[info.mode] || MODE_META.classic;
    box.innerHTML = `<div class="jt">${this.esc(info.title)}</div>
      <div class="jm">${ic(meta.icon, 14)} ${this.esc(info.setting)} <span class="badge">${meta.name}</span></div>
      <div class="jm">${ic("users", 14)} игроков: ${info.players} из ${info.max_players}</div>
      ${info.spectators ? `<div class="jm">${ic("eye", 14)} наблюдателей: ${info.spectators}</div>` : ""}`;
    $("#btn-join").disabled = full;
    $("#btn-watch").disabled = false;
  },

  async doJoin(watch) {
    if (!this._joinToken || !this._joinInfo || this.busy) return;
    this.setBusy(true);
    try {
      const r = await api.req("POST", `/api/mp/join/${this._joinToken}`,
        { name: $("#join-name").value.trim(), spectator: !!watch });
      LS.set(`sf_mp_${r.game_id}`, JSON.stringify(r.player));
      this.mp = r.player;
      LS.set("sf_last_game", r.game_id);
      if (watch) {
        // наблюдатель входит без героя — сразу в партию
        this.pendingMp = null;
        await this.openGame(r.game_id);
      } else {
        this.pendingMp = { game_id: r.game_id, secret: r.player.secret };
        const game = await api.req("GET", `/api/games/${r.game_id}`);
        this.openCharScreen(game, true);
      }
    } catch (e) { this.toast(e.message, "err"); }
    this.setBusy(false);
  },

  async inviteFriend() {
    if (!this.game || this.game.mp || this.busy) return;
    this.setBusy(true);
    try {
      const r = await api.req("POST", `/api/games/${this.game.id}/mp/enable`);
      this.game = await api.req("GET", `/api/games/${this.game.id}`);
      LS.set(`sf_mp_${this.game.id}`, JSON.stringify(r.player));
      this.mp = r.player;
      this._mpSetup();
      this.toast("Мультиплеер включён — вы ведущий", "ok");
      this._showInvite(r.urls);
    } catch (e) { this.toast(e.message, "err"); }
    this.setBusy(false);
  },

  _showInvite(urls) {
    const text = `Отправьте друзьям ссылку:\n\n${urls[0]}\n\nЕсли друг за этим же компьютером:\n\n${urls[1]}\n\nДруг открывает ссылку в браузере, занимает место и создаёт героя — или входит наблюдателем, чтобы просто читать рассказ. Ходите раундами: каждый пишет действие, мастер рассказывает одну сцену на всех. Чтобы друзья из сети видели сервер, запустите его через start_game_lan.bat.`;
    this.dialog({ title: "Приглашение в партию", text, ok: "Понятно" });
  },

  async showInviteLink() {
    if (!this.game?.mp) return;
    // ссылку строит сервер: в браузере хоста может быть открыт 127.0.0.1,
    // который друзьям из сети не подходит
    let urls = null;
    if (this.mp) {
      try {
        const st = await api.req("GET", `/api/games/${this.game.id}/mp/state`,
                                 undefined, { "X-Mp-Secret": this.mp.secret });
        if (st.urls?.length) urls = st.urls;
      } catch (e) { /* покажем запасной вариант ниже */ }
    }
    if (!urls) {
      urls = [`${location.protocol}//${location.host}/join/${this.game.mp.invite_token}`];
    }
    this._showInvite(urls);
  },

  _mpCredsFor(id) {
    try { return JSON.parse(LS.get(`sf_mp_${id}`, "null")); }
    catch (e) { return null; }
  },

  _mpSelf() {
    if (!this.game?.mp || !this.mp) return null;
    return (this.game.mp.players || []).find((p) => p.player_id === this.mp.player_id) || null;
  },

  _mpIsGuest() {
    const me = this._mpSelf();
    return !!(this.game?.mp && this.mp && me && !me.is_host);
  },

  _mpSetup() {
    const sec = $("#mp-sec");
    this._mpStop();
    this.mp = this.mp || this._mpCredsFor(this.game.id);
    if (!this.game.mp) {
      sec.hidden = true;
      $("#btn-invite").hidden = false;
      $("#mp-wait").hidden = true;
      $("#action").disabled = false;
      $("#btn-mic").hidden = false;
      $("#btn-finish").hidden = false;
      // кампанию начинают с самостоятельной партии; начатая видна в лобби и на её экране
      $("#btn-campaign").hidden = false;
      $("#btn-campaign").innerHTML = ic("book") + (this.game.campaign_id ? "Мир кампании" : "Начать кампанию");
      $("#btn-regen").hidden = false;
      $("#btn-cont").hidden = false;
      $("#btn-menu").hidden = false;
      return;
    }
    // мультиплеер: одиночные инструменты хода и приглашение меняют смысл
    $("#btn-invite").hidden = true;
    sec.hidden = false;
    const isHost = !!this._mpSelf()?.is_host;
    const watching = !!this.mp?.spectator;
    $("#btn-mp-start").hidden = !isHost;
    $("#btn-mp-leave").hidden = isHost;
    $("#btn-mp-invite").hidden = !isHost;
    $("#btn-mp-ai").hidden = !isHost;
    // сигнал «ваш ход» — только тем, кто ходит
    $("#btn-mp-notify").hidden = !this.mp || watching;
    this._mpNotifyLabel();
    // наблюдатель не ходит: поле ввода закрыто, микрофон спрятан («Отправить» закрывает setBusy)
    $("#action").disabled = watching;
    $("#btn-mic").hidden = watching;
    if (watching) $("#action").placeholder = "Вы наблюдаете — действия пишут игроки";
    $("#btn-finish").hidden = !isHost;
    $("#btn-campaign").hidden = !isHost;
    $("#btn-campaign").innerHTML = ic("book") + (this.game.campaign_id ? "Мир кампании" : "Начать кампанию");
    $("#btn-regen").hidden = true;
    $("#btn-cont").hidden = true;
    $("#btn-menu").hidden = !!this._mpIsGuest();
    this._mpRoster = null;
    this._mpRenderRoster();
    this._mpWait();
    this._mpConnect();
  },

  _rosterFromGame() {
    const mp = this.game.mp || {};
    const pendingIds = new Set((mp.pending || []).map((a) => a.player_id));
    return (mp.players || []).map((p) => ({
      player_id: p.player_id, name: p.name || "", is_host: !!p.is_host, ai: !!p.ai, spectator: !!p.spectator,
      hero: (p.hero || (p.is_host ? this.game.character : null) || {}).name || "",
      ready: pendingIds.has(p.player_id), connected: null,
    }));
  },

  _mpRenderRoster() {
    if (!this.game?.mp) return;
    const roster = this._mpRoster || this._rosterFromGame();
    this._mpRoster = roster;
    const meId = this.mp?.player_id;
    const iAmHost = !!this._mpSelf()?.is_host;
    const box = $("#mp-roster");
    box.innerHTML = "";
    for (const p of roster) {
      const row = document.createElement("div");
      row.className = "mprow";
      if (p.player_id === meId) row.classList.add("me");
      if (p.connected !== null) row.classList.toggle("on", !!p.connected);
      const tag = p.spectator ? ` <span class="ai-badge watch">${ic("eye", 10)} наблюдатель</span>`
        : p.ai ? ` <span class="ai-badge">${ic("gear", 10)} ИИ</span>` : "";
      row.innerHTML = `<span class="mpdot"></span>
        <span class="mpmain"><b>${this.esc(p.name)}${p.is_host ? ` ${ic("crown", 11)}` : ""}${tag}</b>
          <span class="mpsub">${p.spectator ? "смотрит рассказ" : p.hero ? this.esc(p.hero) : "герой не создан"}</span></span>
        ${p.ai && iAmHost ? `<button type="button" class="qbtn" title="Убрать ИИ-игрока" aria-label="Убрать ИИ-игрока" data-onclick="removeAiPlayer" data-arg="${p.player_id}">${ic("trash", 12)}</button>` : ""}
        <span class="mpready">${p.spectator ? "" : p.ready ? ic("check", 13) : ic("clock", 13)}</span>`;
      box.appendChild(row);
    }
    const r = (this.game.mp.round) || 0;
    $("#mp-round").textContent = r ? `· раунд ${r}` : "";
  },

  _mpWait() {
    const el = $("#mp-wait");
    if (!this.game?.mp) { el.hidden = true; return; }
    if (!this.mp) {
      // мультиплеер включён, но мы не в составе (у хоста стёрлись креды и т.п.)
      el.textContent = "вы не в составе партии — попросите ведущего прислать ссылку-приглашение заново";
      el.hidden = false;
      return;
    }
    const roster = this._mpRoster || this._rosterFromGame();
    const mine = roster.find((p) => p.player_id === this.mp.player_id);
    const waiting = roster.filter((p) => p.hero && !p.ready && !p.ai && !p.spectator && p.player_id !== this.mp.player_id)
      .map((p) => p.name);
    let text;
    if (this._mpLive) text = this._mpNarrating ? "мастер рассказывает сцену…" : "мастер ведёт раунд…";
    else if (this.mp.spectator) text = waiting.length ? `вы наблюдатель — ещё готовятся: ${waiting.join(", ")}` : "вы наблюдатель — игроки пишут действия";
    else if (mine && mine.ready) text = waiting.length ? `вы готовы — ждём: ${waiting.join(", ")}` : "раунд готов, рассказ вот-вот начнётся";
    else text = waiting.length ? `ваш ход — ещё готовятся: ${waiting.join(", ")}` : "ваш ход: напишите ваше действие на этот раунд";
    el.textContent = text;
    el.classList.toggle("turn", this._mpMyTurn());
    el.hidden = false;
    this._mpSyncTurn();
  },

  _mpMyTurn() {
    // наш ход: раунд разомкнут, у нас есть герой и действие на этот раунд ещё не подано
    if (!this.game?.mp || !this.mp?.player_id || this.mp.spectator || this._mpLive) return false;
    const me = (this._mpRoster || this._rosterFromGame()).find((p) => p.player_id === this.mp.player_id);
    return !!(me && me.hero && !me.ready);
  },

  _mpSyncTurn() {
    // «наш ход» сведён сюда, в одно место; пометка в заголовке и уведомление — только пока
    // вкладка в фоне (кто на неё смотрит, видит строку состояния)
    const on = this._mpMyTurn();
    this._mpTurnOn = on;
    this._mpTitle();
    if (on && document.hidden) this._mpTurnPing();
  },

  _mpTitle() {
    if (!this._mpBaseTitle) this._mpBaseTitle = document.title;
    document.title = this._mpTurnOn && document.hidden ? `(!) Ваш ход — ${this._mpBaseTitle}` : this._mpBaseTitle;
  },

  _mpTurnPing() {
    // одно уведомление на раунд; без разрешения браузера остаётся заголовок вкладки
    const key = `${this.game.id}:${this.game.mp.round || 0}`;
    if (this._mpPinged === key) return;
    this._mpPinged = key;
    try {
      if (typeof Notification !== "undefined" && Notification.permission === "granted") {
        new Notification("Ваш ход", { body: `«${this.game.title}»: партия ждёт вашего действия`, tag: `sf-mp-${this.game.id}` });
      }
    } catch (e) { /* уведомление не получилось — заголовок вкладки всё равно подскажет */ }
  },

  mpVisibility() {
    // ушли со вкладки или вернулись: пометка «ваш ход» и уведомление — только тем, кто не смотрит на вкладку
    this._mpSyncTurn();
  },

  async mpNotifyAsk() {
    if (typeof Notification === "undefined") {
      this.toast("Этот браузер не показывает уведомления — о ходе предупредит заголовок вкладки", "info");
      return;
    }
    let perm = Notification.permission;
    if (perm === "default") perm = await Notification.requestPermission();
    this._mpNotifyLabel();
    this.toast(perm === "granted"
      ? "Уведомим, когда придёт ваш ход, а вкладка в фоне"
      : "Уведомления запрещены — включите их в настройках сайта; заголовок вкладки всё равно подскажет «(!) Ваш ход»",
      perm === "granted" ? "ok" : "info");
  },

  _mpNotifyLabel() {
    const perm = typeof Notification === "undefined" ? "none" : Notification.permission;
    const label = perm === "granted" ? "Уведомления включены" : perm === "denied" ? "Уведомления запрещены" : "Уведомлять о моём ходе";
    const btn = $("#btn-mp-notify");
    btn.innerHTML = `${ic(perm === "granted" ? "check" : "bell")} ${label}`;
    btn.title = perm === "denied"
      ? "Браузер запретил уведомления для этого сайта — включите их в его настройках"
      : "Когда придёт ваш ход, а вкладка в фоне, придёт уведомление системы";
  },

  async _mpConnect() {
    if (!this.game?.mp || !this.mp) return;
    const gid = this.game.id;
    const ctrl = new AbortController();
    this._mpAbort = ctrl;
    this._mpBody = null;
    this._mpText = "";
    try {
      const resp = await fetch(`/api/games/${gid}/mp/events`,
        { signal: ctrl.signal, headers: { "X-Mp-Secret": this.mp.secret } });
      if (resp.status === 403 || resp.status === 404) {
        // место потеряно (партия удалена/нас вывели) — реконнект бессмыслен
        this.toast("Ваше место в партии недействительно — войдите по ссылке приглашения ещё раз", "err");
        return;
      }
      if (!resp.ok || !resp.body) throw new Error("нет живого потока партии");
      const reader = resp.body.getReader();
      const dec = new TextDecoder();
      let buf = "";
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let i;
        while ((i = buf.indexOf("\n\n")) >= 0) {
          const raw = buf.slice(0, i);
          buf = buf.slice(i + 2);
          let event = "message", data = "";
          for (const line of raw.split("\n")) {
            if (line.startsWith("event: ")) event = line.slice(7).trim();
            else if (line.startsWith("data: ")) data += line.slice(6);
          }
          if (!data) continue;
          let p;
          try { p = JSON.parse(data); } catch (e) { continue; }
          this._mpEvent(event, p);
        }
      }
    } catch (e) {
      if (e?.name === "AbortError") return;
    }
    // поток оборвался сам — вернёмся, пока партия ещё открыта
    if (!ctrl.signal.aborted && this.game?.id === gid && this.game.mp) {
      this._mpReconn = setTimeout(() => this._mpConnect(), 2000);
    }
  },

  _mpStop() {
    this.resetTeam?.();
    if (this._mpAbort) { this._mpAbort.abort(); this._mpAbort = null; }
    clearTimeout(this._mpReconn);
    this._mpReconn = null;
    this._mpBody = null;
    this._mpText = "";
    this._mpNarrating = false;
    this._mpLive = false;
    this._mpTurnOn = false;
    this._mpTitle();
  },

  _mpEvent(event, p) {
    if (event === "team") { this.teamChanged(p); return; }
    if (event === "roster" || event === "done") this.teamChanged?.({kind:event});
    const chat = $("#chat");
    if (event === "hello" || event === "roster") {
      if (event === "hello") {
        // рассказ могли проспать (обрыв связи): по серверу он уже закончен — догоняем партию
        const missed = (this._mpLive || this._mpNarrating) && !p.narrating;
        this._mpLive = this._mpNarrating = !!p.narrating;
        if (missed) { this._mpLive = this._mpNarrating = false; this._mpFinish(); }
      }
      if (p.roster) { this._mpRoster = p.roster; this._mpRenderRoster(); }
      if (p.round !== undefined && p.round) $("#mp-round").textContent = `· раунд ${p.round}`;
      this._mpWait();
    } else if (event === "phase") {
      const opts = PHASE_FLAVOR[p.phase] || [];
      const line = opts.length ? opts[Math.floor(Math.random() * opts.length)] : "мастер ведёт рассказ";
      // раунд решается с первой фазы (память, судья, ИИ, рассказ): ходов не ждём
      this._mpLive = true;
      if (p.phase === "narrate") {
        this._mpNarrating = true;
      }
      // пузырь мастера живёт с первой фазы раунда (память/судья/ИИ/рассказ):
      // подпись фазы обновляется, пока не пришёл первый токен
      if (!this._mpBody) {
        const el = document.createElement("div");
        el.className = "msg ai fresh";
        el.innerHTML = `<div class="who"><span>Мастер</span></div><div class="body"></div>`;
        this._mpBody = $(".body", el);
        this._mpText = "";
        chat.appendChild(el);
        this.scrollChat("smooth");
      }
      if (!this._mpText) {
        this._mpBody.innerHTML = `<span class="typing">${this.esc(line)}</span>`;
      }
      this._mpWait();
    } else if (event === "token") {
      this._mpText += p.text;
      if (this._mpBody) { this._mpBody.textContent = this._mpText; this.scrollChat(); }
    } else if (event === "roll") {
      this.showDiceWidget(p);
      const rm = document.createElement("div");
      rm.className = "msg rollmsg";
      rm.innerHTML = `<div class="who"><span>Кубики</span></div><div class="body"></div>`;
      $(".body", rm).textContent = this.rollText(p);
      chat.appendChild(rm);
      this.scrollChat();
    } else if (event === "companion") {
      const cm = document.createElement("div");
      cm.className = "msg comp";
      cm.innerHTML = `<div class="who"><span>${this.esc(p.name)}</span></div><div class="body"></div>`;
      $(".body", cm).textContent = p.action;
      chat.appendChild(cm);
      this.scrollChat();
    } else if (event === "state") {
      if (p.character) this.game.character = p.character;
      if ("companion" in p) this.game.companion = p.companion;
      if (p.quests) this.game.quests = p.quests;
      if (p.xp !== undefined) this.game.xp = p.xp;
      if (p.lore) this.game.lore = p.lore;
      this.updateCtx(p.ctx);
      this.renderSheet();
      this.renderLore();
    } else if (event === "levelup") {
      this._leveled = p.level;
    } else if (event === "death") {
      this._death = p.name;
    } else if (event === "choices") {
      this._pendingChoices = p.choices;
    } else if (event === "achievement") {
      this._achvQueue = this._achvQueue || [];
      this._achvQueue.push(p);
    } else if (event === "done") {
      this._mpNarrating = false;
      this._mpLive = false;
      this._mpFinish();
    } else if (event === "error") {
      this.toast(p.detail, "err");
      // рассказ сорвался: уводим «мастер рассказывает…», возвращаем ввод
      if (this._mpBody) this._mpBody.innerHTML = `<span class="muted">ответ не получен — попробуйте ещё раз</span>`;
      this._mpNarrating = false;
      this._mpLive = false;
      this._mpBody = null;
      this._mpText = "";
      this._mpWait();
      this.setBusy(false);
    }
  },

  async _mpFinish() {
    // прямой вызов после развязки + событие done из потока: второй раз игнорируем
    if (this._mpDoneAt && Date.now() - this._mpDoneAt < 1500) return;
    this._mpDoneAt = Date.now();
    if (!this.game?.mp) return;
    const gid = this.game.id;
    this._mpBody = null;
    this._mpText = "";
    try { this.game = await api.req("GET", `/api/games/${gid}`); }
    catch (e) { /* оставим как есть */ }
    if (!this.game || this.game.id !== gid || !this.game.mp) return;  // за время запроса вышли/сменили игру
    this.rebuildChat();
    if (this._death) { this.toast(`${this._death} пал. История окончена.`, "err"); this._death = null; }
    if (this._leveled) { this.toast(`Новый уровень: ${this._leveled}! Очко характеристики — в листе героя`, "ok"); this._leveled = null; }
    this._achvToasts(this._achvQueue || []);
    this._achvQueue = [];
    this.renderChoices(this._pendingChoices || []);
    this._pendingChoices = null;
    this.renderChronicle();
    this._mpRoster = null;
    this._mpRenderRoster();
    this._mpWait();
    this.setBusy(false);
    this.pinToBottom();
    this.updateVN();
    if (this.autoImage) this.genImage("scene", null, true);
  },

  async mpSubmitAction(text) {
    if (!this.mp || this.mp.spectator || this.busy) return;
    const box = $("#action");
    const action = (text !== undefined ? text : box.value).trim();
    if (!action) { box.focus(); return; }
    box.value = "";
    fitAction();
    this.setBusy(true);
    // своё действие видно сразу — эфемерный блок до развязки раунда
    const chat = $("#chat");
    const el = document.createElement("div");
    el.className = "msg user pending";
    el.innerHTML = `<div class="who"><span>${this.esc(this._mpSelf()?.name || "Вы")}</span></div><div class="body"></div>`;
    $(".body", el).textContent = action;
    chat.appendChild(el);
    this.scrollChat("smooth");
    try {
      const r = await api.req("POST", `/api/games/${this.game.id}/mp/action`,
        { secret: this.mp.secret, action });
      if (!r.ok && r.detail) { this.toast(r.detail, "err"); el.remove(); this.setBusy(false); return; }
      if (r.resolved) await this._mpFinish();
      else {
        this.setBusy(false);
        // локальная партия отстаёт от потока: кто готов, знает состав потока. Сливаем оба
        // источника и добавляем своё действие — иначе перерисовка по устаревшей партии снова
        // покажет «ваш ход» тому, кто уже походил (найдено на живой приёмке 24.12.2026)
        const pending = [...(this.game.mp.pending || [])];
        for (const pid of [...(this._mpRoster || []).filter((p) => p.ready).map((p) => p.player_id), this.mp.player_id]) {
          if (!pending.some((a) => a.player_id === pid)) pending.push({ player_id: pid, action: "", ts: "" });
        }
        this.game.mp.pending = pending;
        this._mpRoster = null;
        this._mpRenderRoster();
        this._mpWait();
      }
    } catch (e) {
      // 409 «мастер рассказывает»: текст не теряем — вернём в поле ввода
      el.remove();
      box.value = action;
      fitAction();
      this.toast(e.message, "err");
      this.setBusy(false);
    }
  },

  async mpStart() {
    if (this.busy || !this.mp || !this.game?.mp) return;
    this.setBusy(true);
    try {
      const r = await api.req("POST", `/api/games/${this.game.id}/mp/start`, { secret: this.mp.secret });
      if (!r.ok && r.detail) this.toast(r.detail, "err");
      if (r.ok && r.resolved) await this._mpFinish();
      else this.setBusy(false);
    } catch (e) { this.toast(e.message, "err"); this.setBusy(false); }
  },

  async mpLeave() {
    if (!this.mp || !this.game) return;
    const ok = await this.dialog({ title: "Покинуть партию?", ok: "Покинуть", danger: true,
      text: this.mp.spectator ? "Вы выйдете из зрительного зала; история партии останется."
        : "Ваш герой и сид исчезнут из состава; история партии останется." });
    if (!ok) return;
    try { await api.req("POST", `/api/games/${this.game.id}/mp/leave`, { secret: this.mp.secret }); }
    catch (e) { /* уже нет нас там */ }
    LS.del(`sf_mp_${this.game.id}`);
    this.mp = null;
    this._mpStop();
    this.game = null;
    LS.del("sf_last_game");
    location.href = "/";
  },

  async deleteGame(g) {
    const extra = !g.character ? "\n\nПартия без героя — создана, но не начата." : "";
    const ok = await this.dialog({
      title: "Удалить партию?", text: `«${g.title}»${extra}`, ok: "Удалить", danger: true,
    });
    if (!ok) return;
    try {
      await api.req("DELETE", `/api/games/${g.id}`);
      if (this.game && this.game.id === g.id) this.game = null;
      await this.renderGameList();
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ================= сеттинг и режим =================
  _renderCards(gridSel, list, selected, onPick, icons) {
    const grid = $(gridSel);
    grid.innerHTML = "";
    for (const [key, item] of Object.entries(list)) {
      const el = document.createElement("div");
      el.className = "setting-card";
      el.setAttribute("role", "radio");
      el.tabIndex = 0;
      el.setAttribute("aria-checked", key === selected);
      el.innerHTML = `<div class="icn">${ic(icons[key] || "map", 30)}</div>
        <div class="n">${this.esc(item.name)}</div><div class="d">${this.esc(item.description)}</div>`;
      const pick = () => {
        $$(".setting-card", grid).forEach((c) => c.setAttribute("aria-checked", "false"));
        el.setAttribute("aria-checked", "true");
        onPick(key);
      };
      el.onclick = pick;
      el.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } };
      grid.appendChild(el);
    }
  },

  async renderSettings() {
    if (!this.settingsList) {
      try { this.settingsList = await api.req("GET", "/api/settings-list"); }
      catch (e) { this.toast(e.message, "err"); return; }
    }
    this._renderCards("#setting-grid", this.settingsList, this.selectedSetting, (key) => {
      this.selectedSetting = key;
      $("#custom-desc-row").hidden = key !== "custom";
      if (this.selectedTemplate) {  // выбрали свой мир — шаблон больше не нужен
        this.selectedTemplate = "";
        this.renderTemplates();
      }
    }, SETTING_ICONS);
    $("#custom-desc-row").hidden = this.selectedSetting !== "custom";
  },

  async renderTemplates() {
    const grid = $("#template-grid");
    if (!grid) return;
    if (!this.templatesList) {
      try { this.templatesList = await api.req("GET", "/api/templates"); }
      catch (e) { this.toast(e.message, "err"); return; }
    }
    grid.innerHTML = "";
    for (const t of this.templatesList) {
      const el = document.createElement("div");
      el.className = "setting-card";
      el.setAttribute("role", "radio");
      el.tabIndex = 0;
      el.setAttribute("aria-checked", t.id === this.selectedTemplate);
      const meta = MODE_META[t.mode] || MODE_META.classic;
      el.innerHTML = `<div class="icn">${ic(meta.icon, 24)}</div>
        <div class="n">${this.esc(t.title)} <span class="badge">${meta.name}</span></div>
        <div class="d">${this.esc(t.description)}</div>`;
      const pick = () => {
        this.selectedTemplate = t.id;
        this.selectedMode = t.mode;
        $$(".setting-card", grid).forEach((c) => c.setAttribute("aria-checked", "false"));
        el.setAttribute("aria-checked", "true");
        $("#custom-desc-row").hidden = true;   // свой мир больше не участвует
        this.renderModes();
      };
      el.onclick = pick;
      el.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } };
      grid.appendChild(el);
    }
  },

  async renderModes() {
    if (!this.modesList) {
      try { this.modesList = await api.req("GET", "/api/modes"); }
      catch (e) { this.toast(e.message, "err"); return; }
    }
    const icons = Object.fromEntries(Object.keys(this.modesList).map((k) => [k, MODE_META[k]?.icon || "dice"]));
    this._renderCards("#mode-grid", this.modesList, this.selectedMode, (key) => { this.selectedMode = key; }, icons);
  },

  async createGame() {
    const custom = $("#custom-desc").value.trim();
    if (!this.selectedTemplate && this.selectedSetting === "custom" && custom.length < 10) {
      this.toast("Опишите свой мир хотя бы парой фраз", "err");
      $("#custom-desc").focus();
      return;
    }
    let game;
    const masterEl = document.querySelector('input[name="master"]:checked');
    try {
      game = await api.req("POST", "/api/games", {
        title: $("#game-title").value.trim(),
        setting_key: this.selectedTemplate ? "custom" : this.selectedSetting,
        custom_desc: this.selectedTemplate ? "" : custom,
        mode: this.selectedMode,
        length: $("#length-sel").value,
        template_id: this.selectedTemplate,
        master: masterEl ? masterEl.value : "ai",
        campaign: !!$("#campaign-on").checked,
      });
    } catch (e) { this.toast(e.message, "err"); return; }
    if (game.campaign_title) this.toast(`Кампания «${game.campaign_title}» начата — мир запомнит эту партию и следующих героев`, "ok");
    LS.set("sf_last_game", game.id);   // F5 во время создания героя вернёт сюда
    this.pendingGameId = game.id;
    this.pendingGameIsNew = true;
    this.openCharScreen(game);
  },

  openCharScreen(game, guest = false) {
    this.show("char");
    this._charGuest = guest;
    $("#char-title").textContent = guest
      ? `Ваш герой — ${game.setting.name}`
      : `Герой — ${game.setting.name}`;
    $("#char-preview").innerHTML = "";
    $("#char-answers").value = "";
    $("#char-manual").hidden = true;
    $("#btn-gen-char").disabled = false;
    $("#btn-gen-char").innerHTML = ic("sparkles") + "Создать с помощью ИИ";
    this.renderHeroes();
    if (guest) $("#hero-lib").hidden = true;  // библиотека — хозяйская
    nextFrame(() => $("#char-answers").focus());
  },

  // ---------- библиотека героев (листы для новых партий) ----------
  async renderHeroes() {
    const wrap = $("#hero-lib"), box = $("#hero-list");
    try { this._heroes = await api.req("GET", "/api/heroes"); }
    catch (e) { this._heroes = []; }
    // библиотека — хозяйская: гостю не показываем даже если она непуста
    wrap.hidden = !this._heroes.length || !!this._charGuest;
    box.innerHTML = "";
    for (const h of this._heroes.slice(0, 12)) {
      const c = h.character || {};
      const b = document.createElement("button");
      b.type = "button";
      b.className = "hero-card";
      b.innerHTML = `<span class="hc-main"><b>${this.esc(c.name || "Герой")}</b>` +
        `<span class="hc-sub">${this.esc([c.race, c["class"]].filter(Boolean).join(" · "))}</span></span>` +
        `<span class="hc-del" title="Убрать из библиотеки" role="button" tabindex="-1">${ic("trash", 13)}</span>`;
      b.onclick = () => this.useHero(h.id);
      b.querySelector(".hc-del").addEventListener("click", (ev) => {
        ev.stopPropagation();
        this.deleteHero(h.id);
      });
      box.appendChild(b);
    }
  },

  async useHero(id) {
    const h = (this._heroes || []).find((x) => x.id === id);
    if (!h || !h.character || this.busy) return;
    try {
      if (this.pendingMp) {
        const gid = this.pendingMp.game_id;
        const char = await api.req("POST", `/api/games/${gid}/mp/character`,
          { secret: this.pendingMp.secret, character: h.character });
        this.pendingMp = null;
        this.renderCharPreview(char);
        this._charTimer = setTimeout(() => this.openGame(gid), 900);
        return;
      }
      const char = await api.req("POST", `/api/games/${this.pendingGameId}/character`, { character: h.character });
      this.renderCharPreview(char);
      this.game = await api.req("GET", `/api/games/${this.pendingGameId}`);
      this.pendingGameIsNew = false;
      this._charTimer = setTimeout(() => this.startGame(), 900);
    } catch (e) { this.toast(e.message, "err"); }
  },

  async deleteHero(id) {
    const ok = await this.dialog({ title: "Убрать героя из библиотеки?", ok: "Убрать", danger: true });
    if (!ok) return;
    try { await api.req("DELETE", `/api/heroes/${id}`); this.renderHeroes(); }
    catch (e) { this.toast(e.message, "err"); }
  },

  async saveHero() {
    const c = this.game?.character;
    if (!c || !c.name) { this.toast("Сначала создайте героя", "info"); return; }
    try {
      const r = await api.req("POST", "/api/heroes", { character: c });
      this.toast("Герой сохранён в библиотеку", "ok");
      this._achvToasts(r.achievements);
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ---------- карточки мира: импорт/экспорт JSON ----------
  async importCard() {
    const text = await this.dialog({ title: "Импорт карточки мира",
      text: "Вставьте JSON карточки — экспорт из другой партии или кампании Сказителя",
      ok: "Импортировать", input: { placeholder: '{ "title": "…", "description": "…" }' } });
    if (!text || !text.trim()) return;
    let card;
    try { card = JSON.parse(text); }
    catch (e) { this.toast("Это не JSON: " + e.message, "err"); return; }
    await this._createFromCard(card);
  },

  // карточка мира -> новая партия (вставленная текстом или выбранная файлом); с галочкой
  // «Начать кампанию» мир карточки становится книгой мира, а партия — первым рассказом
  async _createFromCard(card) {
    const on = await this.dialog({
      title: "Импортировать карточку мира?", ok: "Импортировать",
      text: "Партия начнётся в этом мире. С галочкой мир станет кампанией: знания и кодекс перейдут новым героям, а завершённые партии оставят итог и наследие героя.",
      check: { label: "Начать кампанию", value: false },
    });
    if (!on) return;
    let game;
    try { game = await api.req("POST", "/api/import/card", { card, campaign: !!on.checked }); }
    catch (e) { this.toast(e.message, "err"); return; }
    if (game.campaign_title) this.toast(`Кампания «${game.campaign_title}» начата — мир запомнит эту партию и следующих героев`, "ok");
    LS.set("sf_last_game", game.id);
    this.pendingGameId = game.id;
    this.pendingGameIsNew = true;
    this.openCharScreen(game);
  },

  importCardPick() { $("#card-file").click(); },

  async importCardFile() {
    const box = $("#card-file");
    const f = box.files && box.files[0];
    box.value = "";   // тот же файл можно выбрать снова
    if (!f) return;
    let card;
    try { card = JSON.parse(await f.text()); }
    catch (e) { this.toast("Это не JSON: " + e.message, "err"); return; }
    const data = card && typeof card === "object" && !Array.isArray(card) ? card.data : null;
    const spec = typeof card?.spec === "string" ? card.spec : "";
    // карточка персонажа: заявлена спецификацией chara_card* либо (без спецификации) плоский
    // объект персонажа; лорбук с полем name — не персонаж
    const isCharacter = spec.startsWith("chara_card")
      || (!spec && !!data && typeof data === "object" && "name" in data && !("entries" in data))
      || (!spec && !!card && typeof card === "object" && !("title" in card) && "name" in card
          && ("first_mes" in card || "personality" in card));
    if (isCharacter) {
      this.toast("Это карточка персонажа SillyTavern — её импортируют внутри партии: «Знания мира», кнопка «НПС из карточки»", "info");
      return;
    }
    // лорбук без заголовка: имя миру даёт книга или файл, описание — черновое, правится в знаниях мира
    const book = data?.entries ? data : card?.entries ? card : null;
    if (book) {
      const n = Array.isArray(book.entries) ? book.entries.length : Object.keys(book.entries || {}).length;
      card = { title: String(book.name || f.name.replace(/\.json$/i, "")).slice(0, 60),
               description: book.description || `Мир собран из лорбука «${f.name}»: ${n} записей знаний`,
               lore: book };
      if (!book.description) this.toast("Лорбук без описания мира: описание черновое — допишите его в знаниях мира", "info");
    }
    await this._createFromCard(card);
  },

  // ---------- карточки персонажей SillyTavern: PNG со встроенными данными, JSON, CHARX ----------
  importCharCard(who) {
    this._cardWho = who === "companion" ? "companion" : "npc";
    $("#stcard-file").click();
  },

  async fileB64(file) {
    const bytes = new Uint8Array(await file.arrayBuffer());
    let bin = "";
    const CHUNK = 32768;
    for (let i = 0; i < bytes.length; i += CHUNK) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
    return btoa(bin);
  },

  async importCharCardFile() {
    const box = $("#stcard-file");
    const f = box.files && box.files[0];
    box.value = "";   // ту же карточку можно выбрать снова
    if (!f) return;
    const who = this._cardWho;
    let data;
    try {
      // двоичные форматы (PNG, CHARX) уходят base64, JSON — текстом: сервер разбирает все три
      data = /\.json$/i.test(f.name) ? await f.text() : await this.fileB64(f);
    } catch (e) { this.toast("Файл не читается: " + e.message, "err"); return; }
    const url = `/api/games/${this.game.id}/import/character`;
    let r;
    try {
      r = await api.req("POST", url, { data, who });
    } catch (e) {
      // запись или спутник уже есть (409): спрашиваем и повторяем с заменой
      if (e.status !== 409) { this.toast("Карточка не импортирована: " + e.message, "err"); return; }
      const yes = await this.dialog({ title: "Заменить?", text: e.message, ok: "Заменить", danger: true });
      if (!yes) return;
      try { r = await api.req("POST", url, { data, who, replace: true }); }
      catch (e2) { this.toast("Карточка не импортирована: " + e2.message, "err"); return; }
    }
    this.game.lore = r.lore;
    if (r.who === "companion") this.game.companion = r.companion;
    this.renderLore();
    if (r.who === "companion") this.editComp();   // окно спутника: поля и портрет уже из карточки
    const face = r.portrait ? "портрет из карточки" : "портрета нет — карточка без картинки";
    const note = r.backfilled ? " (данные из чанка chara — карточка V2)" : "";
    this.toast(r.who === "companion"
      ? `«${r.name}» теперь спутник героя: записей знаний ${r.lore_added}, ${face}${note}`
      : `«${r.name}» добавлен в знания мира: записей ${r.lore_added}, ${face}${note}`, "ok");
  },

  exportCard() { window.open(`/api/games/${this.game.id}/export/card`, "_blank"); },

  // ---------- архив партии: сейв с картинками одним файлом ----------
  exportArchive() { window.open(`/api/games/${this.game.id}/export/archive`, "_blank"); },

  importArchive() { $("#archive-file").click(); },

  async importArchiveFile() {
    const box = $("#archive-file");
    const f = box.files && box.files[0];
    box.value = "";   // тот же файл можно выбрать снова
    if (!f) return;
    try {
      // архив уходит телом запроса как есть: JSON-обёртка только раздует его
      const r = await fetch("/api/import/archive", { method: "POST", body: f, headers: { "Content-Type": "application/zip" } });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(readableError(r.status, body.detail));
      const got = body.imported ? body.imported.images : 0;
      const lost = body.imported && body.imported.missing ? `, ещё ${body.imported.missing} не нашлось в архиве` : "";
      const home = body.campaign_detached ? "; кампания остаётся дома — партия самостоятельная" : "";   // кампания — другой файл, в архиве её нет
      this.toast(`Партия «${body.title}» импортирована: картинок ${got}${lost}${home}`, "ok");
      await this.renderGameList();
    } catch (e) { this.toast("Импорт не прошёл: " + e.message, "err"); }
  },

  // ---------- достижения (глобальные вехи по всем партиям) ----------
  async openAchievements() {
    let data;
    try { data = await api.req("GET", "/api/achievements"); }
    catch (e) { this.toast(e.message, "err"); return; }
    const grid = $("#achv-grid");
    grid.innerHTML = "";
    for (const a of data.achievements) {
      const el = document.createElement("div");
      el.className = "achv";
      if (!a.unlocked) el.classList.add("locked");
      const pct = Math.min(100, Math.round(100 * (a.progress || 0) / a.goal));
      el.innerHTML = `
        <div class="a-ic">${ic(a.unlocked ? a.icon : "lock", 20)}</div>
        <div class="a-t">${this.esc(a.title)}</div>
        <div class="a-d">${this.esc(a.desc)}</div>
        <div class="a-bar" title="${a.progress || 0} из ${a.goal}"><i style="width:${pct}%"></i></div>`;
      grid.appendChild(el);
    }
    $("#achv-modal").hidden = false;
  },

  closeAchv() { $("#achv-modal").hidden = true; },

  // ---------- модели движка: что нашёл автодетект run_kobold.bat ----------
  async _renderModelsInfo() {
    const line = $("#models-line");
    if (!line) return;
    line.textContent = "Модели движка: узнаю…";
    line.className = "diag-out";
    let info;
    try { info = await api.req("GET", "/api/models-info"); }
    catch (e) { line.textContent = "Модели движка: недоступно (" + e.message + ")"; return; }
    const pk = info.picked;
    if (!pk) {
      const n = (info.available?.ggufs || []).length;
      line.textContent = n
        ? `Модели движка: найдено файлов ${n}, но движок ещё не запускался батником с автодетектом (models_pick.json нет)`
        : "Модели движка: папка stack/models пуста или не найдена";
      return;
    }
    const un = pk.unloaded;
    if (un === true || un === "full") {
      line.className = "diag-out";
      line.title = "";
      line.textContent = "Модели движка выгружены: обе ветки на внешних API — ресурсы свободны, процесс жив; переключение обратно вернёт модели без перезапуска";
      return;
    }
    let text;
    if (un === "text") {
      // мастер выгружен — работает только художник: его и показываем,
      // включая подсветку рассинхрона стиля (стиль влияет именно на художника)
      text = pk.image
        ? `Художник: ${pk.image}${pk.image_gb ? ` (${pk.image_gb} ГБ)` : ""}${pk.style ? `, стиль ${pk.style}` : ", стиль неизвестен"}`
        : "Художник: не найден";
      text += " · мастер выгружен (текст на внешнем API) — VRAM свободна; возврат к локальному мастеру вернёт модель без перезапуска";
    } else if (un === "image") {
      text = `Мастер: ${pk.text}${pk.text_gb ? ` (${pk.text_gb} ГБ)` : ""}`;
      text += " · художник выгружен (картинки на внешнем API) — память свободна; возврат к локальному художнику вернёт модель без перезапуска";
    } else {
      text = `Мастер: ${pk.text}${pk.text_gb ? ` (${pk.text_gb} ГБ)` : ""}`;
      text += pk.image
        ? ` · Художник: ${pk.image}${pk.image_gb ? ` (${pk.image_gb} ГБ)` : ""}${pk.style ? `, стиль ${pk.style}` : ", стиль неизвестен"}`
        : pk.image_disabled
          ? " · Художник: отключён при запуске (движок поднялся только с текстом)"
          : " · Художник: не найден";
    }
    if (pk.last_error) text += ` · последний запуск не удался: ${pk.last_error}`;
    const hw = pk.hw || {};
    if (hw.vram_gb) {
      const layers = hw.layers_total && un !== "text" ? `, слоёв ${pk.gpul}/${hw.layers_total} в VRAM` : "";
      text += ` · ${hw.gpu ? `${hw.gpu}, ` : ""}VRAM ${hw.vram_gb} ГБ${layers}`;
    }
    line.textContent = text;
    if (info.style_mismatch) {
      line.className = "diag-out err";
      line.title = "Стиль в настройках не совпадает с моделью художника — steps/промпты не подойдут";
      line.textContent += ` — стиль настроек «${info.current_style}» не совпадает!`;
    } else {
      line.title = "";
    }
  },

  // ---------- локальные модели движка: выбор и горячая смена ----------
  async fillEngineModels() {
    const selT = $("#set-engine-text"), selI = $("#set-engine-image");
    if (!selT || !selI) return;
    let info;
    try { info = await api.req("GET", "/api/models-info"); }
    catch (e) {
      selT.innerHTML = ""; selI.innerHTML = "";
      selT.disabled = selI.disabled = true;
      return;
    }
    const ggufs = (info.available && info.available.ggufs) || [];
    const pk = info.picked || {};
    const fill = (sel, list, cur, tail) => {
      const opts = [""].concat(list.map((g) => g.name)).concat(tail ? [tail.value] : []);
      sel.innerHTML = "";
      for (const v of opts) {
        const o = document.createElement("option");
        o.value = v;
        if (!v) { o.textContent = sel === selT ? "автоматически — крупнейший GGUF" : "автоматически — по семейству"; }
        else if (tail && v === tail.value) { o.textContent = tail.label; }
        else {
          const g = list.find((x) => x.name === v);
          o.textContent = `${g.name}${g.size_gb ? ` (${g.size_gb} ГБ)` : ""}`;
        }
        sel.appendChild(o);
      }
      const want = cur && opts.includes(cur) ? cur : "";
      sel.value = want;
      sel.disabled = false;
    };
    fill(selT, ggufs.filter((g) => !g.image), pk.text || "", null);
    fill(selI, ggufs.filter((g) => g.image), pk.image || "",
         { value: "__none__", label: "без художника (только текст)" });
  },

  async applyEngineModels(ev) {
    const out = $("#enginemodels-out");
    if (this._engineReloading) {
      this.toast("Модели уже перезагружаются — дождитесь завершения", "info");
      return;
    }
    const btn = ev && ev.target ? ev.target.closest("button") : null;
    const disarm = () => { this._engineReloading = false; if (btn) btn.disabled = false; };
    this._engineReloading = true;
    if (btn) btn.disabled = true;
    const body = { text: $("#set-engine-text").value, image: $("#set-engine-image").value };
    if (body.image === "__none__") { body.image = ""; body.no_sd = true; }
    out.className = "diag-out";
    out.textContent = "Применяю…";
    let r;
    try { r = await api.req("PUT", "/api/engine/models", body); }
    catch (e) { out.className = "diag-out err"; out.textContent = "Не вышло: " + e.message; disarm(); return; }
    if (!r.changed) {
      out.textContent = "Уже загружены эти модели — ничего не менял";
      disarm();
      return;
    }
    if (r.pending) {
      // движок ещё перезагружает прошлый выбор: вторую перезагрузку он не переживёт
      out.className = "diag-out";
      out.textContent = "Движок ещё перезагружает прошлый выбор — нажмите «Применить» ещё раз через пару минут, выбор доедет";
      disarm();
      return;
    }
    out.textContent = "Перезагружаю модель в движке…";
    // движок отдаёт имя без расширения ("koboldcpp/имя") — сравниваем по стволу
    const want = (r.text || "").toLowerCase().replace(/\.(gguf|kcpps|kcppt)$/i, "");
    const t0 = Date.now();
    let mismatch = 0;
    for (;;) {
      await new Promise((res) => setTimeout(res, 3000));
      let st;
      try { st = await api.req("GET", "/api/engine/models/status"); }
      catch (e) { st = null; }
      if (st && st.up && st.model) {
        const got = String(st.model).toLowerCase();
        if (got === want) {
          out.textContent = `Готово: мастер ${st.model}` + (r.image ? `, художник ${r.image}` : "");
          this._renderModelsInfo();
          disarm();
          return;
        }
        mismatch += 1;   // движок жив, но модель другая: не принята либо откат
        if (mismatch >= 3) {
          out.className = "diag-out err";
          out.textContent = `Движок вернулся с прежней моделью (${st.model}) — новая не поднялась, подробности в консоли движка`;
          this._renderModelsInfo();
          disarm();
          return;
        }
      } else if (st && st.up && !st.model && r.unloaded) {
        // поднялся без текстовой модели — так и задумано: мастер на внешнем API,
        // грузили только художника (или ничего — обе ветки внешние)
        out.textContent = r.unloaded === "full"
          ? "Готово: модели не грузились — обе ветки на внешних API"
          : `Готово: художник ${r.image || "?"} загружен, мастер остался выгруженным (внешний API)`;
        this._renderModelsInfo();
        disarm();
        return;
      } else {
        mismatch = 0;   // порт лежит — модель грузится, это нормально
      }
      if (Date.now() - t0 > 180000) {
        out.className = "diag-out err";
        out.textContent = "Движок не вернулся за 3 минуты — посмотрите консоль движка (лог загрузки там)";
        disarm();
        return;
      }
    }
  },

  // ---------- редактор промптов: варианты ролей, импорт/экспорт ----------
  async openPrompts() {
    $("#prompts-modal").hidden = false;
    $("#pr-out").textContent = ""; $("#pr-out").className = "diag-out";
    try { this._pr = await api.req("GET", "/api/prompts"); }
    catch (e) { this.toast(e.message, "err"); return; }
    const sel = $("#pr-role");
    sel.innerHTML = "";
    for (const r of this._pr.roles) {
      const o = document.createElement("option");
      o.value = r.id; o.textContent = r.name;
      sel.appendChild(o);
    }
    this._prShow();
  },

  closePrompts() { $("#prompts-modal").hidden = true; },

  _prShow() {
    const j = this._pr;
    if (!j) return;
    const role = $("#pr-role").value;
    const sel = $("#pr-variant");
    sel.innerHTML = "";
    const names = [j.standard].concat(Object.keys((j.variants && j.variants[role]) || {}));
    for (const n of names) {
      const o = document.createElement("option");
      o.value = n; o.textContent = n;
      sel.appendChild(o);
    }
    sel.value = (j.active && j.active[role]) || j.standard;
    this._prVariantShow();
  },

  _prVariantShow() {
    const j = this._pr;
    if (!j) return;
    const role = $("#pr-role").value;
    const name = $("#pr-variant").value;
    const entry = j.roles.find(r => r.id === role) || {};
    let parts = {};
    if (name === j.standard) parts = entry.parts_default || {};
    else parts = (j.variants && j.variants[role] && j.variants[role][name]) || {};
    $("#pr-system").value = parts.system || "";
    const hasUser = !!(entry.parts_default && "user" in entry.parts_default);
    $("#pr-user-row").hidden = !hasUser;
    $("#pr-user").value = parts.user || "";
    const bits = [];
    for (const [part, list] of Object.entries(entry.vars || {})) {
      if (list && list.length) bits.push(part + ": " + list.map(v => "${" + v + "}").join(" "));
    }
    $("#pr-vars").textContent = bits.length
      ? "Переменные шаблона (подставляются сами): " + bits.join(" · ")
      : "В этой роли переменных нет — текст целиком ваш.";
  },

  prRoleSwitch() { this._prShow(); },
  prVariantSwitch() { this._prVariantShow(); },

  _prParts() {
    const parts = { system: $("#pr-system").value };
    if (!$("#pr-user-row").hidden) parts.user = $("#pr-user").value;
    return parts;
  },

  async prSave() {
    const out = $("#pr-out");
    const j = this._pr;
    if (!j) return;
    const role = $("#pr-role").value;
    const name = $("#pr-variant").value;
    if (name === j.standard) {
      out.className = "diag-out err";
      out.textContent = "Стандартный вариант неизменяем — нажмите «Новый вариант» и сохраните копию";
      return;
    }
    try {
      const r = await api.req("PUT", `/api/prompts/${encodeURIComponent(role)}/variant`,
                              { name, parts: this._prParts() });
      out.className = "diag-out ok";
      out.textContent = r.updated ? "Вариант обновлён и активирован" : "Вариант сохранён и активирован";
      await this.openPrompts();
    } catch (e) {
      out.className = "diag-out err";
      out.textContent = "Не вышло: " + e.message;
    }
  },

  async prNewVariant() {
    const name = await this.dialog({ title: "Новый вариант промпта", ok: "Создать",
                                     input: { value: "", placeholder: "имя варианта, до 60 символов" } });
    if (!name || !name.trim()) return;
    const role = $("#pr-role").value;
    try {
      await api.req("PUT", `/api/prompts/${encodeURIComponent(role)}/variant`,
                    { name: name.trim(), parts: this._prParts() });
      const out = $("#pr-out");
      out.className = "diag-out ok";
      out.textContent = "Вариант создан из текущего текста редактора";
      await this.openPrompts();
    } catch (e) { this.toast("Не вышло: " + e.message, "err"); }
  },

  async prDeleteVariant() {
    const j = this._pr;
    if (!j) return;
    const role = $("#pr-role").value;
    const name = $("#pr-variant").value;
    if (name === j.standard) { this.toast("Стандартный вариант удалить нельзя", "info"); return; }
    const ok = await this.dialog({ title: `Удалить вариант «${name}»?`, ok: "Удалить", danger: true });
    if (!ok) return;
    try {
      await api.req("DELETE", `/api/prompts/${encodeURIComponent(role)}/variant/${encodeURIComponent(name)}`);
      await this.openPrompts();
    } catch (e) { this.toast("Не вышло: " + e.message, "err"); }
  },

  prExport() {
    const a = document.createElement("a");
    a.href = "/api/prompts/export";
    a.download = "skazitel-prompts.json";
    document.body.appendChild(a);
    a.click();
    a.remove();
    const out = $("#pr-out");
    out.className = "diag-out";
    out.textContent = "Файл skazitel-prompts.json скачивается";
  },

  prImport() { $("#pr-file").click(); },

  async prImportFile() {
    const f = $("#pr-file").files && $("#pr-file").files[0];
    $("#pr-file").value = "";
    if (!f) return;
    let data;
    try { data = JSON.parse(await f.text()); }
    catch (e) { this.toast("Это не JSON: " + e.message, "err"); return; }
    try {
      const r = await api.req("POST", "/api/prompts/import", { data });
      this.toast(`Импортировано: добавлено ${r.added}, обновлено ${r.updated}`, "ok");
      await this.openPrompts();
    } catch (e) { this.toast("Импорт не прошёл: " + e.message, "err"); }
  },

  // ---------- генератор находок (идеи предметов от мастера) ----------
  async genLoot() {
    if (this.busy) return;
    this.setBusy(true);
    try {
      const loot = await api.req("POST", `/api/games/${this.game.id}/loot`, { hint: "" });
      if (!loot.items?.length) { this.toast("Генератор не придумал ни одной находки", "info"); return; }
      const lines = loot.items.map((i) => `— ${i.name} (${i.rarity}): ${i.note}`);
      const text = `Мешок находок по мотивам мира «${this.game.setting.name}»:\n\n${lines.join("\n")}\n\nЗолото в тайнике: ${loot.gold} (прибавьте кнопкой «+» у золота)`;
      const ok = await this.dialog({ title: "Генератор находок", text, ok: "Всё в инвентарь" });
      if (ok) {
        const before = (this.game.character?.inventory || []).length;
        const items = [...(this.game.character?.inventory || []), ...loot.items.map((i) => i.name)];
        const r = await api.req("PUT", `/api/games/${this.game.id}/inventory`, { items });
        this.game.character.inventory = r.items;
        this.renderSheet();
        const added = r.items.length - before;
        this.toast(added < loot.items.length
          ? `В инвентарь влезло ${added} из ${loot.items.length} — лимит 30 предметов`
          : "Находки в инвентаре — решайте, что оставить", "ok");
      }
    } catch (e) { this.toast(e.message, "err"); }
    finally { this.setBusy(false); }
  },

  async cancelChar() {
    // отменяем отложенный автозапуск партии (превью героя ещё не сменилось экраном)
    clearTimeout(this._charTimer);
    // гость передумал: освобождаем место и возвращаемся к приглашению
    if (this._charGuest && this.mp) {
      const gid = this.pendingMp?.game_id;
      this.pendingMp = null;
      if (gid) {
        try { await api.req("POST", `/api/games/${gid}/mp/leave`, { secret: this.mp.secret }); }
        catch (e) { /* seat уже свободен */ }
        LS.del(`sf_mp_${gid}`);
        LS.del("sf_last_game");
      }
      this.mp = null;
      this._charGuest = false;
      if (this._joinToken) { await this.showJoin(this._joinToken); return; }
      // токен не сохранился (F5 и переходы): хозяйское меню гостю не показываем
      location.href = "/";
      return;
    }
    // новая партия без героя не должна оставаться сиротой в меню
    if (this.pendingGameIsNew && this.pendingGameId) {
      try { await api.req("DELETE", `/api/games/${this.pendingGameId}`); } catch (e) { /* уже удалена */ }
    }
    this.pendingGameIsNew = false;
    this.pendingGameId = null;
    this._charGuest = false;
    await this.showMenu();
  },

  // ================= персонаж =================
  toggleManual() {
    const f = $("#char-manual");
    f.hidden = !f.hidden;
    if (!f.hidden) $("#m-name").focus();
  },

  async generateCharacter() {
    const btn = $("#btn-gen-char");
    if (btn.disabled) return;
    const answers = $("#char-answers").value.trim();
    btn.disabled = true;
    btn.innerHTML = ic("clock", 16) + "Мастер придумывает…";
    try {
      const char = this.pendingMp
        ? await api.req("POST", `/api/games/${this.pendingMp.game_id}/mp/character`,
            { secret: this.pendingMp.secret, answers })
        : await api.req("POST", `/api/games/${this.pendingGameId}/character`, { answers });
      if (this.pendingMp) {
        const gid = this.pendingMp.game_id;
        this.pendingMp = null;
        this.renderCharPreview(char);
        // герой гостя живёт в его сиде — сразу открываем партию
        this._charTimer = setTimeout(() => this.openGame(gid), 1100);
        return;
      }
      this.renderCharPreview(char);
      this.game = await api.req("GET", `/api/games/${this.pendingGameId}`);
      this.pendingGameIsNew = false;
      this._charTimer = setTimeout(() => this.startGame(), 1100);
    } catch (e) {
      this.toast(e.message, "err");
      btn.disabled = false;
      btn.innerHTML = ic("sparkles") + "Создать с помощью ИИ";
    }
  },

  async saveManualCharacter() {
    const v = (id) => parseInt($(id).value, 10);
    const num = (id, lo, hi, def) => Math.min(hi, Math.max(lo, isNaN(v(id)) ? def : v(id)));
    const char = {
      name: $("#m-name").value.trim() || "Безымянный",
      race: $("#m-race").value.trim(),
      class: $("#m-class").value.trim(),
      appearance: $("#m-appearance").value.trim(),
      personality: $("#m-personality").value.trim(),
      gold: num("#m-gold", 0, 99999, 10),
      stats: {
        str: num("#m-str", 6, 18, 10), dex: num("#m-dex", 6, 18, 10), con: num("#m-con", 6, 18, 10),
        int: num("#m-int", 6, 18, 10), wis: num("#m-wis", 6, 18, 10), cha: num("#m-cha", 6, 18, 10),
      },
      inventory: $("#m-inventory").value.split(",").map((s) => s.trim()).filter(Boolean).slice(0, 12),
      abilities: [],
    };
    if (!char.race || !char.class) { this.toast("Укажите хотя бы расу и класс героя", "err"); return; }
    try {
      if (this.pendingMp) {
        const gid = this.pendingMp.game_id;
        const saved = await api.req("POST", `/api/games/${gid}/mp/character`,
          { secret: this.pendingMp.secret, character: char });
        this.pendingMp = null;
        this.renderCharPreview(saved);
        this._charTimer = setTimeout(() => this.openGame(gid), 700);
        return;
      }
      const saved = await api.req("POST", `/api/games/${this.pendingGameId}/character`, { character: char });
      this.renderCharPreview(saved);
      this.game = await api.req("GET", `/api/games/${this.pendingGameId}`);
      this.pendingGameIsNew = false;
      this._charTimer = setTimeout(() => this.startGame(), 700);
    } catch (e) { this.toast(e.message, "err"); }
  },

  renderCharPreview(c) {
    const stat = (k) => `<span>${STAT_RU[k]} <b>${c.stats[k]}</b></span>`;
    $("#char-preview").innerHTML = `
      <div class="sheet-preview">
        <h3>${this.esc(c.name)}</h3>
        <div class="muted">${this.esc(c.race)} · ${this.esc(c.class)}</div>
        ${c.appearance ? `<div style="margin-top:8px">${this.esc(c.appearance)}</div>` : ""}
        ${c.personality ? `<div class="muted" style="margin-top:4px">${this.esc(c.personality)}</div>` : ""}
        <div class="row">${Object.keys(STAT_RU).map(stat).join("")}</div>
        <div class="row">
          <span>${ic("heart", 14)} <b>${c.hp}/${c.max_hp}</b></span>
          <span>${ic("coin", 14)} <b>${c.gold}</b></span>
          <span>${ic("bag", 14)} ${this.esc((c.inventory || []).join(", ")) || "—"}</span>
        </div>
      </div>`;
  },

  // ================= игра =================
  async openGame(id) {
    let game;
    try { game = await api.req("GET", `/api/games/${id}`); }
    catch (e) { this.toast(e.message, "err"); return; }
    // черновик действия стираем только при переходе в ДРУГУЮ партию:
    // боковые сохранения (кодекс/летопись/версии) вызывают openGame для
    // обновления — набранный текст не должен пропадать. Идём по _lastGameId:
    // showMenu уже занулил this.game, но id помнит
    if (this._lastGameId && this._lastGameId !== id) $("#action").value = "";
    this._lastGameId = id;
    LS.set("sf_last_game", id);        // запомнить партию — F5 вернёт в неё
    this.mp = this._mpCredsFor(id);    // мои мультиплеер-креды, если есть
    if (!game.character) {
      // партия создана, но герой не сделан — возвращаемся к его созданию
      this.pendingGameId = id;
      this.pendingGameIsNew = false;
      this.openCharScreen(game);
      return;
    }
    // гость без героя возвращается к его созданию (например, после F5); наблюдатель входит без героя
    if (game.mp && this.mp) {
      const self = (game.mp.players || []).find((p) => p.player_id === this.mp.player_id);
      if (self && !self.is_host && !self.hero && !self.spectator) {
        this.pendingMp = { game_id: id, secret: this.mp.secret };
        this.openCharScreen(game, true);
        return;
      }
    }
    this.game = game;
    this.pendingGameId = null;
    this.startGame();
  },

  startGame() {
    if (!this.game) return;  // партию отменили (кнопка «Назад» во время превью героя)
    this.show("game");
    const mode = this.game.mode || "classic";
    const meta = MODE_META[mode] || MODE_META.classic;
    $("#g-title").textContent = `${this.game.title} · ${this.game.setting.name}`;
    $("#g-mode").innerHTML = ic(meta.icon, 14) + meta.name
      + (this.game.master_mode === "human" ? " · вы ведёте" : "");
    // в режиме «вы ведёте» поле ввода — сцена мастера, а не действие героя
    $("#action").placeholder = this.game.master_mode === "human"
      ? "Что происходит? Опишите сцену — герой ответит…  (Enter — отправить)"
      : "Что делает ваш герой?  (Enter — отправить, Shift+Enter — новая строка)";
    const vnBox = $("#vn-action");
    if (vnBox) vnBox.placeholder = this.game.master_mode === "human"
      ? "Что происходит? Опишите сцену…  (Enter — отправить)"
      : "Что делает ваш герой?  (Enter — отправить, Shift+Enter — новая строка)";
    $("#dice-sec").hidden = mode === "novel";
    $("#auto-image").checked = this.autoImage;
    $("#dice-crit").checked = !!this.game.dice_crit;
    this.renderSheet();
    this.rebuildChat();
    this.renderGallery();
    this.renderChronicle();
    this.renderLore();
    this.initSampler();
    this.updateCtx(this.game.ctx);
    this.renderTTS();
    this._syncFinishBtn();
    this._mpSetup();
    this._engineStart();
    this._imgqStart();
    this.setBusy(false);
    fitAction();
    this.pinToBottom();
    nextFrame(() => nextFrame(() => $("#action").focus({ preventScroll: true })));
  },

  // Прокрутить чат вниз и удерживать его внизу, пока высота контента не стабилизируется
  // (шрифты Georgia подгружаются позже первого кадра и высота сообщений меняется).
  // Наблюдение за размером здесь не годится: колбэки не срабатывают без отрисовки
  // (фоновая вкладка), поэтому — короткая серия проверок по таймеру.
  pinToBottom() {
    const chat = $("#chat");
    clearInterval(this._pinInt);
    let last = -1, stable = 0, ticks = 0;
    this._pinInt = setInterval(() => {
      if (!this.autoScroll) { clearInterval(this._pinInt); return; }
      chat.scrollTop = chat.scrollHeight;
      stable = chat.scrollHeight === last ? stable + 1 : 0;
      last = chat.scrollHeight;
      if (++ticks > 40 || stable >= 8) clearInterval(this._pinInt);  // не дольше ~2 с
    }, 50);
  },

  setBusy(on) {
    if (on) this.pauseImmersion?.();
    this.busy = on;
    $("#btn-send").disabled = on || !!this.mp?.spectator;   // наблюдателю отправлять нечего
    $("#btn-regen").disabled = on;
    $("#btn-cont").disabled = on || !this._canContinue();
    $("#vn-cont").disabled = on || !this._canContinue();
    $("#vn-send").disabled = on;
    $$(".choices button, .sidebtns button, .dice-tools button, .vn-input button, .qbtn, .statup, .charpanel .mini, .msgtools button, .swipebar button, .cutbar button")
      .forEach((b) => { b.disabled = on || b.dataset.edge === "1"; });
  },

  _canContinue() {
    const last = this.game?.messages?.at(-1);
    // в режиме «вы ведёте» продолжать реплику героя нельзя — только новая сцена
    if (this.game?.master_mode === "human") return false;
    return !!last && last.role === "assistant" && !!last.content;
  },

  scrollChat(mode) {
    const chat = $("#chat");
    if (mode === "keep") { chat.scrollTop = this._chatTop ?? chat.scrollHeight; return; }
    if (!this.autoScroll) return;
    if (mode === "jump") chat.scrollTop = chat.scrollHeight;
    else nextFrame(() => { chat.scrollTop = chat.scrollHeight; });
  },

  _rememberScroll() { this._chatTop = $("#chat").scrollTop; },

  rebuildChat() {
    if (!this.game) return;          // меню во время стрима — перерисовывать нечего
    const chat = $("#chat");
    chat.innerHTML = "";
    this.renderChapters();
    if (!this.game.messages.length) {
      const intro = this.game.mode === "novel"
        ? `Мир: ${this.game.setting.name}.\n${this.game.setting.description}\n\nОпишите первую сцену и действия героя — или напишите «начни», и история начнётся сама.`
        : `Мир: ${this.game.setting.name}.\n${this.game.setting.description}\n\nОпишите первую сцену и действия героя — или напишите «начни», и мастер сам начнёт историю.`;
      const m = { role: "system", content: intro };
      this.renderMsg(m, -1);
    } else {
      this.game.messages.forEach((m, i) => this.renderMsg(m, i));
    }
  },

  renderMsg(m, idx) {
    const chat = $("#chat");
    const el = document.createElement("div");
    const isIntro = idx < 0;
    el.className = "msg " + (isIntro ? "system" : m.role === "user" ? "user" : m.role === "assistant" ? "ai" : m.role === "companion" ? "comp" : "rollmsg");
    el.dataset.idx = idx;
    const who = isIntro ? "Сказитель"
      : m.role === "user" ? (m.who || (this.game?.mp ? (this.game.character?.name || "Вы") : "Вы"))
      : m.role === "assistant" ? (m.who || "Мастер")
      : m.role === "companion" ? (m.name || this.game?.companion?.name || "Спутник")
      : "Кубики";
    const lastAi = this.game.messages.map((x) => x.role).lastIndexOf("assistant");
    const tools = isIntro ? "" : `
      <div class="msgtools">
        <button type="button" title="Закладка" aria-label="Закладка" data-onclick="journalMark" data-arg="${idx}">${ic("flag", 14)}</button>
        ${m.role === "assistant" ? `<button type="button" title="Озвучить" aria-label="Озвучить" data-onclick="speakMsg" data-arg="${idx}">${ic("volume", 14)}</button>` : ""}
        <button type="button" title="Редактировать" aria-label="Редактировать" data-onclick="editMsg" data-arg="${idx}">${ic("pencil", 14)}</button>
        <button type="button" title="Удалить" aria-label="Удалить" data-onclick="delMsg" data-arg="${idx}">${ic("trash", 14)}</button>
        <button type="button" title="Откатить историю сюда — всё после будет удалено" aria-label="Откатить историю" data-onclick="rewindTo" data-arg="${idx}">${ic("rewind", 14)}</button>
      </div>`;
    el.innerHTML = `<div class="who"><span>${this.esc(who)}</span>${this._editedMark(m)}${this._providerMark(m)}${tools}</div><div class="body"></div>`;
    const body = $(".body", el);
    if (!isIntro && m.role === "assistant") {
      this.renderRich(body, m.content);
      this.renderWorkshopEvents?.(m, el);
      if (idx === lastAi && (m.swipes || []).length > 1) {
        const cur = m.swipe_id ?? m.swipes.length - 1;
        const bar = document.createElement("div");
        bar.className = "swipebar";
        bar.innerHTML = `
          <button type="button" title="Предыдущий вариант" aria-label="Предыдущий вариант" data-onclick="doSwipe" data-arg="${cur - 1}" ${cur <= 0 ? 'disabled data-edge="1"' : ""}>${ic("chevronLeft", 14)}</button>
          <span>вариант ${cur + 1} из ${m.swipes.length}</span>
          <button type="button" title="Следующий вариант" aria-label="Следующий вариант" data-onclick="doSwipe" data-arg="${cur + 1}" ${cur >= m.swipes.length - 1 ? 'disabled data-edge="1"' : ""}>${ic("chevronRight", 14)}</button>`;
        el.appendChild(bar);
      }
    } else {
      body.textContent = m.content;
    }
    // оборванный ответ: пометка и «Продолжить» прямо у сообщения
    const cut = !isIntro && m.role === "assistant" && !!m.interrupted;
    if (cut) el.appendChild(this._cutBar(idx === lastAi));
    el.classList.toggle("cut", cut);
    chat.appendChild(el);
    return body;
  },

  // Пометка у правленого сообщения: поле edited сервер пишет с давних пор,
  // но в интерфейсе оно не показывалось
  _editedMark(m) {
    return m && m.edited ? `<span class="medit" title="Сообщение изменено вручную">изменено</span>` : "";
  },

  // Пометка «кто ответил»: как у картинок в галерее — бейдж только у внешней
  // модели (локальные не помечаются, иначе бейдж висел бы на каждом ответе).
  // Поле provider пишет ход; его нет — локальная модель или старый сейв.
  _providerMark(m) {
    return m && m.role === "assistant" && m.provider === "external"
      ? `<span class="pmark" title="Ответил внешний API">API</span>` : "";
  },

  // Пометка у оборванного ответа. canContinue — только у последнего ответа:
  // сервер дописывает лишь его (в режиме «вы ведёте» продолжать нельзя вовсе).
  _cutBar(canContinue) {
    const humanMaster = this.game?.master_mode === "human";
    const bar = document.createElement("div");
    bar.className = "cutbar";
    bar.innerHTML = `${ic("alert", 13)}<span>${humanMaster ? "реплика оборвана — герой не договорил" : "ответ оборван — мастер не договорил"}</span>`;
    if (canContinue && !humanMaster) {
      bar.innerHTML += `<button type="button" data-onclick="continueTurn" title="Дописать ответ с места обрыва">${ic("play", 12)}Продолжить</button>`;
    }
    return bar;
  },

  // Отрисовать текст мастера с базовой разметкой: жирный, курсив, код, списки,
  // цитаты, заголовки, разделители. Безопасно: пользовательский текст попадает
  // в DOM только через textContent, innerHTML не используется.
  renderRich(container, text) {
    container.textContent = "";
    const src = String(text || "");
    const lines = src.split(/\r?\n/);
    const RE_H = /^(#{1,4})\s+(.*)$/;
    const RE_LI = /^\s*(?:[-*\u2022]|\d+[.)])\s+(.*)$/;
    const RE_QUOTE = /^\s*>\s?(.*)$/;
    const RE_RULE = /^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/;
    // прогресс-бар: строка из блоков █░▓ (LitRPG-стиль мастера)
    const RE_BAR = /^\s*[▀-▟% \d]{4,}\s*$/;
    let list = null;
    let para = [];

    const flushPara = () => {
      if (!para.length) return;
      container.appendChild(this._richInline("p", para.join("\n")));
      para = [];
    };
    const flushList = () => { list = null; };

    for (const raw of lines) {
      const line = raw.replace(/\s+$/, "");
      if (!line.trim()) { flushPara(); flushList(); continue; }
      if (RE_RULE.test(line)) {
        flushPara(); flushList();
        container.appendChild(document.createElement("hr"));
        continue;
      }
      const h = line.match(RE_H);
      if (h) { flushPara(); flushList(); container.appendChild(this._richInline("h4", h[2])); continue; }
      const li = line.match(RE_LI);
      if (li) {
        flushPara();
        if (!list) { list = document.createElement("ul"); container.appendChild(list); }
        list.appendChild(this._richInline("li", li[1]));
        continue;
      }
      if (this._mk("bars") && RE_BAR.test(line) && /█/.test(line)) {
        const bar = this._barEl(line);
        if (bar) { flushPara(); flushList(); container.appendChild(bar); continue; }
      }
      flushList();
      const quote = line.match(RE_QUOTE);
      if (quote) { container.appendChild(this._richInline("blockquote", quote[1])); continue; }
      para.push(line);
    }
    flushPara(); flushList();
  },

  // тумблеры отображения рассказа: localStorage, по умолчанию всё включено
  _mk(key) {
    try { return LS.get("mk_" + key, "1") === "1"; }
    catch (e) { return true; }   // вне браузера (тесты разметки) — всё включено
  },

  _barEl(line) {
    const blocks = (line.match(/[▀-▟]/g) || []);
    const full = (line.match(/█/g) || []).length;
    if (blocks.length < 4 || !full) return null;
    const label = line.replace(/[▀-▟]/g, "").trim();
    const wrap = document.createElement("div");
    wrap.className = "mbar" + (label ? " labeled" : "");
    const track = document.createElement("div");
    track.className = "mtrack";
    const fill = document.createElement("i");
    fill.style.width = Math.round(100 * full / blocks.length) + "%";
    track.appendChild(fill);
    wrap.appendChild(track);
    if (label) {
      const cap = document.createElement("span");
      cap.className = "mbar-cap";
      cap.textContent = label;
      wrap.appendChild(cap);
    }
    return wrap;
  },

  _richInline(tag, text) {
    const el = document.createElement(tag);
    // **жирный**, __жирный__, *курсив*, _курсив_, `код`
    // Подчёркивания считаются разметкой только на границах слова: some_var_name остаётся как есть.
    const re = /(\*\*[^*\n]+\*\*|(?<![\p{L}\p{N}])__[^_\n]+__(?![\p{L}\p{N}])|\*[^*\n]+\*|(?<![\p{L}\p{N}])_[^_\n]+_(?![\p{L}\p{N}])|`[^`\n]+`)/gu;
    let last = 0;
    let m;
    while ((m = re.exec(text)) !== null) {
      if (m.index > last) this._inlineTail(el, text.slice(last, m.index));
      const tok = m[0];
      const fence = tok.startsWith("**") || tok.startsWith("__") ? 2 : 1;
      const inner = tok.slice(fence, tok.length - fence);
      const child = document.createElement(
        tok.startsWith("`") ? "code" : fence === 2 ? "strong" : "em");
      child.textContent = inner;
      el.appendChild(child);
      last = m.index + tok.length;
    }
    if (last < text.length) this._inlineTail(el, text.slice(last));
    // подсветка известных имён — только в текстовых узлах
    // подсветка известных имён — в текстовых узлах на любой глубине
    // (например, внутри <em>, который создали выше)
    this._highlightIn(el);
    return el;
  },

  // обычный текст без строчной разметки: метки [..] и числа ±N/% — тонкой подсветкой
  _inlineTail(el, text) {
    if (!this._mk("tags") && !this._mk("nums")) {
      el.appendChild(document.createTextNode(text));
      return;
    }
    const re = /(\[[^\]\n]{1,30}\])|((?<![\p{L}\p{N}])[+-]?\d+\s?(?:%|hp|xp|золот[а-я]*|монет[а-я]*)(?![\p{L}])|(?<![\p{L}\p{N}])\d+%)/giu;
    let last = 0;
    let m;
    while ((m = re.exec(text)) !== null) {
      if (m.index > last) el.appendChild(document.createTextNode(text.slice(last, m.index)));
      const tok = m[0];
      if (tok.startsWith("[")) {
        if (this._mk("tags")) {
          const span = document.createElement("span");
          span.className = "mtag";
          span.textContent = tok.slice(1, -1);
          el.appendChild(span);
        } else el.appendChild(document.createTextNode(tok));
      } else {
        if (this._mk("nums")) {
          const span = document.createElement("span");
          span.className = "mnum" + (tok.includes("-") && !tok.includes("+") ? " down" : " up");
          span.textContent = tok;
          el.appendChild(span);
        } else el.appendChild(document.createTextNode(tok));
      }
      last = m.index + tok.length;
    }
    if (last < text.length) el.appendChild(document.createTextNode(text.slice(last)));
  },

  _highlightIn(root) {
    if (!this._mk("npcs")) return;
    for (const node of [...root.childNodes]) {
      if (node.nodeType === Node.TEXT_NODE) {
        const frag = this._npcFragment(node.textContent);
        if (frag) root.replaceChild(frag, node);
      } else if (node.nodeType === Node.ELEMENT_NODE) {
        this._highlightIn(node);
      }
    }
  },

  // Текстовый узел -> фрагмент с <span class="npc"> вокруг известных имён.
  _npcFragment(text) {
    if (!text) return null;
    const re = this._npcRegex();
    if (!re) return null;
    const tips = this._npcTips;
    re.lastIndex = 0;
    if (!re.test(text)) return null;
    re.lastIndex = 0;
    const frag = document.createDocumentFragment();
    let last = 0;
    let m;
    while ((m = re.exec(text)) !== null) {
      if (m[0].length === 0) { re.lastIndex++; continue; }
      if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
      frag.appendChild(document.createTextNode(m[1]));
      const span = document.createElement("span");
      span.className = "npc";
      span.dataset.lore = tips[m[2].toLowerCase()] || "";
      span.textContent = m[2];
      frag.appendChild(span);
      last = m.index + m[0].length;
    }
    if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
    return frag;
  },

  _npcRegex() {
    if (this._npcRe) return this._npcRe;
    const entries = (this.game?.lore || []).filter((e) => e.enabled && e.title);
    const tips = {};
    const names = [];
    for (const e of entries) {
      for (const n of [e.title, ...(e.keywords || [])]) {
        const key = (n || "").trim();
        if (key.length < 3) continue;
        tips[key.toLowerCase()] = e.title;
        if (!names.includes(key)) names.push(key);
      }
    }
    if (!names.length) return null;
    names.sort((a, b) => b.length - a.length);
    const esc = (s) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    this._npcTips = tips;
    this._npcRe = new RegExp(
      // \w не включает кириллицу — границей слова считаем любую Юникод-букву или цифру,
      // иначе «Мартаплюс» подсветится как имя «Марта».
      "(^|[^\\p{L}\\p{N}\\u0301])(" + names.map(esc).join("|") + ")(?=$|[^\\p{L}\\p{N}\\u0301])", "giu");
    return this._npcRe;
  },
  highlightNpcs(html) {
    // имена из знаний мира подсвечиваются; работаем только с текстом, не с тегами
    const entries = (this.game.lore || []).filter((e) => e.enabled);
    if (!entries.length) return html;
    const names = [...new Set(entries.flatMap((e) => [e.title, ...(e.keywords || [])]))]
      .filter((n) => n && n.length >= 3).sort((a, b) => b.length - a.length);
    if (!names.length) return html;
    const tips = {};
    for (const e of entries) for (const n of [e.title, ...(e.keywords || [])]) if (n) tips[n.toLowerCase()] = e;
    const re = new RegExp("(^|[^\\w\u00A0\u0301])(" + names.map((n) => n.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")(?=$|[^\\w\u00A0\u0301])", "giu");
    // разбиваем на текстовые итеговые сегменты, подсветка только в текстовых
    return html.split(/(<[^>]+>)/g).map((seg) => {
      if (seg.startsWith("<")) return seg;
      return seg.replace(re, (mm, pre, word) => {
        const e = tips[word.toLowerCase()];
        if (!e) return mm;
        return `${pre}<span class="npc" data-lore="${this.esc(e.title)}">${word}</span>`;
      });
    }).join("");
  },

  async doSwipe(n) {
    try {
      await api.req("POST", `/api/games/${this.game.id}/swipe/${n}`);
      this.game = await api.req("GET", `/api/games/${this.game.id}`);
      this.rebuildChat();
      this.renderSheet();
      this.renderLore();
      this.renderCodex();
      this.renderGallery();
      this.renderChronicle();
      this.renderChapters();
      this.setBusy(false);
      this.scrollChat("jump");
    } catch (e) { this.toast(e.message, "err"); }
  },

  async editMsg(idx) {
    const m = this.game.messages[idx];
    const v = await this.dialog({
      title: "Редактировать сообщение", text: "Правка попадёт в память мастера как есть.",
      ok: "Сохранить", input: { value: m.content },
    });
    if (v === null) return;
    if (!v.trim()) { this.toast("Сообщение не может быть пустым", "err"); return; }
    try {
      await api.req("PATCH", `/api/games/${this.game.id}/messages/${idx}`, { content: v.trim() });
      this.game = await api.req("GET", `/api/games/${this.game.id}`);
      this.rebuildChat();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async delMsg(idx) {
    const ok = await this.dialog({ title: "Удалить сообщение?", text: "Мастер больше его не вспомнит.", ok: "Удалить", danger: true });
    if (!ok) return;
    try {
      await api.req("DELETE", `/api/games/${this.game.id}/messages/${idx}`);
      this.game = await api.req("GET", `/api/games/${this.game.id}`);
      this.rebuildChat();
      this.setBusy(false);
    } catch (e) { this.toast(e.message, "err"); }
  },

  async rewindTo(idx) {
    const n = this.game.messages.length - idx - 1;
    const ok = await this.dialog({
      title: "Откатить историю?",
      text: `Всё после этого сообщения (${n} ${fmt.plural(n, "сообщение", "сообщения", "сообщений")}) будет удалено.`,
      ok: "Откатить", danger: true,
    });
    if (!ok) return;
    try {
      await api.req("POST", `/api/games/${this.game.id}/rewind/${idx}`);
      this.game = await api.req("GET", `/api/games/${this.game.id}`);
      this.rebuildChat();
      this.renderSheet();
      this.renderLore();
      this.renderCodex();
      this.renderGallery();
      this.renderChronicle();
      this.renderChapters();
      this.setBusy(false);
      this.scrollChat("jump");
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ---------- лист героя ----------
  renderSheet() {
    const isGuest = this._mpIsGuest();
    const mine = this._mpSelf();
    // гость видит свой лист (он живёт в его сиде), ведущий — лист партии
    const c = (isGuest && mine?.hero) ? mine.hero : this.game.character;
    const novel = (this.game.mode || "classic") === "novel";
    const mod = (v) => (v >= 10 ? "+" : "") + Math.floor((v - 10) / 2);
    const portrait = (this.game.images || []).find((i) => i.mode === "portrait");
    const quests = (this.game.quests || []).map((q, i) => `
      <div class="quest ${this.esc(q.status)}"><div class="st">${QUEST_RU[q.status] || "в пути"}</div>${this.esc(q.title)}
        ${q.note ? `<div class="qn">${this.esc(q.note)}</div>` : ""}
        <span class="qbtns">
          <button type="button" class="qbtn" title="${q.status === "active" ? "Пометить выполненным" : q.status === "done" ? "Пометить проваленным" : "Вернуть в активные"}" aria-label="Сменить статус квеста" data-onclick="cycleQuest" data-arg="${i}">${ic(q.status === "done" ? "check" : q.status === "failed" ? "alert" : "dice", 12)}</button>
          <button type="button" class="qbtn" title="Переименовать" aria-label="Переименовать квест" data-onclick="renameQuest" data-arg="${i}">${ic("pencil", 12)}</button>
          <button type="button" class="qbtn" title="Удалить" aria-label="Удалить квест" data-onclick="delQuest" data-arg="${i}">${ic("trash", 12)}</button>
        </span></div>`).join("");
    const inv = (c.inventory || []).map((i) => `<div>${this.esc(i)}</div>`).join("");
    // снаряжение: занятые ячейки с бонусами + пустые до предела уровня
    const equip = c.equipment || [];
    const slotsOpen = Math.min(6, 2 + Math.max(1, parseInt(c.level || 1, 10) || 1));
    const STAT_RU_SHORT = { str: "Сил", dex: "Лов", con: "Тел", int: "Инт", wis: "Муд", cha: "Хар" };
    const equipCells = [];
    for (let i = 0; i < slotsOpen; i++) {
      const e = equip[i];
      if (e) {
        equipCells.push(`<div class="equip-slot filled" title="Снять — предмет вернётся на склад">
          <b>${this.esc(e.name)}</b>
          <span class="equip-mod">${this.esc(STAT_RU_SHORT[e.stat] || "?")} ${(e.mod >= 0 ? "+" : "") + e.mod}</span>
          ${isGuest ? "" : `<button type="button" class="qbtn" title="Снять" aria-label="Снять предмет" data-onclick="unequipItem" data-arg="${i}">${ic("close", 11)}</button>`}
        </div>`);
      } else {
        equipCells.push(`<div class="equip-slot" title="Пустая ячейка — возьмите предмет со склада">${ic("swords", 14)}</div>`);
      }
    }
    const warehouse = (c.inventory || []).map((i, idx) => `<div class="wh-row">
      <span>${this.esc(i)}</span>
      ${isGuest ? "" : `<button type="button" class="qbtn" title="Взять в руки — даёт бонус к броскам" aria-label="Взять в руки" data-onclick="equipItem" data-arg="${idx}">${ic("swords", 12)}</button>`}
    </div>`).join("");
    const pending = (isGuest ? [] : c.pending_loot) || [];
    const lootRows = pending.map((i, idx) => `<div class="loot-row">
      <span>${this.esc(i)}</span>
      <span class="loot-btns">
        <button type="button" class="qbtn" title="Взять в инвентарь" aria-label="Взять" data-onclick="takeLoot" data-arg="${idx}">${ic("check", 12)}</button>
        <button type="button" class="qbtn" title="Оставить здесь" aria-label="Выбросить" data-onclick="discardLoot" data-arg="${idx}">${ic("trash", 12)}</button>
      </span>
    </div>`).join("");
    const abil = (c.abilities || []).map((a) => `<div>${this.esc(a)}</div>`).join("");
    const hpPct = Math.max(0, Math.round(100 * c.hp / c.max_hp));
    // уровень и опыт (источник истины — сервер; формула только для полосы)
    const xp = (isGuest && mine?.hero ? mine.xp : this.game.xp) || 0;
    const li = this.levelInfo(xp);
    const lvl = Math.max(1, parseInt(c.level || li.level, 10) || 1);
    const pts = parseInt(c.stat_points || 0, 10) || 0;
    const xpPct = Math.max(0, Math.min(100, Math.round(100 * li.cur / li.need)));
    const stepper = (kind) => isGuest ? "" : `
      <span class="stepper">
        <button type="button" title="Убавить" aria-label="Убавить" data-onclick="patchSheet" data-arg="${kind}:-1">−</button>
        <button type="button" title="Прибавить" aria-label="Прибавить" data-onclick="patchSheet" data-arg="${kind}:1">+</button>
      </span>`;
    // НПС, встреченные в истории (заводятся автоматически из рассказа мастера)
    const npcs = (this.game.lore || []).filter((e) => e.enabled);
    const npcList = npcs.map((e) => `
      <div class="cast-card" title="Показать, что известно" data-onclick="showLore" data-arg="${(this.game.lore || []).indexOf(e)}">
        ${e.portrait
          ? `<img class="cast-face" src="/images/${this.game.id}/${this.esc(e.portrait)}" alt="" loading="lazy">`
          : `<span class="cast-face empty">${ic("user", 22)}</span>`}
        <span class="cast-name">${this.esc(e.title)}</span>
      </div>`).join("");
    const anchorRow = this._anchorRow(c, isGuest);
    $("#charpanel").innerHTML = `
      <div class="portrait ${portrait ? "" : "empty"}" role="button" tabindex="0" title="${portrait ? "Показать портрет" : "Создать портрет героя"}" data-onclick="genImage" data-arg="portrait">
        ${portrait ? `<img src="/images/${this.game.id}/${portrait.file}" alt="Портрет героя">`
                   : `<span class="ph">${ic("user", 72)}<span>Портрет героя</span><small>нажмите, чтобы нарисовать</small></span>`}
      </div>
      <div class="name">${this.esc(c.name)}</div>
      <div class="sub">${this.esc(c.race)}${c.race && c.class ? " · " : ""}${this.esc(c.class)}${novel ? "" : ` <span class="lvl" title="Уровень героя">${ic("crown", 11)} ур. ${lvl}</span>`}</div>
      ${anchorRow}
      ${this.game.companion
        ? `<div class="compcard" title="Спутник рядом с героем — мастер отыгрывает его сам">
            <span class="cc-icn">${ic("userPlus", 18)}</span>
            <span class="cc-main"><b>${this.esc(this.game.companion.name)}</b>
              <span class="cc-sub">${this.esc(this.game.companion.personality || this.game.companion.appearance || "идёт рядом с героем")}</span></span>
            <span class="cc-btns">
              <button type="button" class="qbtn" title="Изменить спутника" aria-label="Изменить спутника" data-onclick="editComp">${ic("pencil", 12)}</button>
              <button type="button" class="qbtn" title="Попрощаться" aria-label="Попрощаться со спутником" data-onclick="removeComp">${ic("trash", 12)}</button>
            </span>
          </div>`
        : `<button type="button" class="mini" data-onclick="editComp">${ic("userPlus", 12)}Позвать спутника</button>`}
      ${novel ? "" : `
      <div class="hpwrap">
        <div class="hpbar"><i class="${hpPct <= 30 ? "low" : ""}" style="width:${hpPct}%"></i></div>
        <div class="hptext">
          <span class="res">${ic("heart", 14)}<b>${c.hp}/${c.max_hp}</b>${stepper("hp")}</span>
          <span class="res">${ic("coin", 14)}<b>${c.gold}</b>${stepper("gold")}</span>
          <span class="res" title="Опыт">${ic("spark", 14)}<b>${xp}</b></span>
        </div>
        <div class="xpline" title="Опыт до следующего уровня"><i style="width:${xpPct}%"></i></div>
        <div class="xpnum">${li.cur} / ${li.need} опыта до уровня ${lvl + 1}</div>
      </div>
      ${Object.entries(c.stats).map(([k, v]) => `<div class="statline"><span>${STAT_RU[k]}</span><b>${v} <span class="muted">(${mod(v)})</span></b>${pts && v < 20 && !isGuest ? `<button type="button" class="statup" title="Повысить за очко уровня" aria-label="Повысить ${STAT_RU[k]}" data-onclick="spendStat" data-arg="${k}">+</button>` : ""}</div>`).join("")}
      ${pts && !isGuest ? `<div class="xpnum">свободных очков характеристик: ${pts}</div>` : ""}
      ${pending.length ? `<h3>${ic("gem", 15)}Находки</h3>
      <div class="loot-list">${lootRows}</div>
      <div class="sidebtns"><button type="button" class="mini" data-onclick="takeAllLoot">${ic("check", 12)}Взять всё</button>
      <button type="button" class="mini" data-onclick="discardAllLoot">${ic("trash", 12)}Оставить всё</button></div>` : ""}
      <h3>${ic("swords", 15)}Снаряжение <span class="muted">(${equip.length}/${slotsOpen})</span></h3>
      <div class="equip-grid">${equipCells.join("")}</div>
      <h3>${ic("bag", 15)}Склад ${isGuest ? "" : `<button type="button" class="qbtn" title="Редактировать склад" aria-label="Редактировать склад" data-onclick="editInventory">${ic("pencil", 12)}</button>`}</h3><div class="listplain">${warehouse || `<div class="none">пусто</div>`}</div>`}
      <h3>${ic("users", 15)}Герои истории</h3>
      <div class="cast">${npcList || `<div class="none">${novel ? "пока никого не встретили" : "НПС появятся в истории сами"}</div>`}</div>
      ${novel ? "" : `<h3>${ic("star", 15)}Способности</h3><div class="listplain">${abil || `<div class="none">нет</div>`}</div>`}
      <h3>${ic("scroll", 15)}Квесты <button type="button" class="qbtn" title="Свой квест" aria-label="Добавить свой квест" data-onclick="addQuest">${ic("plus", 12)}</button></h3>${quests || `<div class="none">пока нет</div>`}`;
  },

  // уровень по опыту (зеркало _level_for_xp сервера — только для полосы)
  levelInfo(xp) {
    let level = 1, spent = 0;
    while (xp >= spent + 100 * level) { spent += 100 * level; level += 1; }
    return { level, cur: xp - spent, need: 100 * level };
  },

  async spendStat(k) {
    try {
      this.game.character = await api.req("POST", `/api/games/${this.game.id}/spend-stat`, { stat: k });
      this.renderSheet();
      this.toast(`${STAT_RU[k]} повышена`, "ok");
    } catch (e) { this.toast(e.message, "err"); }
  },

  async editInventory() {
    const c = this.game.character;
    if (!c) return;
    const text = await this.dialog({ title: "Инвентарь", ok: "Сохранить",
      text: "По одному предмету на строку",
      input: { value: (c.inventory || []).join("\n"), placeholder: "лук\nзелье лечения" } });
    if (text === null) return;
    const items = text.split("\n").map((s) => s.trim()).filter(Boolean);
    try {
      const r = await api.req("PUT", `/api/games/${this.game.id}/inventory`, { items });
      c.inventory = r.items;
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ---------- снаряжение и находки ----------
  async _putEquipment(inventory, slots) {
    const r = await api.req("PUT", `/api/games/${this.game.id}/equipment`,
      { inventory, slots });
    this.game.character.inventory = r.inventory;
    this.game.character.equipment = r.equipment;
    this.renderSheet();
  },

  async equipItem(idx) {
    const c = this.game.character;
    const name = (c.inventory || [])[idx];
    if (!name) return;
    const open = Math.min(6, 2 + Math.max(1, parseInt(c.level || 1, 10) || 1));
    if ((c.equipment || []).length >= open) {
      this.toast(`открыто ячеек: ${open} — уровень откроет ещё`, "err");
      return;
    }
    const STAT_OPTS = ["str", "dex", "con", "int", "wis", "cha"];
    const STAT_RU_L = { str: "Сила", dex: "Ловкость", con: "Телосложение", int: "Интеллект", wis: "Мудрость", cha: "Харизма" };
    const num = await this.dialog({
      title: "Характеристика",
      text: "1 Сила · 2 Ловкость · 3 Телосложение · 4 Интеллект · 5 Мудрость · 6 Харизма",
      ok: "ОК", input: { value: "1", placeholder: "номер 1–6" },
    });
    if (num === null) return;
    const statKey = STAT_OPTS[Math.min(5, Math.max(0, parseInt(num, 10) - 1 || 0))];
    const modAns = await this.dialog({
      title: "Бонус к броскам",
      text: "Модификатор от −3 до +3 (положительный — помощь, отрицательный — обуза).",
      ok: "ОК", input: { value: "1", placeholder: "напр. 2" },
    });
    if (modAns === null) return;
    const modVal = Math.min(3, Math.max(-3, parseInt(modAns, 10) || 0));
    try {
      const slots = [...(c.equipment || []), { name, stat: statKey, mod: modVal }];
      const inv = (c.inventory || []).filter((x) => x !== name);
      await this._putEquipment(inv, slots);
      this.toast(`${name}: ${STAT_RU_L[statKey]} ${modVal >= 0 ? "+" : ""}${modVal}`, "ok");
    } catch (e) { this.toast(e.message, "err"); }
  },

  async unequipItem(idx) {
    const c = this.game.character;
    const e = (c.equipment || [])[idx];
    if (!e) return;
    try {
      const slots = (c.equipment || []).filter((x, j) => j !== idx);
      const inv = [...(c.inventory || []), e.name];
      await this._putEquipment(inv, slots);
    } catch (err) { this.toast(err.message, "err"); }
  },

  async takeLoot(idx) {
    const c = this.game.character;
    const name = (c.pending_loot || [])[idx];
    if (!name) return;
    try {
      const r = await api.req("POST", `/api/games/${this.game.id}/loot/resolve`, { take: [name] });
      c.inventory = r.inventory;
      c.pending_loot = r.pending_loot;
      if ((r.skipped || []).includes(name)) this.toast("в складе нет места", "err");
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async discardLoot(idx) {
    const c = this.game.character;
    const name = (c.pending_loot || [])[idx];
    if (!name) return;
    try {
      const r = await api.req("POST", `/api/games/${this.game.id}/loot/resolve`, { drop: [name] });
      c.pending_loot = r.pending_loot;
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async takeAllLoot() {
    try {
      const r = await api.req("POST", `/api/games/${this.game.id}/loot/resolve`,
        { take: this.game.character.pending_loot || [] });
      this.game.character.inventory = r.inventory;
      this.game.character.pending_loot = r.pending_loot;
      if ((r.skipped || []).length) this.toast(`не влезло: ${r.skipped.join(", ")}`, "err");
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async discardAllLoot() {
    const ok = await this.dialog({ title: "Оставить все находки?",
      text: "Найденное исчезнет — герой пройдёт мимо.", ok: "Оставить", danger: true });
    if (!ok) return;
    try {
      const r = await api.req("POST", `/api/games/${this.game.id}/loot/resolve`,
        { drop: this.game.character.pending_loot || [] });
      this.game.character.pending_loot = r.pending_loot;
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ---------- ИИ-игроки ----------
  async addAiPlayer() {
    if (!this._mpSelf()?.is_host) return;
    if (this._mpNarrating) { this.toast("мастер рассказывает — дождитесь конца сцены", "err"); return; }
    const hint = await this.dialog({ title: "ИИ-сопартиец",
      text: "Опиши героя одним абзацем — или оставь поле пустым, и он родится сам.",
      ok: "Позвать", input: { placeholder: "напр.: молчаливый лучник-эльф, ищет сестру" } });
    if (hint === null) return;
    this.setBusy(true);
    try {
      await api.req("POST", `/api/games/${this.game.id}/mp/ai`,
        { secret: this.mp.secret, hint: hint || "" });
      this.toast("ИИ-игрок присоединился", "ok");
      this.game = await api.req("GET", `/api/games/${this.game.id}`);
      this._mpRoster = null;
      this._mpRenderRoster();
    } catch (e) { this.toast(e.message, "err"); }
    this.setBusy(false);
  },

  async removeAiPlayer(pid) {
    if (!this._mpSelf()?.is_host) return;
    if (this._mpNarrating) { this.toast("мастер рассказывает — дождитесь конца сцены", "err"); return; }
    const ok = await this.dialog({ title: "Убрать ИИ-игрока?",
      text: "Его герой покинет партию, история останется.", ok: "Убрать", danger: true });
    if (!ok) return;
    try {
      await api.req("POST", `/api/games/${this.game.id}/mp/remove-ai`,
        { secret: this.mp.secret, player_id: pid });
      this.game = await api.req("GET", `/api/games/${this.game.id}`);
      this._mpRoster = null;
      this._mpRenderRoster();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async addQuest() {
    const title = await this.dialog({ title: "Новый квест", ok: "Добавить",
      input: { placeholder: "Название" } });
    if (!title || !title.trim()) return;
    try {
      this.game.quests = await api.req("PUT", `/api/games/${this.game.id}/quests`,
        { quests: [...(this.game.quests || []), { title: title.trim(), status: "active", note: "" }] });
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async renameQuest(i) {
    i = +i;
    const q = (this.game.quests || [])[i];
    if (!q) return;
    const title = await this.dialog({ title: "Квест", ok: "Сохранить", input: { value: q.title } });
    if (!title || !title.trim()) return;
    try {
      this.game.quests = await api.req("PUT", `/api/games/${this.game.id}/quests`,
        { quests: this.game.quests.map((x, j) => (j === i ? { ...x, title: title.trim() } : x)) });
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async cycleQuest(i) {
    i = +i;
    const order = ["active", "done", "failed"];
    try {
      this.game.quests = await api.req("PUT", `/api/games/${this.game.id}/quests`,
        { quests: this.game.quests.map((x, j) => (j === i
            ? { ...x, status: order[(order.indexOf(x.status) + 1) % 3] } : x)) });
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async delQuest(i) {
    i = +i;
    const q = (this.game.quests || [])[i];
    if (!q) return;
    const ok = await this.dialog({ title: "Удалить квест?", text: q.title, ok: "Удалить", danger: true });
    if (!ok) return;
    try {
      this.game.quests = await api.req("PUT", `/api/games/${this.game.id}/quests`,
        { quests: this.game.quests.filter((_, j) => j !== i) });
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  // карточка знания по клику (имя НПС в тексте или «Герои истории»)
  async showLore(arg) {
    // из карточки героя приходит индекс (имена с кавычками ломали data-arg),
    // из подсветки в тексте — заголовок; поддерживаем оба
    const lore = this.game.lore || [];
    const idx = parseInt(arg, 10);
    const e = (Number.isInteger(idx) && String(idx) === String(arg).trim())
      ? lore[idx]
      : lore.find((x) => x.title === arg);
    if (e) await this.dialog({ title: e.title, text: e.content, ok: "Понятно" });
  },

  // ---------- описание-якорь: как персонажа видит художник ----------
  _anchorHelp() {
    return "Короткое описание на английском через запятую — художник подставляет его в каждую картинку с этим персонажем, чтобы тот был узнаваем. Очистите поле — и мастер составит описание сам.";
  },

  _anchorRow(c, isGuest) {
    // строка в листе героя: готовое описание либо подсказка, что оно составится само
    const text = c.anchor ? this.esc(c.anchor)
      : `<span class="muted">${isGuest ? "не задана" : "составится при первой картинке с героем"}</span>`;
    return `<div class="anchor-row" title="${this.esc(this._anchorHelp())}">
        <span class="anchor-label">${ic("palette", 12)}Внешность для художника</span>
        <span class="anchor-text">${text}</span>
        ${isGuest ? "" : `<button type="button" class="qbtn" title="Изменить" aria-label="Изменить внешность для художника" data-onclick="editAnchor">${ic("pencil", 12)}</button>`}
      </div>`;
  },

  async _anchorPut(who, name, text) {
    // сохранить описание; null — сбой (уже показан уведомлением), лист не трогаем.
    // С текстом герой правится листом, НПС — записью знаний; пустое поле — мастер сочиняет сам
    const gid = this.game.id;
    const value = (text || "").trim();
    try {
      if (who === "hero" && value) {
        const ch = await api.req("PATCH", `/api/games/${gid}/character`, { anchor: value });
        return ch.anchor || "";
      }
      if (who === "npc" && value) {
        this.game.lore = await api.req("PUT", `/api/games/${gid}/lore`,
          { lore: (this.game.lore || []).map((x) => (x.title === name ? { ...x, anchor: value } : x)) });
        return value;
      }
      const r = await api.req("POST", `/api/games/${gid}/anchor`, { who, name });
      return r.anchor || "";
    } catch (e) { this.toast(e.message, "err"); return null; }
  },

  async editAnchor() {
    if (this._mpIsGuest() || !this.game?.character) return;
    const c = this.game.character;
    const text = await this.dialog({ title: "Внешность для художника", text: this._anchorHelp(), ok: "Сохранить",
      input: { value: c.anchor || "", placeholder: "Напр. young woman, long auburn braids, green eyes, worn leather coat" } });
    if (text === null) return;
    const anchor = await this._anchorPut("hero", "", text);
    if (anchor !== null) { this.game.character.anchor = anchor; this.renderSheet(); }
  },

  async editLoreAnchor(i) {
    i = +i;  // data-arg приходит строкой из делегирования
    const e = (this.game.lore || [])[i];
    if (!e) return;
    const text = await this.dialog({ title: "Внешность для художника", text: `${e.title}. ${this._anchorHelp()}`, ok: "Сохранить",
      input: { value: e.anchor || "", placeholder: "На английском через запятую: кто это и во что одет" } });
    if (text === null) return;
    const anchor = await this._anchorPut("npc", e.title, text);
    if (anchor !== null) { this.game.lore[i].anchor = anchor; this.renderLore(); }
  },

  // ---------- спутник героя (нейро-игрок: мастер отыгрывает сам) ----------
  editComp() {
    const c = this.game?.companion;
    $("#comp-name").value = c?.name || "";
    $("#comp-appearance").value = c?.appearance || "";
    $("#comp-anchor").value = c?.anchor || "";
    $("#comp-personality").value = c?.personality || "";
    // портрет из карточки SillyTavern: показать; без него — спрятать (прежний мог остаться)
    const face = $("#comp-portrait");
    face.hidden = !c?.portrait;
    if (c?.portrait) face.src = `/images/${this.game.id}/${encodeURIComponent(c.portrait)}`;
    $("#comp-modal").hidden = false;
    nextFrame(() => $("#comp-name").focus());
  },

  closeComp() { $("#comp-modal").hidden = true; },

  async saveComp() {
    const companion = {
      name: $("#comp-name").value.trim(),
      appearance: $("#comp-appearance").value.trim(),
      personality: $("#comp-personality").value.trim(),
    };
    // описание для художника: пустое поле не затирает прежнее (сервер оставит старое),
    // а если его ещё не было — составится при первой картинке
    const anchor = $("#comp-anchor").value.trim();
    if (anchor) companion.anchor = anchor;
    if (companion.name.length < 2) { this.toast("У спутника должно быть имя", "err"); $("#comp-name").focus(); return; }
    try {
      const r = await api.req("PUT", `/api/games/${this.game.id}/companion`, { companion });
      this.game.companion = r.companion;
      this.closeComp();
      this.renderSheet();
      this.toast(`«${companion.name}» идёт с героем`, "ok");
    } catch (e) { this.toast(e.message, "err"); }
  },

  async removeComp() {
    const c = this.game?.companion;
    if (!c) return;
    const ok = await this.dialog({ title: "Попрощаться со спутником?", text: `«${c.name}» уйдёт из партии — история останется, новых реплик не будет.`, ok: "Попрощаться", danger: true });
    if (!ok) return;
    try {
      const r = await api.req("PUT", `/api/games/${this.game.id}/companion`, { companion: null });
      this.game.companion = r.companion;
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async patchSheet(arg) {
    const [kind, sign] = arg.split(":");
    const d = parseInt(sign, 10);
    const body = kind === "hp" ? { hp_delta: d } : { gold_delta: d * 5 };
    try {
      this.game.character = await api.req("PATCH", `/api/games/${this.game.id}/character`, body);
      this.renderSheet();
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ================= ход =================
  async sendAction(text) {
    if (this.busy) return;
    if (this.mp?.spectator) { this.toast("Наблюдатели не ходят — только смотрят рассказ", "info"); return; }
    const box = $("#action");
    const action = (text !== undefined ? text : box.value).trim();
    if (!action) { box.focus(); return; }
    if (this.game.mp && this.mp) { this.mpSubmitAction(action); return; }
    box.value = "";
    // партию ведёт сам игрок: его слова — сцена мастера, ИИ отвечает героем
    if (this.game.master_mode === "human") {
      await this.runTurn(`/api/games/${this.game.id}/master-turn`, { scene: action }, action);
      return;
    }
    await this.runTurn(`/api/games/${this.game.id}/turn`, { action }, action);
  },

  // Сообщение сервера о ходе (событие notice: исчерпан дневной лимит внешнего API,
  // до завтра отвечает локальная модель). Копится до синхронизации с сервером и
  // показывается уведомлением — как итоги хода, чтобы не мигать посреди перерисовки.
  _notice(p) {
    this._turnNotices = (this._turnNotices || []).concat((p && p.text) || "");
  },

  _flushNotices() {
    (this._turnNotices || []).forEach((text) => { if (text) this.toast(text, "info"); });
    this._turnNotices = [];
  },

  async runTurn(url, body, userText) {
    this.setBusy(true);
    window.speechSynthesis?.cancel?.();
    const chat = $("#chat");
    //choices больше не актуальны
    $$(".choices", chat).forEach((c) => c.remove());
    // что уже записано в партии до хода, и из какого поля отправлено действие:
    // по этому судим, записал ли сбойный ход хоть что-нибудь (см. после стрима)
    const nBefore = this.game?.messages?.length ?? 0;
    const sentFrom = $("#vn-overlay").hidden ? $("#action") : $("#vn-action");
    if (userText !== undefined) {
      const el = document.createElement("div");
      el.className = "msg user";
      el.innerHTML = `<div class="who"><span>${this.game.master_mode === "human" ? "Мастер (вы)" : "Вы"}</span></div><div class="body"></div>`;
      $(".body", el).textContent = userText;
      chat.appendChild(el);
    }
    const humanMaster = this.game.master_mode === "human";
    const bodyEl = document.createElement("div");
    bodyEl.className = "msg ai fresh";
    bodyEl.innerHTML = `<div class="who"><span>${humanMaster ? "Герой" : "Мастер"}</span></div><div class="body"></div>`;
    const out = $(".body", bodyEl);
    const flavor = (phase) => {
      const opts = PHASE_FLAVOR[phase] || [];
      return opts.length ? opts[Math.floor(Math.random() * opts.length)] : "мастер ведёт рассказ";
    };
    out.innerHTML = `<span class="typing">${this.esc(flavor("memory"))}</span>`;
    chat.appendChild(bodyEl);
    this.scrollChat("smooth");

    let narrative = "";
    let failDetail = "";   // причина сбоя: событие error или потеря связи; уведомление — после сверки с сервером
    try {
      const resp = await fetch(url, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
      if (!resp.ok) {
        const detail = (await resp.json().catch(() => ({}))).detail;
        throw new Error(readableError(resp.status, detail));
      }
      if (!resp.body) throw new Error("стриминг не поддерживается браузером");
      // токены копятся внутри consumeSSE; в human-режиме ответ приходит
      // событием hero — его narrative уже стоит, пустой возврат не затирает
      const consumed = await this.consumeSSE(resp, (event, p) => {
        if (event === "phase" && !narrative) {
          out.innerHTML = `<span class="typing">${this.esc(flavor(p.phase))}</span>`;
        } else if (event === "hero") {
          // режим «вы ведёте»: реплика ИИ-героя приходит целиком (не стримом)
          narrative = p.action;
          out.textContent = "";
          this.renderRich(out, p.action);
          this.scrollChat();
        } else if (event === "token") {
          narrative += p.text;
          out.textContent = narrative;
          this.scrollChat();
        } else if (event === "roll") {
          this.showDiceWidget(p);
          const rm = document.createElement("div");
          rm.className = "msg rollmsg";
          rm.innerHTML = `<div class="who"><span>Кубики</span></div><div class="body"></div>`;
          $(".body", rm).textContent = this.rollText(p);
          chat.insertBefore(rm, bodyEl);
          this.scrollChat();
        } else if (event === "state") {
          if (this.game === null) return;   // вышли в меню — стрим догоняет вхолостую
          if (p.character) this.game.character = p.character;
          if ("companion" in p) this.game.companion = p.companion;
      if (p.quests) this.game.quests = p.quests;
          if (p.xp !== undefined) this.game.xp = p.xp;
          if (p.lore) this.game.lore = p.lore;
          this.updateCtx(p.ctx);
          this.renderSheet();
          this.renderLore();
        } else if (event === "choices") {
          this._pendingChoices = p.choices;
        } else if (event === "levelup") {
          this._leveled = p.level;
        } else if (event === "death") {
          this._death = p.name;
        } else if (event === "companion") {
          // действие спутника — отдельным сообщением перед рассказом мастера
          const cm = document.createElement("div");
          cm.className = "msg comp";
          cm.innerHTML = `<div class="who"><span>${this.esc(p.name)}</span></div><div class="body"></div>`;
          $(".body", cm).textContent = p.action;
          chat.insertBefore(cm, bodyEl);
          this.scrollChat();
        } else if (event === "achievement") {
          this._achvQueue = this._achvQueue || [];
          this._achvQueue.push(p);
        } else if (event === "notice") {
          this._notice(p);   // сообщение сервера о ходе: исчерпан дневной лимит внешнего API
        } else if (event === "error") {
          failDetail = p.detail;
        }
      });
      narrative = consumed || narrative;
    } catch (e) {
      failDetail = e.message;
      if (!narrative) {
        out.innerHTML = `<span class="muted">ответ не получен — попробуйте ещё раз</span>`;
      }
    }
    // синхронизация с сервером: индексы сообщений, свайпы, подсветка
    let synced = false;
    if (this.game) {
      try { this.game = await api.req("GET", `/api/games/${this.game.id}`); synced = true; } catch (e) { /* сервер молчит */ }
    }
    if (synced) {
      this.rebuildChat();
      if (failDetail) this._afterFailedTurn(url, userText, nBefore, sentFrom, failDetail);
    } else if (failDetail) {
      // сервер не отвечает и неизвестно, записан ли ход: перерисовка стёрла бы
      // написанное (действие и обрывок) — оставляем чат как есть
      this.toast("Ошибка хода: " + failDetail + ". Сервер недоступен — написанное оставлено на экране; обновите страницу, когда он вернётся.", "err");
    }
    // смерть/уровень/достижения показываем для любого завершённого ответа (в т.ч. свайпов)
    if (narrative) {
      if (this._death) {
        this.toast(`${this._death} пал. История окончена.`, "err");
        this._death = null;
      }
      if (this._leveled) {
        this.toast(`Новый уровень: ${this._leveled}! Очко характеристики — в листе героя`, "ok");
        this._leveled = null;
      }
    }
    this._achvToasts(this._achvQueue || []);
    this._achvQueue = [];
    this._flushNotices();
    if (narrative && (url.endsWith("/turn") || url.endsWith("/master-turn") || url.endsWith("/regenerate"))) {
      this.renderChoices(this._pendingChoices || []);
      this._pendingChoices = null;
      if (this.tts && !this.immersionVoices?.()) this._speakSmart(narrative);
    }
    this.renderChronicle();
    this.setBusy(false);
    this.pinToBottom();
    this.updateVN();
    // фокус — в поле того слоя, который сейчас виден (обычный чат или новелла)
    (!$("#vn-overlay").hidden ? $("#vn-action") : $("#action")).focus({ preventScroll: true });
    if (narrative && this.autoImage) this.genImage("scene", null, true);
  },

  // Записал ли сервер что-то за время «Продолжить»: появилась новая реплика или
  // прежняя стала длиннее (старый текст — её начало). Одной пометки «оборван» мало —
  // она могла стоять и до; правка реплики в другой вкладке — не «сохранено».
  _replyGrew(nBefore, lastText) {
    const msgs = this.game?.messages || [];
    const last = msgs.at(-1);
    return !!last && (msgs.length > nBefore
      || (last.content !== lastText && last.content.startsWith(lastText)));
  },

  // Сбойный ход сверен с сервером: уведомление говорит, что именно уцелело.
  // Сервер — источник истины: обрывок лежит в сейве с пометкой, а ход без
  // единого токена не записан вовсе — тогда действие возвращается в поле ввода.
  _afterFailedTurn(url, userText, nBefore, sentFrom, detail) {
    const msgs = this.game?.messages || [];
    const grew = msgs.length > nBefore;            // ход что-то записал
    const humanMaster = this.game?.master_mode === "human";
    if (grew && msgs.at(-1)?.interrupted) {
      // обрывок сохранён — rebuildChat уже показал пометку и «Продолжить»
      const what = humanMaster
        ? "Реплика героя оборвана, но сохранена — отредактируйте её или перегенерируйте"
        : "Ответ оборван, но обрывок сохранён — нажмите «Продолжить» у него";
      this.toast(`${what}. (${detail})`, "err");
    } else if (!grew && userText !== undefined) {
      // мастер не ответил вовсе: действия нет в истории — возвращаем в поле ввода.
      // Текст, набранный за время хода, не затираем — своё ставим перед ним
      sentFrom.value = sentFrom.value.trim() ? userText + "\n" + sentFrom.value : userText;
      if (sentFrom.id === "action") fitAction(); else fitVnAction();
      this.toast(`${humanMaster ? "Герой" : "Мастер"} не ответил — действие возвращено в поле ввода. (${detail})`, "err");
    } else if (!grew && url.endsWith("/regenerate")) {
      const again = msgs.at(-1)?.role === "user";   // перегенерировали неотвеченное действие
      this.toast(again
        ? `${humanMaster ? "Герой" : "Мастер"} не ответил — действие остаётся в истории, попробуйте ещё раз. (${detail})`
        : `Другой вариант не получен — прежний ответ остался. (${detail})`, "err");
    } else {
      this.toast(detail, "err");
    }
  },

  async consumeSSE(resp, onEvent) {
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = "", narrative = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const raw = buf.slice(0, i);
        buf = buf.slice(i + 2);
        let event = "message", data = "";
        for (const line of raw.split("\n")) {
          if (line.startsWith("event: ")) event = line.slice(7).trim();
          else if (line.startsWith("data: ")) data += line.slice(6);
        }
        if (!data) continue;
        let p;
        try { p = JSON.parse(data); } catch (e) { continue; }
        if (event === "token" && p.text) narrative += p.text;
        onEvent(event, p);
      }
    }
    return narrative;
  },

  async regenerate() {
    if (this.busy) return;
    const last = this.game.messages.at(-1);
    if (!last || last.role !== "assistant") { this.toast("Последнее сообщение — не мастера", "info"); return; }
    await this.runTurn(`/api/games/${this.game.id}/regenerate`, {});
  },

  // ---------- управление внутри визуальной новеллы ----------
  vnSend() {
    const ta = $("#vn-action");
    const text = ta.value.trim();
    if (!text || this.busy) return;
    ta.value = "";
    fitVnAction();
    this.sendAction(text);
  },

  vnCont() {
    if (this.busy) return;
    this.continueTurn();
  },

  async continueTurn() {
    if (this.busy) return;
    if (!this._canContinue()) { this.toast("Продолжать можно только ответ мастера", "info"); return; }
    this.setBusy(true);
    // что записано до «Продолжить» — по этому судим, дописал ли сервер хоть что-нибудь
    const nBefore = this.game.messages.length;
    const lastBefore = this.game.messages.at(-1).content;
    const out = this.renderMsg({ role: "assistant", content: lastBefore }, -2);
    out.classList.add("editing");
    this.scrollChat("smooth");
    let failDetail = "";   // причина сбоя: уведомление — после сверки с сервером
    try {
      const resp = await fetch(`/api/games/${this.game.id}/continue`, { method: "POST" });
      if (!resp.ok) throw new Error(readableError(resp.status, (await resp.json().catch(() => ({}))).detail));
      const base = out.textContent;
      await this.consumeSSE(resp, (event, p) => {
        if (event === "token") {
          this._contBuf = (this._contBuf || "") + p.text;
          out.textContent = base + "\n\n" + this._contBuf;
          this.scrollChat();
        } else if (event === "state" && p.character) {
          this.game.character = p.character;
          this.renderSheet();
        } else if (event === "levelup") {
          this._leveled = p.level;
        } else if (event === "death") {
          this._death = p.name;
        } else if (event === "notice") {
          this._notice(p);
        } else if (event === "error") failDetail = p.detail;
      });
    } catch (e) { failDetail = e.message; }
    this._contBuf = "";
    let synced = true;
    try { this.game = await api.req("GET", `/api/games/${this.game.id}`); } catch (e) { synced = false; }
    // сервер молчит: перерисовка устарыми данными стёрла бы дописанное — оставляем как есть
    if (synced) this.rebuildChat();
    if (failDetail) {
      // сервер сохранил написанное с пометкой «оборван» — его можно продолжить снова
      const kept = synced && this._replyGrew(nBefore, lastBefore);
      this.toast(kept
        ? `Продолжение оборвано, но написанное сохранено — продолжите ещё раз. (${failDetail})`
        : `Не удалось продолжить: ${failDetail}`, "err");
    }
    this._flushNotices();
    this.setBusy(false);
    if (synced) this.scrollChat("jump");
    this.updateVN();
  },

  showDiceWidget(r) {
    const w = document.createElement("div");
    const two = (r.dice || []).length > 1;   // преимущество или помеха: кубика два
    w.className = "dice-widget";
    w.innerHTML = `<div class="cube${r.success ? "" : " fail"}${r.crit ? " crit" : ""}">${r.die} ${r.mod >= 0 ? "+" : ""}${r.mod} = ${r.total}${two ? ` <span class="pair">(${r.dice[0]} и ${r.dice[1]})</span>` : ""}</div>
      <div class="lbl">${this.esc(r.stat)} · сложность ${r.dc}${r.mode ? ` · ${this.rollMode(r.mode)}` : ""} · ${this.rollVerdict(r)}</div>`;
    $("#chat").appendChild(w);
  },

  // ---------- заметка / летопись / лор ----------
  toggleNote() {
    const ed = $("#note-edit");
    ed.hidden = !ed.hidden;
    if (!ed.hidden) $("#authors-note").focus();
  },

  async saveNote(text) {
    const t = text.trim();
    try {
      await api.req("PUT", `/api/games/${this.game.id}/note`, { text: t });
      this.game.authors_note = t;
      $("#note-mark").hidden = !t;
      this.toast(t ? "Заметка сохранена — мастер её учтёт" : "Заметка очищена", "ok");
    } catch (e) { this.toast(e.message, "err"); }
  },

  renderChronicle() {
    if (!this.game) return;
    const box = $("#chronicle-box");
    const text = this.game.chronicle || "";
    box.textContent = text || "пока пусто — заполнится в долгой партии";
    box.classList.toggle("empty", !text);
    const note = $("#authors-note");
    if (document.activeElement !== note) note.value = this.game.authors_note || "";
    $("#note-mark").hidden = !(this.game.authors_note || "").trim();
  },

  renderLore() {
    this._npcRe = null; this._npcTips = null;  // состав знаний мог измениться
    const box = $("#lore-list");
    box.innerHTML = "";
    (this.game.lore || []).forEach((e, i) => {
      const el = document.createElement("div");
      el.className = "loree" + (e.enabled ? "" : " off");
      el.innerHTML = `
        <div class="head"><b title="${this.esc(e.title)}">${this.esc(e.title)}</b>
          ${e.pinned ? `<span class="pinmark" title="Всегда в контексте">${ic("pin", 11)}</span>` : ""}
          <button type="button" title="${e.pinned ? "Убрать из постоянного контекста" : "Держать всегда в контексте"}" aria-label="${e.pinned ? "Открепить запись" : "Прикрепить запись к контексту"}" data-onclick="pinLore" data-arg="${i}">${ic("pin", 14)}</button>
          <button type="button" title="Изменить описание" aria-label="Изменить описание записи" data-onclick="editLore" data-arg="${i}">${ic("pencil", 14)}</button>
          <button type="button" title="Внешность для художника" aria-label="Внешность для художника" data-onclick="editLoreAnchor" data-arg="${i}">${ic("palette", 14)}</button>
          <button type="button" title="${e.enabled ? "Выключить" : "Включить"}" aria-label="${e.enabled ? "Выключить запись" : "Включить запись"}" data-onclick="toggleLore" data-arg="${i}">${ic(e.enabled ? "eye" : "eyeOff", 14)}</button>
          <button type="button" class="danger" title="Удалить" aria-label="Удалить запись" data-onclick="delLore" data-arg="${i}">${ic("trash", 14)}</button>
        </div>
        ${(e.keywords || []).length ? `<div class="kw">${this.esc(e.keywords.join(", "))}</div>` : ""}
        <div class="lc">${this.esc(e.content)}</div>
        ${e.anchor ? `<div class="la" title="Внешность для художника — подставляется в картинки с этим персонажем">${this.esc(e.anchor)}</div>` : ""}
        ${e.portrait ? `<img class="npcface" src="/images/${this.game.id}/${this.esc(e.portrait)}" alt="${this.esc(e.title)}" loading="lazy">` : ""}`;
      $(".npcface", el)?.addEventListener("click", (ev) => { ev.stopPropagation(); this.openLightbox(ev.target.src); });
      box.appendChild(el);
    });
  },

  addLore() {
    const f = $("#lore-form");
    f.hidden = !f.hidden;
    if (!f.hidden) $("#lore-title").focus();
  },

  async saveLore() {
    const title = $("#lore-title").value.trim();
    const keys = $("#lore-keys").value.split(",").map((s) => s.trim()).filter(Boolean);
    const content = $("#lore-content").value.trim();
    if (!title || !content) { this.toast("Нужны название и факты", "err"); return; }
    this._rememberScroll();
    try {
      const lore = [...(this.game.lore || []), { title, keywords: keys.length ? keys : [title.toLowerCase()], content, enabled: true, pinned: $("#lore-pinned").checked }];
      this.game.lore = await api.req("PUT", `/api/games/${this.game.id}/lore`, { lore });
      $("#lore-form").reset();
      $("#lore-form").hidden = true;
      this.renderLore();
      this.rebuildChat();
      this.scrollChat("keep");
    } catch (err) { this.toast(err.message, "err"); }
  },

  async toggleLore(i) {
    i = +i;  // data-arg приходит строкой из делегирования
    this._rememberScroll();
    try {
      const lore = (this.game.lore || []).map((x, j) => (j === i ? { ...x, enabled: !x.enabled } : x));
      this.game.lore = await api.req("PUT", `/api/games/${this.game.id}/lore`, { lore });
      this.renderLore();
      this.rebuildChat();
      this.scrollChat("keep");
    } catch (e) { this.toast(e.message, "err"); }
  },

  async editLore(i) {
    i = +i;  // data-arg приходит строкой из делегирования
    const entry = this.game.lore[i];
    if (!entry) return;
    const text = await this.dialog({
      title: "Изменить описание",
      text: entry.title,
      ok: "Сохранить",
      input: { value: entry.content || "", placeholder: "Факты: кто это, отношение к герою…" },
    });
    if (text === null || !text.trim()) return;  // отмена или пусто — не трогаем
    try {
      const lore = (this.game.lore || []).map((x, j) => (j === i ? { ...x, content: text.trim() } : x));
      this.game.lore = await api.req("PUT", `/api/games/${this.game.id}/lore`, { lore });
      this.renderLore();
      this.toast("Описание обновлено", "ok");
    } catch (e) { this.toast(e.message, "err"); }
  },

  async pinLore(i) {
    i = +i;  // data-arg приходит строкой из делегирования
    // «всегда в контексте»: запись попадает в промпт мастера без совпадения ключей
    try {
      const lore = (this.game.lore || []).map((x, j) => (j === i ? { ...x, pinned: !x.pinned } : x));
      this.game.lore = await api.req("PUT", `/api/games/${this.game.id}/lore`, { lore });
      this.renderLore();
    } catch (e) { this.toast(e.message, "err"); }
  },

  async delLore(i) {
    i = +i;  // data-arg приходит строкой из делегирования
    const entry = this.game.lore[i];
    const ok = await this.dialog({ title: "Удалить запись?", text: entry.title, ok: "Удалить", danger: true });
    if (!ok) return;
    this._rememberScroll();
    try {
      const lore = (this.game.lore || []).filter((_, j) => j !== i);
      this.game.lore = await api.req("PUT", `/api/games/${this.game.id}/lore`, { lore });
      this.renderLore();
      this.rebuildChat();
      this.scrollChat("keep");
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ---------- контекст / сэмплер / озвучка / VN ----------
  updateCtx(ctx) {
    const fill = $("#ctxfill"), label = $("#ctxtext");
    if (!ctx) { fill.style.width = "0"; label.textContent = "память мастера"; return; }
    const pct = Math.min(100, Math.round(100 * ctx.used / ctx.max));
    fill.style.width = pct + "%";
    fill.className = pct >= 85 ? "crit" : pct >= 60 ? "warn" : "";
    const k = (n) => (n >= 10000 ? (n / 1000).toFixed(1).replace(".", ",") + " тыс." : n.toLocaleString("ru-RU"));
    // на узком экране виден только процент (длинная часть скрывается стилями)
    label.innerHTML = `<span class="ctx-long">память мастера: ${k(ctx.used)} из ${k(ctx.max)} токенов</span> · ${pct}%`;
  },

  initSampler() {
    const s = this.game.sampler || {};
    const tr = $("#temp-range"), pr = $("#topp-range");
    const show = () => { $("#temp-val").textContent = (+tr.value).toFixed(2); $("#topp-val").textContent = (+pr.value).toFixed(2); };
    tr.value = s.temperature ?? 0.85; pr.value = s.top_p ?? 0.95;
    show();
    tr.oninput = pr.oninput = show;
    tr.onchange = () => this.putSampler({ temperature: +tr.value });
    pr.onchange = () => this.putSampler({ top_p: +pr.value });
  },

  async putSampler(body) {
    try {
      this.game.sampler = await api.req("PUT", `/api/games/${this.game.id}/sampler`, body);
    } catch (e) { this.toast(e.message, "err"); }
  },

  renderTTS() {
    const b = $("#btn-tts");
    b.innerHTML = ic(this.tts ? "volume" : "volumeOff");
    b.classList.toggle("on", this.tts);
    b.title = this.tts ? "Озвучка включена — нажмите, чтобы выключить" : "Озвучивать ответы мастера";
  },

  toggleTTS() {
    if (!this.tts && !("speechSynthesis" in window)) { this.toast("Браузер не поддерживает синтез речи", "err"); return; }
    this.tts = !this.tts;
    LS.set("sf_tts", this.tts ? "1" : "0");
    if (!this.tts) speechSynthesis.cancel();
    this.renderTTS();
    this.toast(this.tts ? "Озвучка мастера включена" : "Озвучка выключена", "info");
  },

  speak(text) {
    try {
      speechSynthesis.cancel();
      const clean = text.replace(/[*_#>`~]/g, "").slice(0, 4000);
      const u = new SpeechSynthesisUtterance(clean);
      const ru = speechSynthesis.getVoices().find((v) => v.lang?.toLowerCase().startsWith("ru"));
      if (ru) u.voice = ru;
      u.lang = "ru-RU"; u.rate = 1.02;
      speechSynthesis.speak(u);
    } catch (e) { /* синтез недоступен — молча */ }
  },

  // ---------- визуальная новелла: листается по ходам мастера, у каждого хода свой фон ----------
  openVN() {
    if (!this._vnTurns().length) { this.toast("Мастер ещё ничего не рассказал", "info"); return; }
    // открываем на последнем ходу; сначала показать, потом наполнить: updateVN не работает со скрытым оверлеем
    this._vnBack = 0;
    $("#vn-overlay").hidden = false;
    this.updateVN();
  },
  closeVN() { this.stopImmersion?.(); $("#vn-overlay").hidden = true; },

  _vnTurns() {
    // ходы новеллы — реплики мастера (в режиме «вы ведёте» и в мультиплеере это реплики героя)
    return ((this.game && this.game.messages) || []).filter((m) => m.role === "assistant");
  },

  updateVN() {
    const ov = $("#vn-overlay");
    if (ov.hidden || !this.game) return;
    const turns = this._vnTurns();
    const latest = turns[turns.length - 1];
    if (!latest) return;
    // последним стал другой ход (мастер ответил, реплику перегенерировали или удалили, открыли
    // другую партию) — показываем его: историю листают назад, новый ход возвращает к настоящему
    if (this._vnLatest !== latest.ts) { this._vnLatest = latest.ts; this._vnBack = 0; }
    this._vnBack = Math.min(this._vnBack || 0, turns.length - 1);
    const msg = turns[turns.length - 1 - this._vnBack];
    const text = $("#vn-text");
    // та же безопасная разметка, что в чате: курсив/списки вместо звёздочек
    this.renderRich(text, msg.content || "");
    text.classList.toggle("history", this._vnBack > 0);
    if (msg.interrupted) {
      // оборванный ответ и здесь с пометкой — «Продолжить» в новелле всегда под рукой
      const mark = document.createElement("p");
      mark.className = "vncut";
      mark.textContent = this.game.master_mode === "human"
        ? "реплика оборвана — отредактируйте или перегенерируйте её в чате"
        : "ответ оборван — продолжите кнопкой внизу";
      text.appendChild(mark);
    }
    const pic = this._vnBackground(turns, turns.length - 1 - this._vnBack);
    this._vnSetBg(pic ? `/images/${this.game.id}/${pic.file}` : "");
    const box = $("#vn-choices");
    box.innerHTML = "";
    if (this._vnBack > 0) {
      // в истории выборы не действуют — только вернуться к последнему ходу
      const back = document.createElement("button");
      back.type = "button";
      back.textContent = "Вернуться к последнему ходу";
      back.onclick = () => this.vnLatest();
      box.appendChild(back);
    } else {
      // только сами выборы (прямые дети .choices); инструменты чата заменяет
      // постоянная панель ввода внизу новеллы (#vn-input)
      for (const b of $$(".choices > button")) {
        const nb = document.createElement("button");
        nb.type = "button";
        nb.textContent = b.textContent;
        nb.onclick = () => { this.closeVN(); b.click(); };
        box.appendChild(nb);
      }
    }
    this._vnNav(turns.length);
    this.immersionFrame?.(msg);
  },

  _vnBackground(turns, at) {
    // фон хода — его собственная сцена; своей нет (ещё рисуется, авто-арт выключен) — последняя
    // сцена более раннего хода: место действия не менялось. Совсем без привязанных сцен (старый
    // сейв, сцены ещё не рисовали) — как раньше: последняя сцена, за неимением — последняя
    // картинка. Сцена с меткой чужого хода (реплику удалили) фоном не служит.
    const imgs = (this.game && this.game.images) || [];
    const owner = new Map(turns.map((m, k) => [m.ts, k]));   // реплики одной секунды: хозяйка — последняя
    const scene = new Map();
    for (const pic of imgs) if (pic.mode === "scene" && pic.turn) scene.set(pic.turn, pic);
    for (let k = at; k >= 0; k--) {
      const ts = turns[k].ts;
      if (ts && owner.get(ts) === k && scene.has(ts)) return scene.get(ts);
    }
    const plain = imgs.filter((pic) => pic.mode === "scene" && !pic.turn);
    return plain[plain.length - 1] || imgs.filter((pic) => pic.mode !== "scene").pop() || null;
  },

  _vnSetBg(src) {
    if (src === this._vnBgSrc) return;   // тот же фон — без новой загрузки и анимации
    this._vnBgSrc = src;
    const cur = this._vnBgLayer || "a", nxt = cur === "a" ? "b" : "a";
    const layers = { a: $("#vn-bg-a"), b: $("#vn-bg-b") };
    const oldEl = layers[cur], newEl = layers[nxt];
    if (!oldEl || !newEl) return;
    const apply = () => {
      if (this._vnBgSrc !== src) return;   // за время загрузки фон уже сменили — эта картинка опоздала
      this._vnBgLayer = nxt;
      newEl.style.zIndex = "2";
      oldEl.style.zIndex = "1";
      newEl.style.backgroundImage = src ? `url("${src}")` : "linear-gradient(160deg,#151a26,#05060a)";
      // новый слой проявляется над старым и лишь потом старый убирается — без провала в темноту.
      // 900 мс — чуть дольше перехода слоёв в стилях (.8s)
      nextFrame(() => {
        newEl.style.opacity = "1";
        setTimeout(() => { if (this._vnBgLayer === nxt) oldEl.style.opacity = "0"; }, 900);
      });
    };
    if (!src) { apply(); return; }
    // дождаться загрузки: иначе слой проявится, а картинка появится позже — рывком
    const img = new Image();
    let done = false;
    const go = () => { if (!done) { done = true; apply(); } };
    img.onload = go;
    img.onerror = go;
    setTimeout(go, 2500);   // не грузится — не держим прежний фон бесконечно
    img.src = src;
  },

  _vnNav(total) {
    const nav = $("#vn-nav");
    if (!nav) return;
    nav.hidden = total < 2;   // один ход — листать нечего
    $("#vn-count").textContent = `ход ${total - this._vnBack} из ${total}`;
    $("#vn-prev").disabled = this._vnBack >= total - 1;
    $("#vn-next").disabled = this._vnBack <= 0;
  },

  vnPrev() {
    if (this._vnBack < this._vnTurns().length - 1) { this._vnBack++; this.updateVN(); }
  },
  vnNext() {
    if (this._vnBack > 0) { this._vnBack--; this.updateVN(); }
  },
  vnLatest() { this._vnBack = 0; this.updateVN(); },

  // ---------- выборы ----------
  renderChoices(choices) {
    $$(".choices").forEach((c) => c.remove());
    if (!choices || !choices.length) return;
    const chat = $("#chat");
    const box = document.createElement("div");
    box.className = "choices";
    for (const ch of choices.slice(0, 4)) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = ch;
      b.onclick = () => { box.remove(); this.sendAction(ch); };
      box.appendChild(b);
    }
    // инструменты управления: свой вариант и продолжение обрезанного ответа
    const tools = document.createElement("div");
    tools.className = "choices-tools";
    const own = document.createElement("button");
    own.type = "button";
    own.textContent = "Свой вариант…";
    own.onclick = async () => {
      const text = await this.dialog({ title: "Свой вариант", ok: "Отправить",
        input: { placeholder: "Что делает ваш герой?" } });
      if (text && text.trim()) { box.remove(); this.sendAction(text.trim()); }
    };
    const cont = document.createElement("button");
    cont.type = "button";
    cont.textContent = "Продолжить ответ";
    cont.onclick = () => { box.remove(); this.continueTurn(); };
    // в мультиплеере продолжение недоступно (эндпоинт закрыт) — не показываем мёртвую кнопку
    tools.append(own);
    if (!this.game?.mp) tools.append(cont);
    box.appendChild(tools);
    chat.appendChild(box);
    this.scrollChat("jump");
    if (!$("#vn-overlay").hidden) this.updateVN();
  },

  async hintChoices() {
    if (this.busy) return;
    this.toast("Мастер придумывает варианты…", "info");
    try {
      const r = await api.req("POST", `/api/games/${this.game.id}/choices`);
      if (r.choices?.length) this.renderChoices(r.choices);
      else this.toast("Мастер не придумал вариантов", "info");
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ---------- кубики ----------
  rollMode(mode) {
    return mode === "advantage" ? "с преимуществом" : "с помехой";
  },

  rollVerdict(r) {
    if (r.crit === "success") return "критический успех";
    if (r.crit === "fail") return "критический провал";
    return r.success ? "успех" : "провал";
  },

  // строка броска проверки — одна для потока хода и для мультиплеера
  rollText(p) {
    const how = p.mode ? `, ${this.rollMode(p.mode)}` : "";
    const pair = (p.dice || []).length > 1 ? ` (${p.dice[0]} и ${p.dice[1]})` : "";
    return (p.who ? p.who+" · " : "") + `Проверка: ${p.stat}, сложность ${p.dc}${how} — d20: ${p.die}${pair} ${p.mod >= 0 ? "+" : ""}${p.mod} = ${p.total}, ${this.rollVerdict(p)}`;
  },

  async roll(expr, mode = "") {
    try {
      const r = await api.req("POST", `/api/games/${this.game.id}/dice`, { expr, mode });
      const log = $("#dicelog");
      const line = document.createElement("div");
      const m = r.mod ? (r.mod > 0 ? "+" : "") + r.mod : "";
      // с преимуществом или помехой кубика два: показываем оба и тот, что взят
      const head = (r.dice || []).length > 1
        ? `${r.expr} ${this.rollMode(r.mode)}: [${r.dice.join(", ")}], берём ${r.rolls[0]}`
        : `${r.expr}: [${r.rolls.join(", ")}]`;
      line.innerHTML = `<span>${this.esc(head)}${m}</span><b>= ${r.total}</b>`;
      log.prepend(line);
      while (log.children.length > 12) log.lastChild.remove();
    } catch (e) { this.toast(e.message, "err"); }
  },

  rollAdv() {
    return this.roll("1d20", "advantage");
  },

  rollDis() {
    return this.roll("1d20", "disadvantage");
  },

  // правило критических (натуральная 20 — успех, 1 — провал) хранится в партии
  async toggleDiceCrit(on) {
    try {
      await api.req("PUT", `/api/games/${this.game.id}/dice`, { crit: !!on });
      if (this.game) this.game.dice_crit = !!on;
    } catch (e) {
      $("#dice-crit").checked = !on;
      this.toast(e.message, "err");
    }
  },

  // ---------- картинки ----------
  toggleAutoImage(on) {
    this.autoImage = !!on;
    LS.set("sf_autoimg", this.autoImage ? "1" : "0");
  },

  async genImage(mode, promptText, silent) {
    if (mode !== "portrait" && mode !== "scene" && mode !== "custom") return;
    // делегирование кликов передаёт (arg, event): событие не строка — промпта нет
    if (typeof promptText !== "string") promptText = "";
    // Рисунки стоят в общей очереди на сервере, поэтому ручная картинка не ждёт
    // идущего авто-арта или портрета НПС. Своя ручная заявка — одна в полёте:
    // случайный дубль стоит минут, а на внешнем API — денег
    const manual = !silent;
    if (manual && this._imgqJob) { this.toast("Ваша картинка уже в очереди — дождитесь или снимите её", "info"); return; }
    if (mode === "custom") {
      const p = await this.dialog({
        title: "Что нарисовать?", text: "Можно по-русски — мастер переведёт в промпт.",
        ok: "Нарисовать", input: { placeholder: "Описание сцены…" },
      });
      if (!p || !p.trim()) return;
      promptText = p.trim();
    }
    if (!this.game) return;
    const gid = this.game.id;
    const jobId = "c" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
    if (manual) this._imgqJob = jobId;
    else this._imgqAuto = (this._imgqAuto || 0) + 1;
    if (manual) this.toast("Рисую иллюстрацию…", "info");
    this._imgqWake();
    try {
      const meta = await api.req("POST", `/api/games/${gid}/image`,
        { mode, prompt: promptText || "", auto: !manual, job_id: jobId });
      if (!this.game || this.game.id !== gid) return;   // за время рисунка ушли из партии
      this._achvToasts(meta.achievements);
      if (meta.notice) this.toast(meta.notice, "info");   // например: рисовала локальная ветка — исчерпан лимит
      delete meta.achievements;   // служебные поля не должны попадать в галерею
      delete meta.notice;
      this.game.images = [...(this.game.images || []), meta];
      this.renderGallery();
      if (mode === "portrait") this.renderSheet();
      else this.updateVN();
      if (manual) this.openLightbox(`/images/${gid}/${meta.file}`, meta.file);
    } catch (e) {
      if (e.status === 409 && /отменено/.test(e.message)) {
        if (manual) this.toast("Рисование отменено", "info");   // сняли с очереди
      } else if (manual || (this.game && this.game.id === gid)) {
        this.toast("Не получилось: " + e.message, "err");
      }
    } finally {
      if (manual) { if (this._imgqJob === jobId) this._imgqJob = null; }
      else this._imgqAuto = Math.max(0, (this._imgqAuto || 0) - 1);
      this._imgqWake();
    }
  },

  genImageCustom() { return this.genImage("custom"); },

  // ---------- очередь картинок ----------
  // Сама очередь — на сервере (app/images.py): строго по одной, ручная картинка
  // раньше авто-арта и портретов НПС. Здесь только индикатор и снятие ждущего.
  _imgqLabel(job) {
    const other = this.game && job.game_id && job.game_id !== this.game.id;
    return (other ? "(другая партия) " : "") + (job.label || "картинка");
  },

  _imgqDelay(st) {
    // очередь занята или своя заявка в полёте — каждые 1,5 с; в пустую незачем спешить
    const live = (st && (st.active || st.waiting.length)) || this._imgqJob || this._imgqAuto;
    return live ? 1500 : 6000;
  },

  _imgqWake() {
    // заявку только что поставили: берём статус сразу, а не через 6 с
    clearTimeout(this._imgqTimer);
    this._imgqTimer = setTimeout(() => this._imgqTick(), 150);
  },

  async _imgqTick() {
    if (!this.game) return;
    const gen = this._imgqGen;
    let st = null;
    try { st = await api.req("GET", "/api/images/queue"); } catch (e) { st = null; }
    if (!this.game || gen !== this._imgqGen) return;   // за время опроса ушли из партии
    this._imgqRender(st);
    clearTimeout(this._imgqTimer);                     // побудка в полёте не удвоит цепочку
    this._imgqTimer = setTimeout(() => this._imgqTick(), this._imgqDelay(st));
  },

  _imgqStart() { this._imgqStop(); this._imgqWake(); },

  _imgqStop() {
    clearTimeout(this._imgqTimer);
    this._imgqTimer = null;
    this._imgqGen = (this._imgqGen || 0) + 1;   // опрос в полёте не перезапустит цепочку
    this._imgqJob = null;
    this._imgqAuto = 0;
    const box = $("#img-queue");
    if (box) { box.hidden = true; box.innerHTML = ""; }
  },

  _imgqRender(st) {
    const box = $("#img-queue");
    if (!box) return;
    const jobs = (st && st.waiting) || [];
    if (!st || (!st.active && !jobs.length)) { box.hidden = true; box.innerHTML = ""; return; }
    box.innerHTML = "";
    if (st.active) {
      const s = Math.max(0, st.active.elapsed | 0);
      const head = document.createElement("div");
      head.className = "imgq-line";
      head.textContent = `рисует: ${this._imgqLabel(st.active)} · ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
      box.appendChild(head);
    }
    if (jobs.length) {
      const cap = document.createElement("div");
      cap.className = "imgq-line";
      cap.textContent = `в очереди: ${jobs.length}`;
      box.appendChild(cap);
      jobs.forEach((job, i) => {
        const row = document.createElement("div");
        row.className = "imgq-line imgq-wait";
        row.textContent = `${i + 1}. ${this._imgqLabel(job)}`;   // имена НПС — только текстом
        if (this.game && job.game_id === this.game.id) {
          const b = document.createElement("button");
          b.type = "button";
          b.className = "qbtn";
          b.title = "Снять с очереди";
          b.setAttribute("aria-label", "Снять с очереди");
          b.dataset.onclick = "imgqCancel";
          b.dataset.arg = job.id;
          b.innerHTML = ic("close", 12);
          row.appendChild(b);
        }
        box.appendChild(row);
      });
    }
    box.hidden = false;
  },

  async imgqCancel(jobId) {
    try {
      await api.req("DELETE", `/api/images/queue/${encodeURIComponent(jobId)}`);
      this.toast("Картинка снята с очереди", "info");
    } catch (e) { this.toast(e.message, "info"); }   // уже рисует или уже снята — не ошибка
    this._imgqWake();
  },

  renderGallery() {
    const g = $("#gallery");
    const imgs = (this.game.images || []).filter((i) => i.mode !== "npc").slice(-5).reverse();
    g.innerHTML = "";
    imgs.forEach((im, k) => {
      const b = document.createElement("button");
      b.type = "button";
      b.title = im.prompt || "";
      if (k === 0) b.classList.add("last");
      b.innerHTML = `<img src="/images/${this.game.id}/${im.file}" alt="" loading="lazy">` +
        (im.origin === "external" ? `<span class="gext">API</span>` : "") +
        (im.file === this.game.ref_portrait ? `<span class="gref" title="Опорный портрет героя — новые портреты рисуются с оглядкой на эту картинку">опора</span>` : "");
      b.onclick = () => this.openLightbox(b.querySelector("img").src, im.file);
      g.appendChild(b);
    });
  },

  openLightbox(src, file = "") {
    // file — имя картинки в партии: для неё можно назначить опорный портрет героя
    this._lightboxFile = file;
    $("#lightbox-img").src = src;
    $("#lightbox").hidden = false;
    this._renderLightboxRef();
  },

  closeLightbox() {
    $("#lightbox").hidden = true;
    $("#lightbox-img").src = "";
    this._lightboxFile = "";
  },

  // ---------- опорный портрет героя: новые портреты рисуются с оглядкой на эту картинку ----------
  _renderLightboxRef() {
    const btn = $("#lightbox-ref");
    if (!btn) return;
    const file = this._lightboxFile || "";
    const on = !!file && this.game?.ref_portrait === file;
    btn.hidden = !file;
    btn.textContent = on ? "Это опорный портрет героя — убрать" : "Сделать опорным портретом героя";
    btn.title = "Новые портреты героя рисуются с оглядкой на эту картинку. Только портреты: " +
      "в сценах движок переносит внешность лишь вместе с кадром — там героя делает узнаваемым описание для художника";
  },

  async refPortraitToggle() {
    const gid = this.game?.id;
    const file = this._lightboxFile || "";
    if (!gid || !file) return;
    const on = this.game.ref_portrait !== file;
    try {
      const r = await api.req("PUT", `/api/games/${gid}/ref-portrait`, { file: on ? file : "" });
      this.game.ref_portrait = r.ref_portrait || null;
      this._renderLightboxRef();
      this.renderGallery();
      this.toast(on
        ? "Теперь новые портреты героя рисуются с оглядкой на эту картинку. Сцены — без опоры."
        : "Опорный портрет снят — портреты рисуются по описанию для художника", on ? "ok" : "info");
    } catch (e) { this.toast(e.message, "err"); }
  },

  exportStory() { window.open(`/api/games/${this.game.id}/export`, "_blank"); },

  exportStoryHTML() {
    $("#book-modal").hidden = false;
  },

  closeExportBook() { $("#book-modal").hidden = true; },

  exportBookTheme(theme) {
    $("#book-modal").hidden = true;
    window.open(`/api/games/${this.game.id}/export/html?theme=${encodeURIComponent(theme)}`, "_blank");
  },

  // ---------- отображение рассказа (тумблеры разметки) ----------
  openMarkup() {
    const box = $("#markup-opts");
    box.textContent = "";
    const opts = [
      ["npcs", "Подсветка имён НПС"],
      ["bars", "Прогресс-бары из блоков"],
      ["tags", "Метки в [квадратных скобках]"],
      ["nums", "Числа: урон, опыт, проценты"],
    ];
    for (const [key, label] of opts) {
      const line = document.createElement("label");
      line.className = "checkline";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = this._mk(key);
      cb.onchange = () => {
        LS.set("mk_" + key, cb.checked ? "1" : "0");
        this._npcRe = null;   // кэш подсветки сбрасываем
        this.rebuildChat();
      };
      const span = document.createElement("span");
      span.textContent = label;
      line.append(cb, span);
      box.appendChild(line);
    }
    $("#markup-modal").hidden = false;
  },

  closeMarkup() { $("#markup-modal").hidden = true; },

  // ---------- живой индикатор движка ----------
  _engineStart() {
    this._engineStop();
    this._engineTick();
    this._engineTimer = setInterval(() => this._engineTick(), 15000);
  },

  _engineStop() {
    if (this._engineTimer) { clearInterval(this._engineTimer); this._engineTimer = null; }
    const chip = $("#engine-chip");
    if (chip) chip.hidden = true;
    this._engineStatus = null;
  },

  async _engineTick() {
    let st = null;
    try { st = await api.req("GET", "/api/engine/models/status"); }
    catch (e) { st = null; }
    if (this.game === null) return;   // за время запроса вышли в меню
    this._engineStatus = st;
    this._renderEngineCaps();
    // при старте партии — один раз на каждую подсказку: чего движку не хватает и что делать
    // (например, обновить koboldcpp.exe); каждые 15 секунд одно и то же не сыплем
    if (st && st.hint && this._engineHintShown !== st.hint) {
      this._engineHintShown = st.hint;
      this.toast(st.hint, "info");
    }
    const chip = $("#engine-chip");
    if (!chip) return;
    chip.title = (st && st.hint) || "";
    if (!st || !st.up) {
      chip.hidden = false; chip.className = "echip err"; chip.textContent = "движок: недоступен";
      return;
    }
    chip.hidden = false;
    if (st.model) {
      chip.className = "echip ok"; chip.textContent = "движок: " + st.model;
    } else {
      // модели выгружены (ветки на внешних API): сервер отдаёт null вместо имени;
      // в nomodel-режиме художник и озвучка движка продолжают работать
      chip.className = "echip"; chip.textContent = "движок: модели выгружены";
    }
  },

  // ---------- возможности движка: версия, админ-API, img2img, озвучка ----------
  _engineCapsText(st) {
    if (!st || !st.up) return "Движок: недоступен";
    const yn = (v) => (v === true ? "есть" : v === false ? "нет" : "неизвестно");
    return `KoboldCpp${st.version ? " " + st.version : ""} · админ-API: ${st.admin ? "есть" : "нет"}` +
      ` · img2img: ${yn(st.img2img)} · озвучка: ${st.tts ? "есть" : "нет"} · распознавание: ${st.stt ? "есть" : "нет"}`;
  },

  _renderEngineCaps() {
    const line = $("#engine-caps-line");
    if (!line) return;
    const st = this._engineStatus;
    line.textContent = this._engineCapsText(st) + (st && st.hint ? " — " + st.hint : "");
    line.className = "diag-out" + (st && st.hint ? " err" : "");
    line.title = (st && st.hint) || "";
  },

  // ---------- озвучка: движковый TTS (Qwen3-TTS) с откатом на браузерный ----------
  async speakMsg(idx) {
    const m = this.game?.messages?.[idx];
    if (!m) return;
    await this._speakSmart(m.content || "");
  },

  async _speakSmart(text) {
    const clean = String(text || "").replace(/[*_#>`~]/g, "").slice(0, 4000);
    if (!clean) return;
    if (this._engineStatus?.tts) {
      const key = clean.slice(0, 80);
      try {
        let url = this._ttsCache && this._ttsCache[key];
        if (!url) {
          const r = await fetch("/api/tts", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text: clean }),
          });
          if (!r.ok) throw new Error("tts " + r.status);
          url = URL.createObjectURL(await r.blob());
          this._ttsCache = this._ttsCache || {};
          const keys = Object.keys(this._ttsCache);
          if (keys.length > 12) URL.revokeObjectURL(this._ttsCache[keys[0]]), delete this._ttsCache[keys[0]];
          this._ttsCache[key] = url;
        }
        this._stopAudio();
        this._audio = new Audio(url);
        this._audio.play();
        return;
      } catch (e) { /* движковый не вышел — ниже прозвучит браузерный */ }
    }
    this.speak(text);
  },

  _stopAudio() {
    if (this._audio) { try { this._audio.pause(); } catch (e) {} this._audio = null; }
    try { window.speechSynthesis?.cancel?.(); } catch (e) {}
  },

  // ---------- голосовой ввод (Whisper через движок) ----------
  async toggleMic() {
    const btn = $("#btn-mic");
    if (this._micRec && this._micRec.state === "recording") {
      this._micRec.stop();
      return;
    }
    if (!this._engineStatus?.stt) {
      this.toast("Голосовой ввод недоступен: движок без модели распознавания — положите Whisper GGUF в stack/models и перезапустите движок", "info");
      return;
    }
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (e) { this.toast("Микрофон не доступен: " + e.message, "err"); return; }
    const chunks = [];
    const rec = new MediaRecorder(stream);
    this._micRec = rec;
    btn.classList.add("rec");
    rec.ondataavailable = (e) => chunks.push(e.data);
    rec.onstop = async () => {
      btn.classList.remove("rec");
      stream.getTracks().forEach((t) => t.stop());
      this._micRec = null;
      try {
        const b64 = await this._blobToWavBase64(new Blob(chunks, { type: chunks[0]?.type || "audio/webm" }));
        const r = await api.req("POST", "/api/stt", { audio: b64 });
        const text = (r.text || "").trim();
        if (!text) { this.toast("Речь не распознана", "info"); return; }
        const box = $("#action");
        box.value = box.value ? box.value.replace(/\s*$/, " ") + text : text;
        box.focus();
      } catch (e) { this.toast("Распознавание не удалось: " + e.message, "err"); }
    };
    rec.start();
    this.toast("Говорите — ещё одно нажатие закончить запись", "info");
  },

  async _blobToWavBase64(blob) {
    // движок понимает wav: декодируем что дал браузер и перегоняем в 16 кГц моно 16 бит
    const buf = await blob.arrayBuffer();
    const ctx = new (window.AudioContext || window.webkitAudioContext)();
    const decoded = await ctx.decodeAudioData(buf);
    ctx.close();
    const rate = 16000;
    const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * rate)), rate);
    const src = off.createBufferSource();
    src.buffer = decoded;
    src.connect(off.destination);
    src.start();
    const rendered = await off.startRendering();
    const pcm = rendered.getChannelData(0);
    const wav = new Uint8Array(44 + pcm.length * 2);
    const dv = new DataView(wav.buffer);
    const wstr = (o, s) => { for (let i = 0; i < s.length; i++) dv.setUint8(o + i, s.charCodeAt(i)); };
    wstr(0, "RIFF"); dv.setUint32(4, 36 + pcm.length * 2, true); wstr(8, "WAVE");
    wstr(12, "fmt "); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
    dv.setUint32(24, rate, true); dv.setUint32(28, rate * 2, true); dv.setUint16(32, 2, true);
    dv.setUint16(34, 16, true); wstr(36, "data"); dv.setUint32(40, pcm.length * 2, true);
    for (let i = 0; i < pcm.length; i++) {
      dv.setInt16(44 + i * 2, Math.max(-32768, Math.min(32767, pcm[i] * 32767)), true);
    }
    let bin = "";
    const CHUNK = 32768;
    for (let i = 0; i < wav.length; i += CHUNK) bin += String.fromCharCode.apply(null, wav.subarray(i, i + CHUNK));
    return btoa(bin);
  },

  // ---------- история версий партии ----------
  async openBackups() {
    $("#backups-modal").hidden = false;
    const list = $("#backups-list");
    list.textContent = "Читаю версии…";
    let j;
    try { j = await api.req("GET", `/api/games/${this.game.id}/backups`); }
    catch (e) { list.textContent = "Не вышло: " + e.message; return; }
    list.textContent = "";
    const items = j.backups || [];
    if (!items.length) {
      list.textContent = "Версий пока нет — они появляются при каждом сохранении партии.";
      return;
    }
    for (const b of items) {
      const row = document.createElement("div");
      row.className = "backup-row";
      const when = document.createElement("span");
      when.className = "when";
      when.textContent = (b.updated_at || "").replace("T", " ");
      const meta = document.createElement("span");
      meta.className = "meta";
      meta.textContent = `${b.messages} сообщений · ${b.xp} опыта`;
      const btn = document.createElement("button");
      btn.className = "mini";
      btn.textContent = "Восстановить";
      btn.onclick = () => this.restoreBackupUI(b.file, when.textContent);
      row.append(when, meta, btn);
      list.appendChild(row);
    }
  },

  closeBackups() { $("#backups-modal").hidden = true; },

  async restoreBackupUI(fname, label) {
    const ok = await this.dialog({
      title: "Восстановить версию?",
      text: `Партия вернётся к состоянию «${label}». Текущее состояние тоже сохранится версией — откат отката возможен.`,
      ok: "Восстановить", danger: true,
    });
    if (!ok) return;
    try {
      await api.req("POST", `/api/games/${this.game.id}/backups/${encodeURIComponent(fname)}/restore`);
      this.toast("Версия восстановлена", "ok");
      this.closeBackups();
      await this.openGame(this.game.id);
    } catch (e) { this.toast("Не вышло: " + e.message, "err"); }
  },

  // ---------- главы: таймлайн и откат ----------
  renderChapters() {
    const bar = $("#chapters-bar");
    if (!bar) return;
    const chapters = this.game?.chapters || [];
    bar.hidden = chapters.length === 0;
    bar.textContent = "";
    chapters.forEach((ch, i) => {
      const dot = document.createElement("button");
      dot.className = "chapter-dot" + (i === chapters.length - 1 ? " active" : "");
      dot.title = ch.title + " — клик: перейти, правая кнопка: откат к началу";
      dot.textContent = String(i + 1);
      dot.onclick = () => this.jumpToChapter(ch);
      dot.oncontextmenu = (e) => { e.preventDefault(); this.rewindChapterUI(ch); };
      bar.appendChild(dot);
    });
  },

  jumpToChapter(ch) {
    const el = $(`#chat .msg[data-idx="${ch.start}"]`);
    if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
  },

  async rewindChapterUI(ch) {
    const ok = await this.dialog({
      title: "Откатить к началу главы?",
      text: `Все ходы и их последствия после начала «${ch.title}» будут отменены. ` +
        "Перед откатом партия сохранится отдельной версией — откат отката возможен.",
      ok: "Откатить", danger: true,
    });
    if (!ok) return;
    try {
      await api.req("POST", `/api/games/${this.game.id}/rewind-chapter/${ch.id}`);
      this.toast("Глава откачена", "ok");
      await this.openGame(this.game.id);
    } catch (e) { this.toast("Не вышло: " + e.message, "err"); }
  },

  // ---------- кодекс мира ----------
  openCodex() {
    $("#codex-modal").hidden = false;
    this.renderCodex();
  },

  closeCodex() { $("#codex-modal").hidden = true; },

  renderCodex() {
    const entries = this.game?.codex || [];
    const npcs = (this.game?.lore || []).filter((e) => e.portrait || e.enabled !== false);
    const tabs = [
      ["all", "Все", entries.length + npcs.length],
      ["npc", "НПС", npcs.length],
      ["location", "Локации", entries.filter((e) => e.kind === "location").length],
      ["item", "Предметы", entries.filter((e) => e.kind === "item").length],
    ];
    const tabsEl = $("#codex-tabs");
    tabsEl.textContent = "";
    tabs.forEach(([key, label, n]) => {
      const b = document.createElement("button");
      b.className = "mini" + (key === (this._codexTab || "all") ? " active" : "");
      b.textContent = `${label} (${n})`;
      b.onclick = () => { this._codexTab = key; this.renderCodex(); };
      tabsEl.appendChild(b);
    });
    const list = $("#codex-list");
    list.textContent = "";
    const tab = this._codexTab || "all";
    const rows = tab === "npc" ? [] : entries.filter((e) => tab === "all" || e.kind === tab);
    rows.forEach((e) => list.appendChild(this.codexRow(e)));
    if (tab === "npc" || tab === "all") {
      npcs.forEach((e) => {
        if (tab === "npc" || !entries.some((x) => x.title === e.title))
          list.appendChild(this.npcRow(e));
      });
    }
    if (!list.children.length) {
      const empty = document.createElement("div");
      empty.className = "codex-empty";
      empty.textContent = "Пока пусто — кодекс растёт по мере исследования мира.";
      list.appendChild(empty);
    }
  },

  codexRow(e) {
    const row = document.createElement("div");
    row.className = "codex-row";
    const glyph = document.createElement("span");
    glyph.className = "codex-glyph";
    glyph.textContent = (e.title || "?").slice(0, 1).toUpperCase();
    const tag = document.createElement("span");
    tag.className = "codex-kind";
    tag.textContent = { location: "Локация", item: "Предмет", npc: "НПС" }[e.kind] || "";
    const title = document.createElement("b");
    title.textContent = e.title;
    const text = document.createElement("div");
    text.className = "codex-text";
    text.textContent = e.text || "—";
    const btns = document.createElement("div");
    btns.className = "codex-btns";
    const edit = document.createElement("button");
    edit.className = "mini";
    edit.textContent = "Править";
    edit.onclick = () => this.editCodexEntryUI(e);
    const del = document.createElement("button");
    del.className = "mini";
    del.textContent = "Удалить";
    del.onclick = () => this.delCodexEntryUI(e);
    btns.append(edit, del);
    row.append(glyph, tag, title, text, btns);
    return row;
  },

  npcRow(e) {
    const row = document.createElement("div");
    row.className = "codex-row";
    const glyph = document.createElement("span");
    glyph.className = "codex-glyph";
    glyph.textContent = (e.title || "?").slice(0, 1).toUpperCase();
    const tag = document.createElement("span");
    tag.className = "codex-kind";
    tag.textContent = "НПС";
    const title = document.createElement("b");
    title.textContent = e.title;
    const text = document.createElement("div");
    text.className = "codex-text";
    text.textContent = e.content || "—";
    row.append(glyph, tag, title, text);
    return row;
  },

  async editCodexEntryUI(e) {
    const text = await this.dialog({
      title: `Описание: ${e.title}`,
      ok: "Сохранить", input: { value: e.text || "", placeholder: "Что важно помнить об этом…" },
    });
    if (text === null) return;
    try {
      await api.req("PUT", `/api/games/${this.game.id}/codex/${e.id}`,
        { kind: e.kind, title: e.title, text });
      await this.openGame(this.game.id);
      this.renderCodex();
    } catch (err) { this.toast("Не вышло: " + err.message, "err"); }
  },

  async delCodexEntryUI(e) {
    const ok = await this.dialog({
      title: "Удалить запись?",
      text: `«${e.title}» исчезнет из кодекса.`,
      ok: "Удалить", danger: true,
    });
    if (!ok) return;
    try {
      await api.req("DELETE", `/api/games/${this.game.id}/codex/${e.id}`);
      await this.openGame(this.game.id);
      this.renderCodex();
    } catch (err) { this.toast("Не вышло: " + err.message, "err"); }
  },

  async addCodexEntryUI() {
    const title = await this.dialog({
      title: "Новая запись кодекса",
      ok: "Дальше", input: { placeholder: "Название: локация или предмет" },
    });
    if (!title) return;
    const isLoc = await this.dialog({
      title: "Что это?",
      text: "ОК — локация, «Отмена» — предмет.",
      ok: "Локация",
    });
    const text = await this.dialog({
      title: "Описание (необязательно)",
      ok: "Добавить", input: { placeholder: "Что важно помнить…" },
    });
    try {
      await api.req("POST", `/api/games/${this.game.id}/codex`,
        { kind: isLoc ? "location" : "item", title, text: text || "" });
      await this.openGame(this.game.id);
      this.renderCodex();
    } catch (err) { this.toast("Не вышло: " + err.message, "err"); }
  },

  // ---------- стоп-темы ----------
  openTaboos() {
    $("#taboos-modal").hidden = false;
    this.renderTaboosEditor();
  },

  closeTaboos() { $("#taboos-modal").hidden = true; },

  renderTaboosEditor() {
    const box = $("#taboos-edit");
    box.textContent = "";
    (this.game?.taboos || []).forEach((grp) => {
      box.appendChild(this.tabooGroupEl(grp.title || "", grp.items || []));
    });
    if (!(this.game?.taboos || []).length) {
      const empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "Групп пока нет — добавьте первую.";
      box.appendChild(empty);
    }
  },

  tabooGroupEl(title, items) {
    const wrap = document.createElement("div");
    wrap.className = "taboo-group";
    const name = document.createElement("input");
    name.className = "taboo-title";
    name.value = title;
    name.maxLength = 40;
    name.placeholder = "Название группы";
    const chips = document.createElement("div");
    chips.className = "chips";
    const addChip = (val) => {
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.dataset.val = val;
      chip.textContent = val;
      const x = document.createElement("button");
      x.className = "chip-x";
      x.title = "Убрать";
      x.textContent = "×";
      x.onclick = () => chip.remove();
      chip.appendChild(x);
      chips.appendChild(chip);
    };
    items.forEach(addChip);
    const input = document.createElement("input");
    input.className = "taboo-input";
    input.placeholder = "Добавить тему и нажать Enter";
    input.maxLength = 60;
    input.onkeydown = (ev) => {
      if (ev.key === "Enter" && input.value.trim()) {
        ev.preventDefault();
        addChip(input.value.trim());
        input.value = "";
      }
    };
    wrap.append(name, chips, input);
    return wrap;
  },

  addTabooGroup() {
    $("#taboos-edit").appendChild(this.tabooGroupEl("", []));
  },

  async saveTaboosUI() {
    const taboos = [...$$("#taboos-edit .taboo-group")].map((w) => ({
      title: $(".taboo-title", w).value,
      items: [...$$(".chip", w)].map((c) => c.dataset.val),
    })).filter((g) => g.title.trim() && g.items.length);
    try {
      await api.req("PUT", `/api/games/${this.game.id}/taboos`, { taboos });
      this.toast("Стоп-темы сохранены", "ok");
      await this.openGame(this.game.id);
      this.closeTaboos();
    } catch (e) { this.toast("Не вышло: " + e.message, "err"); }
  },

  // ---------- летопись и тома памяти ----------
  openMemory() {
    $("#memory-prompt").value = this.game?.memory_prompt || "";
    this.renderVolumes();
    $("#memory-modal").hidden = false;
  },

  closeMemory() { $("#memory-modal").hidden = true; },

  renderVolumes() {
    const list = $("#volumes-list");
    list.textContent = "";
    (this.game?.volumes || []).forEach((v) => {
      const row = document.createElement("div");
      row.className = "backup-row";
      const when = document.createElement("span");
      when.className = "when";
      when.textContent = new Date((v.ts || 0) * 1000).toLocaleString("ru-RU");
      const meta = document.createElement("span");
      meta.className = "meta";
      meta.textContent = `ходы ${v.turns?.[0] ?? "?"}–${v.turns?.[1] ?? "?"}` +
        (v.prompt ? ` · «${v.prompt.slice(0, 40)}»` : "");
      row.append(when, meta);
      list.appendChild(row);
    });
    if (!list.children.length) {
      const empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "Томов ещё нет.";
      list.appendChild(empty);
    }
  },

  async saveMemoryPrompt() {
    try {
      await api.req("PUT", `/api/games/${this.game.id}/memory`,
        { memory_prompt: $("#memory-prompt").value });
      this.toast("Указание памяти сохранено", "ok");
      await this.openGame(this.game.id);
    } catch (e) { this.toast("Не вышло: " + e.message, "err"); }
  },

  async createVolume() {
    try {
      await api.req("POST", `/api/games/${this.game.id}/memory/volume`);
      this.toast("Том памяти создан", "ok");
      await this.openGame(this.game.id);
      this.renderVolumes();
    } catch (e) { this.toast("Не вышло: " + e.message, "err"); }
  },

  // Статистика веток в настройках: кто сколько раз ответил, сбои, отказы, среднее время
  _legLine(label, leg, refusals) {
    const row = document.createElement("div");
    row.className = "statline";
    const name = document.createElement("span");
    name.textContent = label;
    const val = document.createElement("b");
    // fmt.plural даёт только форму слова — число ставим сами
    const num = (n, one, few, many) => `${n} ${fmt.plural(n, one, few, many)}`;
    const parts = [num(leg.ok, "ответ", "ответа", "ответов")];
    if (leg.fail) {
      parts.push(num(leg.fail, "сбой", "сбоя", "сбоев") + (refusals && leg.refused ? ` (отказов ${leg.refused})` : ""));
    }
    if (leg.ok && leg.avg) parts.push(`в среднем ${String(leg.avg).replace(".", ",")} с`);
    val.textContent = parts.join(" · ");
    row.append(name, val);
    return row;
  },

  _renderStats(st) {
    const box = $("#stats-list");
    if (!box) return;
    box.textContent = "";
    const since = $("#stats-since");
    if (!st || !st.text || !st.image) {
      if (since) since.textContent = "";
      return;
    }
    const rows = [
      ["Мастер · локальная", st.text.local, false],
      ["Мастер · внешняя", st.text.external, true],
      ["Художник · локальная", st.image.local, false],
      ["Художник · внешняя", st.image.external, true],
    ];
    for (const [label, leg, refusals] of rows) {
      if (leg) box.append(this._legLine(label, leg, refusals));
    }
    const fb = st.fallbacks || {};
    const total = document.createElement("div");
    total.className = "statline";
    const name = document.createElement("span");
    name.textContent = "Выручила запасная";
    const val = document.createElement("b");
    val.textContent = `текст: ${fb.text || 0} · картинки: ${fb.image || 0}`;
    total.append(name, val);
    box.append(total);
    if (since) {
      since.textContent = /^\d{4}-\d{2}-\d{2}$/.test(st.since || "")
        ? `Считается с ${st.since.split("-").reverse().join(".")}` : "";
    }
  },

  async resetStats() {
    try {
      const r = await api.req("POST", "/api/settings/stats/reset");
      this._renderStats(r.stats);
      this.toast("Статистика веток сброшена", "ok");
    } catch (e) { this.toast(e.message, "err"); }
  },

  // Журнал запросов к модели: последний промпт и ответ каждой роли (ведётся только при галочке)
  _llmLogMeta(e) {
    const ru = { local: "локальная", external: "внешняя" };
    const time = new Date(e.ts * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    // длительность по-человечески: до 10 с — сотые, до минуты — десятые, дальше — «N мин M с»,
    // от часа — «N ч M мин» (сырое число печатало «293,223 с» — как триста тысяч секунд);
    // границы считаем по округлённым секундам, иначе 59,96 с превращались в «60 с»
    const s = Math.max(0, Number(e.seconds) || 0);
    const t = Math.round(s);
    let dur;
    if (t < 10) dur = `${String(Math.round(s * 100) / 100).replace(".", ",")} с`;
    else if (t < 60) dur = `${String(Math.round(s * 10) / 10).replace(".", ",")} с`;
    else if (t < 3600) dur = `${Math.floor(t / 60)} мин ${t % 60} с`;
    else dur = `${Math.floor(t / 3600)} ч ${Math.floor((t % 3600) / 60)} мин`;
    const parts = [time, ru[e.provider] || "не ответила", dur, e.ok ? "ответ получен" : "сбой"];
    if (e.calls > 1) parts.push(`вызовов ${e.calls}, сбоев ${e.fail}`);
    return parts.join(" · ");
  },

  _renderLlmLog(r) {
    const box = $("#llmlog-list");
    const out = $("#llmlog-out");
    const view = $("#llmlog-view");
    if (!box) return;
    box.textContent = "";
    if (view) { view.hidden = true; view.textContent = ""; }
    const entries = (r && r.entries) || [];
    if (out) {
      out.textContent = !r || !r.on ? "журнал выключен — поставьте галочку и снова нажмите «Показать журнал»"
        : (entries.length ? `ролей в журнале: ${entries.length} — выберите строку` : "записей ещё нет — сделайте ход");
      out.className = "diag-out";
    }
    for (const e of entries) {
      const row = document.createElement("button");
      row.className = "llmlog-row";
      row.dataset.onclick = "llmLogShow";
      row.dataset.arg = String(e.id);
      row.textContent = `${e.title} · ${this._llmLogMeta(e)}`;
      box.append(row);
    }
  },

  async llmLogRefresh() {
    const box = $("#set-llm-log");
    try {
      // галочка применяется сразу — не нужно жать «Сохранить», чтобы увидеть журнал
      const want = !!(box && box.checked);
      if (box && this._settings && want !== !!this._settings.llm_log) {
        await api.req("PUT", "/api/settings/flags", { llm_log: want });
        this._settings.llm_log = want;
      }
      this._renderLlmLog(await api.req("GET", "/api/llm/log"));
    } catch (e) {
      const out = $("#llmlog-out");
      if (out) { out.textContent = e.message; out.className = "diag-out err"; }
    }
  },

  _llmLogText(e) {
    const prompt = (e.messages || []).map((m) => `[${m.role}]\n${m.content}`).join("\n\n");
    const note = e.truncated ? "\n(слишком длинный промпт или ответ обрезан)" : "";
    const failed = e.ok ? "" : `сбой: ${e.error}\n`;
    const model = e.model ? `модель: ${e.model}\n` : "";
    return `${e.title} · ${this._llmLogMeta(e)}\n${model}${failed}\n——— промпт ———\n${prompt}${note}\n\n——— ответ ———\n${e.answer || "(пусто)"}`;
  },

  async llmLogShow(id) {
    const view = $("#llmlog-view");
    try {
      const e = await api.req("GET", `/api/llm/log/${id}`);
      if (!view) return;
      view.textContent = this._llmLogText(e);
      view.hidden = false;
    } catch (err) {
      this.toast(err.message, "err");
      this.llmLogRefresh();   // запись вытеснена или журнал очищен — список устарел
    }
  },

  async llmLogClear() {
    try {
      await api.req("DELETE", "/api/llm/log");
      this._renderLlmLog({ on: !!(this._settings && this._settings.llm_log), entries: [] });
      this.toast("Журнал запросов очищен", "ok");
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ---------- настройки ----------
  async openSettings() {
    const m = $("#settings-modal");
    m.hidden = false;
    ["server", "llm", "sd"].forEach((k) => { const o = $("#diag-" + k); o.textContent = ""; o.className = "diag-out"; });
    this._renderEngineCaps();
    this._renderModelsInfo();
    this.fillEngineModels();
    $("#prov-out").textContent = ""; $("#prov-out").className = "diag-out";
    $("#imgprov-out").textContent = ""; $("#imgprov-out").className = "diag-out";
    $("#diag-preview").hidden = true;
    let s;
    try { s = await api.req("GET", "/api/settings"); }
    catch (e) { this.toast(e.message, "err"); s = {}; }
    this._settings = s;   // applyProvider сверяется: настроена ли внешняя ветка ранее
    // мастер (текст)
    const prov = ["local", "external", "hybrid"].includes(s.llm_provider) ? s.llm_provider : "local";
    this._setRadio("prov", prov);
    this.provSwitch("text:" + prov, true);
    $("#set-ext-kind").value = ["openai", "openrouter"].includes(s.external_kind) ? s.external_kind : "openai";
    this._extPlaceholders("text");
    $("#set-base-url").value = s.external_base_url || "";
    $("#set-model").value = s.external_model || "";
    $("#set-api-key").value = "";
    $("#set-api-key").type = "password";
    $("#set-text-primary").value = s.hybrid_text_primary || "external";
    $("#set-refusal").checked = !!s.external_refusal_fallback;
    $("#prov-out").textContent = s.has_api_key ? "ключ уже задан в окружении сервера" : "";
    // расход внешней ветки: цены, дневной лимит и сколько уже потрачено
    $("#set-price-in").value = s.external_price_in || "";
    $("#set-price-out").value = s.external_price_out || "";
    $("#set-daily-limit").value = s.external_daily_limit || "";
    this._renderUsage(s.usage);
    this._renderStats(s.stats);
    $("#set-llm-log").checked = !!s.llm_log;
    if (s.llm_log) this.llmLogRefresh();
    else this._renderLlmLog({ on: false, entries: [] });
    // художник (режим)
    const imgProv = ["local", "external", "hybrid"].includes(s.image_provider) ? s.image_provider : "local";
    this._setRadio("imgprov", imgProv);
    this.provSwitch("image:" + imgProv, true);
    $("#set-img-ext-kind").value = ["openai", "openrouter"].includes(s.image_ext_kind) ? s.image_ext_kind : "openai";
    this._extPlaceholders("image");
    $("#set-img-base-url").value = s.image_ext_base_url || "";
    $("#set-img-model").value = s.image_ext_model || "";
    $("#set-img-size").value = s.image_ext_size || "1024x1024";
    $("#set-img-key").value = "";
    $("#set-img-key").type = "password";
    $("#set-img-primary").value = s.hybrid_image_primary || "external";
    $("#imgprov-out").textContent = s.has_image_key ? "ключ уже задан в окружении сервера" : "";
    $("#set-img-price").value = s.image_ext_price || "";
    // художник (локальная модель)
    const styleSel = $("#set-image-style");
    styleSel.value = [...styleSel.options].some((o) => o.value === s.image_style) ? s.image_style : "zimage";
    const sizeVal = `${s.image_width}x${s.image_height}`;
    const sizeSel = $("#set-image-size");
    sizeSel.value = [...sizeSel.options].some((o) => o.value === sizeVal) ? sizeVal : "1024x1024";
    $("#set-npc").checked = !!s.auto_npc_portraits;
    $("#set-temp").value = s.llm_temperature ?? 0.85;
    $("#set-autoscroll").checked = this.autoScroll;
    nextFrame(() => $(".modal-head .icon-btn", m).focus());
  },
  closeSettings() { $("#settings-modal").hidden = true; },

  _setRadio(name, val) {
    $$(`input[name=${name}]`).forEach((r) => { r.checked = r.value === val; });
  },

  // вернуть радио режимов к фактическому состоянию сервера
  _syncProv(s) {
    const prov = ["local", "external", "hybrid"].includes(s.llm_provider) ? s.llm_provider : "local";
    const img = ["local", "external", "hybrid"].includes(s.image_provider) ? s.image_provider : "local";
    this._setRadio("prov", prov); this.provSwitch("text:" + prov, true);
    this._setRadio("imgprov", img); this.provSwitch("image:" + img, true);
  },

  // arg: "text:local|external|hybrid" | "image:..."
  provSwitch(arg, silent) {
    const [kind, prov] = String(arg || "").split(":");
    const ext = prov === "external" || prov === "hybrid";
    if (kind === "image") {
      $("#img-external").hidden = !ext;
      $("#img-hybrid").hidden = prov !== "hybrid";
    } else {
      $("#prov-external").hidden = !ext;
      $("#prov-text-hybrid").hidden = prov !== "hybrid";
    }
    if (!silent && prov === "external") {
      const field = kind === "image" ? $("#set-img-base-url") : $("#set-base-url");
      if (!field.value) field.focus();
    }
  },

  // плейсхолдеры и подсказки полей внешней ветки под выбранный сервис
  _extPlaceholders(kind) {
    const img = kind === "image";
    const sel = $(img ? "#set-img-ext-kind" : "#set-ext-kind");
    const isOr = sel?.value === "openrouter";
    const base = $(img ? "#set-img-base-url" : "#set-base-url");
    const model = $(img ? "#set-img-model" : "#set-model");
    if (!base || !model) return;
    base.placeholder = isOr ? "https://openrouter.ai/api/v1" : "Base URL, напр. https://api.openai.com/v1";
    model.placeholder = isOr
      ? (img ? "Модель, напр. google/gemini-2.5-flash-image" : "Модель, напр. qwen/qwen3-30b-instruct")
      : (img ? "Модель, напр. gpt-image-1 или dall-e-3" : "Модель, напр. gpt-4o-mini");
  },

  // arg: "text" | "image" — переключение сервиса внешней ветки (openai | openrouter)
  extKindSwitch(arg) {
    const kind = arg === "image" ? "image" : "text";
    this._extPlaceholders(kind);
    const base = $(kind === "image" ? "#set-img-base-url" : "#set-base-url");
    const sel = $(kind === "image" ? "#set-img-ext-kind" : "#set-ext-kind");
    if (!base || !sel) return;
    const v = base.value.trim();
    if (sel.value === "openrouter" && (!v || /api\.openai\.com|127\.0\.0\.1|localhost/.test(v))) {
      base.value = "https://openrouter.ai/api/v1";
    }
  },

  // arg: "text" | "image" — подгрузить каталог моделей сервиса в выпадающий список
  async loadExtModels(arg) {
    const kind = arg === "image" ? "image" : "text";
    const dl = $(kind === "image" ? "#dl-img-models" : "#dl-text-models");
    const btn = [...$$("#settings-modal .ext-kind-row button")]
      .find((b) => b.dataset.arg === kind);
    if (btn) btn.disabled = true;
    try {
      const r = await api.req("GET", `/api/external/models?kind=${kind}`);
      if (dl) {
        dl.innerHTML = "";
        for (const m of (r.models || []).slice(0, 300)) {
          const o = document.createElement("option");
          o.value = m.id;
          if (m.name && m.name !== m.id) o.label = m.name;
          dl.appendChild(o);
        }
      }
      this.toast(`загружено моделей: ${(r.models || []).length}`, "ok");
    } catch (e) {
      this.toast(e.message, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  },

  // arg: "text" | "image" — применить режим соответствующего движка
  async applyProvider(arg) {
    const kind = arg === "image" ? "image" : "text";
    const out = kind === "image" ? $("#imgprov-out") : $("#prov-out");
    const radioName = kind === "image" ? "imgprov" : "prov";
    const prov = $(`input[name=${radioName}]:checked`)?.value || "local";
    const body = { provider: prov };
    // id полей: у мастера ключ — set-api-key, у художника — set-img-key
    const getField = (id) => $(
      kind === "image" ? "#set-img-" + id : (id === "key" ? "#set-api-key" : "#set-" + id));

    if (prov === "external" || prov === "hybrid") {
      body.base_url = getField("base-url").value.trim();
      body.model = getField("model").value.trim();
      const kindSel = $(kind === "image" ? "#set-img-ext-kind" : "#set-ext-kind");
      body.ext_kind = kindSel?.value || "openai";
      const key = getField("key").value.trim();
      if (key) body.api_key = key;
      // для hybrid поля могут остаться пустыми, если внешняя ветка настроена ранее
      const previously = kind === "image"
        ? (this._settings?.image_ext_base_url && this._settings?.image_ext_model)
        : (this._settings?.external_base_url && this._settings?.external_model);
      if ((!body.base_url || !body.model) && !previously) {
        out.textContent = "укажите Base URL и модель"; out.className = "diag-out err";
        getField("base-url").focus();
        return;
      }
      if (prov === "hybrid") {
        body.hybrid_primary = $(kind === "image" ? "#set-img-primary" : "#set-text-primary").value;
      }
      if (kind === "image") {
        body.size = getField("size").value.trim() || "1024x1024";
        if (!/^\d{2,4}x\d{2,4}$/.test(body.size)) {
          out.textContent = "размер — в формате ШxВ, например 1024x1024"; out.className = "diag-out err";
          getField("size").focus();
          return;
        }
      }
    }

    out.textContent = "проверяю…"; out.className = "diag-out";
    const btn = [...$$("#settings-modal .btn-row button.primary")]
      .find((b) => b.dataset.arg === kind);
    if (btn) btn.disabled = true;
    let r = null;
    try {
      r = await api.req("PUT", kind === "image" ? "/api/settings/image" : "/api/settings/llm", body);
    } catch (e) {
      out.textContent = e.message; out.className = "diag-out err";
      // сервер сохранил прежний режим — возвращаем радио к реальности
      const s = await api.req("GET", "/api/settings").catch(() => null);
      if (s) { this._settings = s; this._syncProv(s); }
    }
    if (btn) btn.disabled = false;
    if (!r) return;
    // синхронизируем переключатели с реальным состоянием сервера
    const s = await api.req("GET", "/api/settings").catch(() => null);
    if (s) { this._settings = s; this._syncProv(s); }
    const ru = { local: "локально", external: "внешний API", hybrid: "смешанный" };
    if (r.applied) {
      let text = ru[r.provider] || r.provider;
      if (r.provider === "hybrid" && (r.chain || []).length === 2) {
        const names = { local: "локальная", external: "внешняя" };
        text += `: сначала ${names[r.chain[0]] || r.chain[0]}, запас — ${names[r.chain[1]] || r.chain[1]}`;
      }
      if (r.engine) text += ` (${r.engine})`;
      if (r.capped) text += " — дневной лимит внешнего API исчерпан, до завтра работает локальная";
      out.textContent = text;
      out.className = "diag-out ok";
      this._renderUsage(s?.usage);
      getField("key").value = "";
    } else {
      out.textContent = "не переключено: " + (r.error || "нет ответа") + " — прежний режим сохранён";
      out.className = "diag-out err";
    }
  },

  async diag(kind) {
    const out = $("#diag-" + kind);
    const prev = $("#diag-preview");
    out.className = "diag-out";
    const set = (ok, text) => { out.textContent = text; out.className = "diag-out " + (ok ? "ok" : "err"); };
    const ru = (p) => p === "local" ? "локальная" : (p === "external" ? "внешняя" : "неизвестно");
    if (kind === "server") {
      out.textContent = "проверяю…";
      try {
        const r = await api.req("GET", "/api/status");
        if (r.ok) set(true, `KoboldCpp (движок) на связи`);
        else set(false, r.error || "нет связи — запущен ли start_game.bat?");
      } catch (e) { set(false, e.message); }
    } else if (kind === "llm") {
      out.textContent = "генерирую пробный ответ…";
      try {
        const r = await api.req("POST", "/api/diag/llm");
        if (r.ok) set(true, `«${r.reply}» · ответила ${ru(r.answered_by)} · ${String(r.seconds).replace(".", ",")} с`);
        else set(false, r.error || "нет ответа");
      } catch (e) { set(false, e.message); }
    } else if (kind === "sd") {
      out.textContent = "проверяю ветки художника…";
      prev.hidden = true;
      try {
        const r = await api.req("POST", "/api/diag/sd");
        const legs = (r.legs || []).map((l) => l.ok
          ? `${ru(l.provider)}: ok${l.note ? " (" + l.note + ")" : ""}`
          : `${ru(l.provider)}: ${l.error || "сбой"}`);
        set(r.ok, legs.join(" · ") + ` · ${String(r.seconds).replace(".", ",")} с`);
        if (r.preview) { prev.src = r.preview; prev.hidden = false; }
      } catch (e) { set(false, e.message); }
    }
  },

  // Расход внешней ветки за день — одной строкой в настройках. Цена показывается,
  // только если задана хотя бы одна: без цен счёт идёт в токенах и картинках.
  _renderUsage(u) {
    const out = $("#usage-line");
    if (!out) return;
    if (!u || !u.text || !u.image) { out.textContent = ""; out.className = "diag-out"; return; }
    const n = (x) => Number(x || 0).toLocaleString("ru-RU");
    const money = (x) => {
      const v = Number(x || 0);
      return (v < 0.01 ? v.toFixed(6) : v.toFixed(4)).replace(/\.?0+$/, "").replace(".", ",");
    };
    const p = u.prices || {};
    const priced = !!(p.in || p.out || p.image);
    let text = `Сегодня через внешний API: ${n(u.text.in)} входных и ${n(u.text.out)} выходных токенов,`
      + ` ${n(u.image.n)} ${fmt.plural(u.image.n, "картинка", "картинки", "картинок")}`;
    if (priced) text += ` — около ${money(u.cost)}`;
    if (u.limit > 0) text += ` из дневного лимита ${money(u.limit)}`;
    if (u.capped) text += ". Лимит исчерпан: до завтра работает локальная модель";
    out.textContent = text;
    out.className = "diag-out" + (u.capped ? " err" : "");
  },

  // число из поля настроек: запятая считается десятичным разделителем, пустое и
  // мусор — 0 (для цен и лимита 0 означает «не задано / без лимита»)
  _num(value) {
    const x = parseFloat(String(value ?? "").trim().replace(",", "."));
    return Number.isFinite(x) && x >= 0 ? x : 0;
  },

  async saveSettings() {
    const [w, h] = $("#set-image-size").value.split("x").map(Number);
    // выбор режима провайдера применяется отдельной кнопкой — предупредим, если его забудут
    const pending = [];
    const prov = $("input[name=prov]:checked")?.value;
    const imgProv = $("input[name=imgprov]:checked")?.value;
    if (prov && this._settings && prov !== this._settings.llm_provider) pending.push("мастера");
    if (imgProv && this._settings && imgProv !== this._settings.image_provider) pending.push("художника");
    try {
      await api.req("PUT", "/api/settings", {
        image_style: $("#set-image-style").value, image_width: w, image_height: h,
        llm_temperature: parseFloat($("#set-temp").value) || 0.85,
        external_price_in: this._num($("#set-price-in").value),
        external_price_out: this._num($("#set-price-out").value),
        image_ext_price: this._num($("#set-img-price").value),
        external_daily_limit: this._num($("#set-daily-limit").value),
      });
      await api.req("PUT", "/api/settings/flags", { auto_npc_portraits: $("#set-npc").checked,
        external_refusal_fallback: $("#set-refusal").checked, llm_log: $("#set-llm-log").checked });
      this.autoScroll = $("#set-autoscroll").checked;
      LS.set("sf_autoscroll", this.autoScroll ? "1" : "0");
      this.toast(pending.length
        ? `Сохранено; режим ${pending.join(" и ")} не применён — кнопка «Применить и проверить»`
        : "Настройки сохранены", pending.length ? "info" : "ok");
      this.closeSettings();
    } catch (e) { this.toast(e.message, "err"); }
  },

  resetBrowserSettings() {
    const ok = this.dialog({ title: "Сбросить настройки браузера?", text: "Озвучка, авто-арт и прокрутка вернутся к значениям по умолчанию. Мультиплеер-входы, тема и разметка не трогаются.", ok: "Сбросить", danger: true });
    return ok.then((yes) => {
      if (!yes) return;
      // сохраняем не-настройки: секреты мультиплеера (иначе хост запирается из
      // партии), тему, последнюю партию и тумблеры разметки
      try {
        const keep = {};
        for (let i = 0; i < localStorage.length; i++) {
          const k = localStorage.key(i);
          if (k && (k.startsWith("sf_mp_") || k === "sf_theme" || k === "sf_last_game" || k.startsWith("mk_"))) {
            keep[k] = localStorage.getItem(k);
          }
        }
        localStorage.clear();
        for (const [k, v] of Object.entries(keep)) localStorage.setItem(k, v);
      } catch (err) { /* заблокированное хранилище — сбрасываем только в памяти */ }
      this.autoImage = false; this.tts = false; this.autoScroll = true;
      this.renderTTS();
      $("#auto-image").checked = false;
      $("#set-autoscroll").checked = true;
      this.toast("Настройки браузера сброшены", "ok");
    });
  },
};
// экран кампании — отдельный объект в campaign.js (загружен раньше): приобщаем к ui
Object.assign(ui, paceScreen);
Object.assign(ui, journalScreen);
Object.assign(ui, realmScreen);
Object.assign(ui, worldScreen);
Object.assign(ui, atlasScreen);
Object.assign(ui, fatesScreen);
Object.assign(ui, immersionScreen);
Object.assign(ui, teamScreen);
Object.assign(ui, workshopScreen);
Object.assign(ui, campaignScreen);

// ================= делегирование событий =================
function argOf(el) {
  const a = el.dataset.arg;
  return a === undefined || a === "" ? undefined : a;
}
// Цель события — не всегда элемент (фокус на body/window, синтетические события):
// closest() есть только у Element, иначе было Uncaught TypeError.
function closestTo(target, selector) {
  return target && typeof target.closest === "function" ? target.closest(selector) : null;
}
document.addEventListener("click", (e) => {
  const el = closestTo(e.target, "[data-onclick]");
  if (!el || el.disabled) return;
  const fn = ui[el.dataset.onclick];
  if (typeof fn !== "function") { console.warn("нет обработчика", el.dataset.onclick); return; }
  if (el.tagName === "BUTTON" || el.getAttribute("role") === "button") e.preventDefault();
  fn.call(ui, argOf(el), e);
});
document.addEventListener("change", (e) => {
  const el = closestTo(e.target, "[data-onchange]");
  if (!el) return;
  const fn = ui[el.dataset.onchange];
  if (typeof fn !== "function") return;
  const a = argOf(el);
  fn.call(ui, a === undefined ? (el.type === "checkbox" ? el.checked : el.value) : a);
});
document.addEventListener("keydown", (e) => {
  const el = closestTo(e.target, "[role=button][tabindex]");
  if (el && (e.key === "Enter" || e.key === " ")) {
    const act = el.dataset.onclick;
    if (act && typeof ui[act] === "function") { e.preventDefault(); ui[act].call(ui, argOf(el), e); }
  }
});
$("#lore-form").addEventListener("submit", (e) => { e.preventDefault(); if (ui.game) ui.saveLore(); });

// поле ввода: Enter — отправить, Shift+Enter — перенос; автоподбор высоты
const actionBox = $("#action");
function fitAction() {
  actionBox.style.height = "auto";
  actionBox.style.height = Math.min(180, actionBox.scrollHeight + 2) + "px";
}
actionBox.addEventListener("input", fitAction);
actionBox.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); ui.sendAction(); }
});

// поле ввода внутри визуальной новеллы
const vnActionBox = $("#vn-action");
function fitVnAction() {
  vnActionBox.style.height = "auto";
  vnActionBox.style.height = Math.min(120, vnActionBox.scrollHeight + 2) + "px";
}
vnActionBox.addEventListener("input", fitVnAction);
vnActionBox.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); ui.vnSend(); }
});
// стрелки влево и вправо листают ходы в новелле — пока фокус не в поле ввода и над новеллой нет другого слоя
document.addEventListener("keydown", (e) => {
  if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
  if ($("#vn-overlay").hidden) return;
  if (/INPUT|TEXTAREA|SELECT/.test((e.target && e.target.tagName) || "")) return;
  if (!$("#dialog").hidden || !$("#lightbox").hidden) return;
  e.preventDefault();
  if (e.key === "ArrowLeft") ui.vnPrev(); else ui.vnNext();
});

// заметка мастеру: Enter/Ctrl+S — сохранить, Esc — закрыть
const noteBox = $("#authors-note");
const commitNote = () => ui.game && ui.saveNote(noteBox.value);
noteBox.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey || ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s")) { e.preventDefault(); commitNote(); }
  if (e.key === "Escape") { e.preventDefault(); commitNote(); $("#note-edit").hidden = true; $("#action").focus(); }
});
noteBox.addEventListener("blur", () => { if (ui.game && noteBox.value.trim() !== (ui.game.authors_note || "").trim()) commitNote(); });

// пометка «ваш ход» в мультиплеере живёт, пока вкладка в фоне: ушёл — поставить и предупредить, вернулся — снять
document.addEventListener("visibilitychange", () => ui.mpVisibility());

// показать/скрыть API-ключ
$("#btn-key-eye").addEventListener("click", () => {
  const k = $("#set-api-key");
  k.type = k.type === "password" ? "text" : "password";
});
$("#btn-img-key-eye").addEventListener("click", () => {
  const k = $("#set-img-key");
  k.type = k.type === "password" ? "text" : "password";
});

// Esc закрывает верхний слой
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape") return;
  // открыт диалог подтверждения/ввода — Esc принадлежит ему, подлежащий слой не трогаем
  if (!$("#dialog").hidden) return;
  if (!$("#lightbox").hidden) { ui.closeLightbox(); return; }
  if (!$("#book-modal").hidden) { ui.closeExportBook(); return; }
  if (!$("#book-layer").hidden) { ui.closeBook(); return; }
  if (!$("#vn-overlay").hidden) { ui.closeVN(); return; }
  if (!$("#settings-modal").hidden) { ui.closeSettings(); return; }
  if (!$("#achv-modal").hidden) { ui.closeAchv(); return; }
  if (!$("#comp-modal").hidden) { ui.closeComp(); return; }
  if (!$("#camp-modal").hidden) { ui.closeCampModal(); return; }
});

// клики по именам НПС в тексте — показать карточку знания (тот же путь, что и в «Героях истории»)
$("#chat").addEventListener("click", (e) => {
  const s = e.target.closest(".npc");
  if (!s || !s.dataset.lore || !ui.game || ui.busy) return;
  ui.showLore(s.dataset.lore);
});

renderStaticIcons();
$(".logo").innerHTML = ic("scroll", 58);

// При загрузке: ссылка-приглашение ведёт на экран входа; иначе возвращаемся
// в последнюю открытую партию (F5 не выбрасывает в меню); иначе — меню.
(async () => {
  const m = location.pathname.match(/^\/join\/([\w-]+)\/?$/);
  if (m) {
    history.replaceState(null, "", "/");   // F5 у гостя — не зацикливать вход
    await ui.showJoin(m[1]);
    return;
  }
  const lastId = LS.get("sf_last_game", null);
  if (lastId) {
    try {
      await api.req("GET", `/api/games/${lastId}`);   // существует ли ещё
      await ui.openGame(lastId);
      return;
    } catch (e) {
      LS.del("sf_last_game");                          // партии больше нет — забыть
    }
  }
  ui.showMenu();
})();
