// Экран кампании — книга мира (сцена 5): вкладка «Кампании» в лобби и сам экран мира.
//
// Здесь только то, что видно на экране мира: партии со статусами, летопись мира, наследие героев
// и канон (знания и кодекс). Правки уходят домену app/campaign.py и возвращаются
// нормализованными — экран рисует ответ сервера, а не то, что ввёл игрок.
//
// Объект приобщается к ui строкой Object.assign(ui, campaignScreen) в app.js, поэтому внутри
// методов this — это ui (this.esc, this.toast, this.show, this.dialog, this.openGame), а
// обработчики идут через общее делегирование data-onclick. Файл загружается ДО app.js.
"use strict";

const campaignScreen = {
  camp: null,           // книга мира с последнего чтения: {campaign, parties, missing}
  _campTab: "lore",     // вкладка канона: lore | codex
  _campModal: null,     // открытая модалка: {kind: world|legacy|lore|codex, index, id}

  async openCampaign(id) {
    let data;
    try { data = await api.req("GET", `/api/campaigns/${id}`); }
    catch (e) {
      this.toast(e.message, "err");
      // мир пропал, а карточка в лобби ещё висит — перечитываем список
      if (!this.game) await this.renderGameList();
      return;
    }
    // уходим из партии как в меню: опросы остановлены, F5 из книги мира показывает меню
    this._mpStop(); this._engineStop(); this._imgqStop();
    this.game = null;
    LS.del("sf_last_game");
    this.camp = data;
    this.renderCampaign();
    this.show("campaign");
  },

  // лобби, вкладка «Кампании»: карточки миров вместо карточек партий
  async renderCampaignList() {
    const box = $("#game-list");
    let list;
    try { list = (await api.req("GET", "/api/campaigns")).campaigns || []; }
    catch (e) { box.innerHTML = ""; this.toast(e.message, "err"); return; }
    if (!list.length) {
      box.innerHTML = '<div class="empty-note">Кампаний пока нет — включите «Это кампания» в мастере новой партии или нажмите «Начать кампанию» в меню партии.</div>';
      return;
    }
    box.innerHTML = list.map((c) => {
      const meta = MODE_META[c.mode] || MODE_META.classic;
      const heroes = (c.heroes || []).length;
      // карточка узкая: бейдж режима и счётчики — каждый на своей строке, иначе текст мнётся в остаток ширины
      return `<div class="game-card" role="button" tabindex="0" data-spine="${this.esc(c.mode || "classic")}" data-onclick="openCampaign" data-arg="${this.esc(c.id)}" aria-label="Открыть мир: ${this.esc(c.title)}">
        <div class="t">${this.esc(c.title)}</div>
        <div class="m">${ic("book", 14)}<span class="badge">${meta.name}</span></div>
        <div class="m">${c.games} ${fmt.plural(c.games, "партия", "партии", "партий")} · ${c.chronicle} ${fmt.plural(c.chronicle, "итог", "итога", "итогов")} · ${heroes} ${fmt.plural(heroes, "герой", "героя", "героев")}</div>
        <div class="m">знания ${c.lore} · кодекс ${c.codex}</div>
        <div class="m">${ic("clock", 13)}${fmt.date(c.updated_at)}</div>
      </div>`;
    }).join("");
  },

  async newCampaignGame() {
    const id = this.camp?.campaign?.id;
    if (!id) return;
    let game;
    try { game = await api.req("POST", `/api/campaigns/${id}/games`, {}); }
    catch (e) { this.toast(e.message, "err"); return; }
    LS.set("sf_last_game", game.id);   // F5 во время создания героя вернёт сюда
    this.pendingGameId = game.id;
    this.pendingGameIsNew = true;
    this.openCharScreen(game);
  },

  openCampaignParty(id) {
    this.openGame(id);
  },

  // карточка мира кампании: тот же формат, что у партии, + кодекс; без летописи и наследия —
  // между машинами переносится мир, а не его история
  exportCampaignCard() {
    const id = this.camp && this.camp.campaign && this.camp.campaign.id;
    if (id) window.open(`/api/campaigns/${id}/export/card`, "_blank");
  },

  // границы: удаление книги мира не трогает партии — каждая остаётся самостоятельной
  async delCampaign() {
    const data = this.camp;
    const c = data && data.campaign;
    if (!c) return;
    const n = (data.parties || []).length;
    const ok = await this.dialog({
      title: "Удалить кампанию?", ok: "Удалить", danger: true,
      text: `Кампания «${c.title}» будет удалена: летопись мира, наследие героев и канон.`
        + (n ? ` Партии мира (${n}) останутся — каждая станет самостоятельной, со своими знаниями и кодексом.` : ""),
    });
    if (!ok) return;
    try {
      const r = await api.req("DELETE", `/api/campaigns/${c.id}`);
      this.camp = null;
      this.toast(`Кампания «${r.title || c.title}» удалена` + (r.detached ? ` — её партии (${r.detached}) остались самостоятельными` : ""), "ok");
      await this.showMenu();
    } catch (e) { this.toast(e.message, "err"); }
  },

  // ---------- разметка экрана ----------
  renderCampaign() {
    const data = this.camp;
    if (!data) return;
    const c = data.campaign;
    $("#camp-title").textContent = c.title || "Мир кампании";
    const desc = (c.setting && c.setting.description) || "";
    $("#camp-desc").textContent = desc;
    $("#camp-desc").hidden = !desc;
    $("#camp-games").innerHTML = this._campParties(data);
    $("#camp-chronicle").innerHTML = this._campChronicle(c.chronicle || []);
    $("#camp-legacy").innerHTML = this._campLegacy(c.legacy || []);
    this.renderCampCanon();
  },

  _campParties(data) {
    const rows = [];
    for (const g of data.parties || []) {
      rows.push(`<div class="camp-row" role="button" tabindex="0" data-onclick="openCampaignParty" data-arg="${this.esc(g.id)}">
        <div class="camp-main"><b>${this.esc(g.title)}</b>
          <span class="camp-sub">${g.hero ? "Герой: " + this.esc(g.hero) : "<em>герой не создан</em>"} · ${g.messages} ${fmt.plural(g.messages, "ход", "хода", "ходов")} · ${fmt.date(g.updated_at)}</span></div>
        ${g.status === "finished" ? '<span class="badge fin">завершена</span>' : '<span class="badge">в игре</span>'}
      </div>`);
    }
    for (const m of data.missing || []) {
      rows.push(`<div class="camp-row">
        <div class="camp-main"><b>${this.esc(m.title)}</b>
          <span class="camp-sub">файл партии пропал — её итог и наследие остались в книге мира</span></div>
        <span class="badge">пропала</span>
      </div>`);
    }
    return rows.length ? rows.join("") : '<div class="camp-empty">Партий в этом мире пока нет.</div>';
  },

  _campChronicle(rows) {
    if (!rows.length) return '<div class="camp-empty">Итогов пока нет — запись появляется, когда партия завершается.</div>';
    return rows.slice().reverse().map((e) => `<div class="camp-row">
      <div class="camp-main"><b>${this.esc(e.title)}${e.source === "fallback" ? '<span class="badge">записан кратко — поправьте</span>' : e.source === "cut" ? '<span class="badge">не договорён — поправьте</span>' : ""}</b>
        <div class="camp-text">${this.esc(e.text)}</div>
        <span class="camp-sub">${this.esc(fmt.date(e.ts))}</span></div>
      <div class="camp-btns"><button type="button" class="mini" data-onclick="editCampChronicle" data-arg="${this.esc(e.game_id)}">Править</button>
        <button type="button" class="mini danger" data-onclick="delCampChronicle" data-arg="${this.esc(e.game_id)}">Удалить</button></div>
    </div>`).join("");
  },

  _campLegacy(rows) {
    if (!rows.length) return '<div class="camp-empty">Герои попадают сюда, когда их партия завершается.</div>';
    return rows.slice().reverse().map((h) => `<div class="camp-row has-glyph">
      <div class="camp-glyph">${this.esc(String(h.name || "?").slice(0, 1).toUpperCase())}</div>
      <div class="camp-main"><b>${this.esc(h.name)}</b>
        <span class="camp-sub">${this.esc([h.race, h.class].filter(Boolean).join(", "))}${h.level ? " · " + h.level + " ур." : ""} — ${this.esc(h.fate)}</span>
        ${(h.companions || []).length ? `<span class="camp-sub">Спутники: ${this.esc(h.companions.join(", "))}</span>` : ""}</div>
      <div class="camp-btns"><button type="button" class="mini" data-onclick="editCampLegacy" data-arg="${this.esc(h.game_id)}">Править</button>
        <button type="button" class="mini danger" data-onclick="delCampLegacy" data-arg="${this.esc(h.game_id)}">Удалить</button></div>
    </div>`).join("");
  },

  setCampTab(tab) {
    this._campTab = tab === "codex" ? "codex" : "lore";
    this.renderCampCanon();
  },

  renderCampCanon() {
    const c = (this.camp && this.camp.campaign) || {};
    const tab = this._campTab;
    const lore = c.lore || [], codex = c.codex || [];
    const btn = (key, label, n) => `<button type="button" class="mini${key === tab ? " active" : ""}" data-onclick="setCampTab" data-arg="${key}">${label} (${n})</button>`;
    $("#camp-canon-tabs").innerHTML = btn("lore", "Знания", lore.length) + btn("codex", "Кодекс", codex.length);
    $("#camp-add").innerHTML = ic("plus", 14) + (tab === "codex" ? "Добавить запись кодекса" : "Добавить знание");
    $("#camp-canon").innerHTML = tab === "codex" ? this._campCodex(codex) : this._campLore(lore);
  },

  _campLore(lore) {
    if (!lore.length) return '<div class="camp-empty">Знаний мира пока нет: они приходят из завершённых партий, либо добавьте сами.</div>';
    return lore.map((e, i) => `<div class="camp-row${e.enabled ? "" : " off"}">
      <div class="camp-main"><b>${this.esc(e.title)}${e.pinned ? `<span class="pinmark" title="Всегда в контексте">${ic("pin", 11)}</span>` : ""}</b>
        ${(e.keywords || []).length ? `<span class="camp-sub">${this.esc(e.keywords.join(", "))}</span>` : ""}
        <div class="camp-text">${this.esc(e.content)}</div></div>
      <div class="camp-btns">
        <button type="button" class="mini" title="${e.pinned ? "Убрать из постоянного контекста" : "Держать всегда в контексте"}" aria-label="${e.pinned ? "Открепить запись" : "Прикрепить запись к контексту"}" aria-pressed="${e.pinned ? "true" : "false"}" data-onclick="pinCanonLore" data-arg="${i}">${ic("pin", 14)}</button>
        <button type="button" class="mini" title="${e.enabled ? "Выключить" : "Включить"}" aria-label="${e.enabled ? "Выключить запись" : "Включить запись"}" aria-pressed="${e.enabled ? "true" : "false"}" data-onclick="toggleCanonLore" data-arg="${i}">${ic(e.enabled ? "eye" : "eyeOff", 14)}</button>
        <button type="button" class="mini" data-onclick="editCanonLore" data-arg="${i}">Править</button>
        <button type="button" class="mini danger" data-onclick="delCanonLore" data-arg="${i}">Удалить</button>
      </div>
    </div>`).join("");
  },

  _campCodex(codex) {
    if (!codex.length) return '<div class="camp-empty">Кодекс мира пока пуст — записи приходят из завершённых партий.</div>';
    const kinds = { location: "Локация", item: "Предмет", npc: "НПС" };
    return codex.map((e, i) => `<div class="camp-row has-glyph">
      <div class="camp-glyph">${this.esc(String(e.title || "?").slice(0, 1).toUpperCase())}</div>
      <div class="camp-main"><b>${this.esc(e.title)}</b>
        <span class="camp-sub">${kinds[e.kind] || ""}</span>
        <div class="camp-text">${this.esc(e.text)}</div></div>
      <div class="camp-btns"><button type="button" class="mini" data-onclick="editCanonCodex" data-arg="${i}">Править</button>
        <button type="button" class="mini danger" data-onclick="delCanonCodex" data-arg="${i}">Удалить</button></div>
    </div>`).join("");
  },

  // ---------- канон: знания и кодекс ----------
  // весь список уходит на сервер и возвращается нормализованным — экран хранит ответ
  async _putCanon(kind, rows) {
    const res = await api.req("PUT", `/api/campaigns/${this.camp.campaign.id}/${kind}`, { [kind]: rows });
    this.camp.campaign[kind] = res[kind] || [];
    this.renderCampCanon();
  },

  async _patchCanonLore(i, make) {
    const lore = (this.camp && this.camp.campaign.lore) || [];
    i = +i;
    if (!lore[i]) return;
    try { await this._putCanon("lore", lore.map((e, j) => (j === i ? make(e) : e))); }
    catch (e) { this.toast(e.message, "err"); }
  },

  async toggleCanonLore(i) {
    await this._patchCanonLore(i, (e) => ({ ...e, enabled: !e.enabled }));
  },

  async pinCanonLore(i) {
    await this._patchCanonLore(i, (e) => ({ ...e, pinned: !e.pinned }));
  },

  async delCanonLore(i) {
    const lore = (this.camp && this.camp.campaign.lore) || [];
    const cur = lore[+i];
    if (!cur) return;
    const ok = await this.dialog({ title: "Удалить знание мира?", text: `«${cur.title}» исчезнет из канона — новые герои его не получат.`, ok: "Удалить", danger: true });
    if (!ok) return;
    try { await this._putCanon("lore", lore.filter((_, j) => j !== +i)); this.toast("Знание удалено из канона", "ok"); }
    catch (e) { this.toast(e.message, "err"); }
  },

  async delCanonCodex(i) {
    const codex = (this.camp && this.camp.campaign.codex) || [];
    const cur = codex[+i];
    if (!cur) return;
    const ok = await this.dialog({ title: "Удалить запись кодекса?", text: `«${cur.title}» исчезнет из канона мира.`, ok: "Удалить", danger: true });
    if (!ok) return;
    try { await this._putCanon("codex", codex.filter((_, j) => j !== +i)); this.toast("Запись удалена из кодекса мира", "ok"); }
    catch (e) { this.toast(e.message, "err"); }
  },

  // ---------- модалка правки: мир, герой наследия, знание, запись кодекса ----------
  _openCampModal(kind, index, id, title) {
    this._campModal = { kind, index, id };
    $("#camp-m-title").textContent = title;
    for (const k of ["world", "legacy", "lore", "codex"]) $(`#camp-f-${k}`).hidden = k !== kind;
    $("#camp-modal").hidden = false;
  },

  closeCampModal() {
    $("#camp-modal").hidden = true;
    this._campModal = null;
  },

  editCampaignWorld() {
    const c = this.camp && this.camp.campaign;
    if (!c) return;
    $("#camp-f-title").value = c.title || "";
    $("#camp-f-desc").value = (c.setting && c.setting.description) || "";
    this._openCampModal("world", -1, "", "Имя и описание мира");
  },

  editCampLegacy(gid) {
    const h = ((this.camp && this.camp.campaign.legacy) || []).find((x) => x.game_id === gid);
    if (!h) return;
    $("#camp-f-name").value = h.name || "";
    $("#camp-f-race").value = h.race || "";
    $("#camp-f-class").value = h.class || "";
    $("#camp-f-level").value = h.level || 1;
    $("#camp-f-fate").value = h.fate || "";
    this._openCampModal("legacy", -1, gid, "Герой наследия");
  },

  editCanonLore(i) {
    const e = ((this.camp && this.camp.campaign.lore) || [])[+i];
    if (!e) return;
    $("#camp-f-ltitle").value = e.title || "";
    $("#camp-f-ltext").value = e.content || "";
    this._openCampModal("lore", +i, "", "Знание мира");
  },

  editCanonCodex(i) {
    const e = ((this.camp && this.camp.campaign.codex) || [])[+i];
    if (!e) return;
    $("#camp-f-kind").value = e.kind === "item" || e.kind === "npc" ? e.kind : "location";
    $("#camp-f-ctitle").value = e.title || "";
    $("#camp-f-ctext").value = e.text || "";
    this._openCampModal("codex", +i, "", "Запись кодекса");
  },

  addCanonEntry() {
    if (this._campTab === "codex") {
      $("#camp-f-kind").value = "location"; $("#camp-f-ctitle").value = ""; $("#camp-f-ctext").value = "";
      this._openCampModal("codex", -1, "", "Новая запись кодекса");
    } else {
      $("#camp-f-ltitle").value = ""; $("#camp-f-ltext").value = "";
      this._openCampModal("lore", -1, "", "Новое знание мира");
    }
  },

  async saveCampModal() {
    const m = this._campModal, data = this.camp;
    if (!m || !data) return;
    const c = data.campaign;
    const id = c.id;
    let full = false;   // канон полон: новая запись не влезла
    try {
      if (m.kind === "world") {
        const title = $("#camp-f-title").value.trim(), description = $("#camp-f-desc").value.trim();
        if (!title) { this.toast("Нужно имя мира", "err"); return; }
        data.campaign = await api.req("PATCH", `/api/campaigns/${id}`, { title, description });
        this.toast("Мир обновлён", "ok");
      } else if (m.kind === "legacy") {
        const patch = { name: $("#camp-f-name").value.trim(), race: $("#camp-f-race").value.trim(),
          class: $("#camp-f-class").value.trim(), level: Number($("#camp-f-level").value), fate: $("#camp-f-fate").value.trim() };
        if (!patch.name) { this.toast("Нужно имя героя", "err"); return; }
        c.legacy = (await api.req("PUT", `/api/campaigns/${id}/legacy/${m.id}`, patch)).legacy;
        this.toast("Герой наследия обновлён", "ok");
      } else if (m.kind === "lore") {
        const title = $("#camp-f-ltitle").value.trim(), content = $("#camp-f-ltext").value.trim();
        if (!title || !content) { this.toast("Нужны название и факты", "err"); return; }
        const lore = c.lore || [];
        const known = m.index >= 0 && !!lore[m.index];
        const rows = known ? lore.map((e, j) => (j === m.index ? { ...e, title, content } : e))
          : [...lore, { title, keywords: [], content, enabled: true, pinned: false }];   // ключи выводит сервер из названия
        await this._putCanon("lore", rows);
        full = !known && c.lore.length === lore.length;
        this.toast(full ? "Канон знаний полон — новая запись не поместилась, удалите лишнее" : (known ? "Знание обновлено" : "Знание добавлено в канон"), full ? "info" : "ok");
      } else {
        const kind = $("#camp-f-kind").value, title = $("#camp-f-ctitle").value.trim(), text = $("#camp-f-ctext").value.trim();
        if (!title) { this.toast("Нужно название записи", "err"); return; }
        const codex = c.codex || [];
        const known = m.index >= 0 && !!codex[m.index];
        const rows = known ? codex.map((e, j) => (j === m.index ? { ...e, kind, title, text } : e)) : [...codex, { kind, title, text }];
        await this._putCanon("codex", rows);
        full = !known && c.codex.length === codex.length;
        this.toast(full ? "Кодекс мира полон — новая запись не поместилась, удалите лишнее" : (known ? "Запись обновлена" : "Запись добавлена в кодекс мира"), full ? "info" : "ok");
      }
    } catch (e) { this.toast(e.message, "err"); return; }
    this.closeCampModal();
    this.renderCampaign();
  },

  // ---------- летопись мира и наследие ----------
  async editCampChronicle(gid) {
    const data = this.camp;
    const e = data && (data.campaign.chronicle || []).find((x) => x.game_id === gid);
    if (!e) return;
    const text = await this.dialog({ title: "Итог партии в летописи мира", text: e.title, ok: "Сохранить",
      input: { value: e.text || "", placeholder: "Что запомнит мир об этой партии…" } });
    const clean = (text || "").trim();
    if (text === null || !clean || clean === (e.text || "").trim()) return;
    try {
      data.campaign.chronicle = (await api.req("PUT", `/api/campaigns/${data.campaign.id}/chronicle/${gid}`, { text: clean })).chronicle;
      this.renderCampaign();
      this.toast("Итог обновлён — мастер увидит его уже на следующем ходу", "ok");
    } catch (err) { this.toast(err.message, "err"); }
  },

  async delCampChronicle(gid) {
    const data = this.camp;
    const e = data && (data.campaign.chronicle || []).find((x) => x.game_id === gid);
    if (!e) return;
    const ok = await this.dialog({ title: "Удалить итог из летописи мира?", text: `«${e.title}»: мастер больше не увидит этот итог.`, ok: "Удалить", danger: true });
    if (!ok) return;
    try {
      data.campaign.chronicle = (await api.req("DELETE", `/api/campaigns/${data.campaign.id}/chronicle/${gid}`)).chronicle;
      this.renderCampaign();
      this.toast("Итог удалён из летописи мира", "ok");
    } catch (err) { this.toast(err.message, "err"); }
  },

  async delCampLegacy(gid) {
    const data = this.camp;
    const h = data && (data.campaign.legacy || []).find((x) => x.game_id === gid);
    if (!h) return;
    const ok = await this.dialog({ title: "Удалить героя из наследия?", text: `«${h.name}»: мастер больше не вспомнит этого героя.`, ok: "Удалить", danger: true });
    if (!ok) return;
    try {
      data.campaign.legacy = (await api.req("DELETE", `/api/campaigns/${data.campaign.id}/legacy/${gid}`)).legacy;
      this.renderCampaign();
      this.toast("Герой удалён из наследия", "ok");
    } catch (err) { this.toast(err.message, "err"); }
  },
};
