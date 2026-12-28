"use strict";
// Карточки персонажей и воспоминания встреч.
const realmScreen = {
  _realmFields: {
    personality: "Характер", motive: "Мотивация", goal: "Цель", faction: "Фракция",
    location: "Последнее место встречи", condition: "Состояние", secret: "Секрет для мастера",
  },

  async openRealm() {
    const id = this.game.id;
    try {
      const data = await api.req("GET", `/api/games/${id}/realm`);
      if (this.game?.id !== id) return;
      this._realm = data;
      this.realmList();
    } catch (e) { this.toast(e.message, "err"); }
  },

  realmList() {
    const {people, companion, editable} = this._realm;
    const cards = people.map((p, index) => {
      const tag = p.name === companion ? `<span>${ic("heart")} Спутник</span>` : "";
      return `<button class="realm-entry book-card" data-onclick="realmPerson" data-arg="${index}">
        <strong>${this.esc(p.name)}</strong>${tag}
        <span class="muted">${this.esc([p.faction, p.location, p.condition].filter(Boolean).join(" · "))}</span>
        ${p.goal ? `<span>${ic("flag")} ${this.esc(p.goal)}</span>` : ""}
        <small>Отношение ${this.esc(p.attitude)} · Верность ${this.esc(p.loyalty)}/100</small>
      </button>`;
    });
    this.openBook("Живые персонажи", `
      ${editable ? `<div class="book-actions"><button data-onclick="realmPerson">${ic("plus")} Добавить персонажа</button></div>` : ""}
      <div class="book-grid">${cards.join("") || '<p class="muted">Здесь появятся спутник и персонажи, которых вы встретите в пути.</p>'}</div>`);
  },

  realmPerson(index) {
    const {people, editable, companion} = this._realm;
    const p = people[index] || {loyalty: 50, attitude: 0};
    const readonly = editable ? "" : "readonly";
    const list = (this.game.lore || []).filter(row => row.title && !people.some(x => x.name === row.title));
    const memories = [...(p.memories || [])].reverse().map(m =>
      `<li><small>Ход ${this.esc(m.turn)}</small> ${this.esc(m.text)}</li>`).join("");
    const fields = Object.entries(this._realmFields).filter(([key]) => editable || key !== "secret")
      .map(([key, title]) => `<label class="book-field">${title}
        <input id="realm-${key}" maxlength="${key === "personality" && p.name === companion ? 400 : 180}" value="${this.esc(p[key])}" ${readonly}></label>`).join("");
    const partner = companion && p.name === companion;
    this.openBook(p.name || "Новый персонаж", `
      <div class="book-actions"><button data-onclick="realmList">${ic("chevronLeft")} Все персонажи</button></div>
      <div class="book-grid">
        <label class="book-field">Имя${p.name ? "" : " или запись знаний"}
          <input id="realm-name" maxlength="60" value="${this.esc(p.name)}" ${p.name ? "readonly" : 'list="realm-lore"'}></label>
        ${fields}
        <label class="book-field">Отношение (−100…100)<input id="realm-attitude" type="number" min="-100" max="100" value="${this.esc(p.attitude)}" ${readonly}></label>
        <label class="book-field">Верность (0…100)<input id="realm-loyalty" type="number" min="0" max="100" value="${this.esc(p.loyalty)}" ${readonly}></label>
      </div>
      ${!p.name ? `<datalist id="realm-lore">${list.map(row => `<option value="${this.esc(row.title)}"></option>`).join("")}</datalist>` : ""}
      ${partner ? '<p class="muted">При верности от 70 спутник сам берётся за цель. При 35 и ниже он спорит, при 20 отказывается помогать, при нуле уходит на следующем ходу.</p>' : ""}
      ${editable ? '<div class="book-actions"><button class="primary" data-onclick="realmSave">Сохранить</button></div>' : ""}
      <h3>Воспоминания</h3>
      ${memories ? `<ol class="realm-memory">${memories}</ol>` : '<p class="muted">Записей о встречах пока нет.</p>'}`);
  },

  async realmSave() {
    const id = this.game.id;
    const body = {};
    for (const key of ["name", ...Object.keys(this._realmFields)]) body[key] = $(`#realm-${key}`).value.trim();
    for (const key of ["attitude", "loyalty"]) {
      const value = $(`#realm-${key}`).value;
      if (!value || !Number.isInteger(Number(value)) || Number(value) < (key === "attitude" ? -100 : 0) || Number(value) > 100)
        return this.toast("Проверьте границы отношения и верности", "err");
      body[key] = Number(value);
    }
    try {
      const data = await api.req("PUT", `/api/games/${id}/realm`, body);
      if (this.game?.id !== id) return;
      this._realm = data;
      if (this.game.companion && data.companion === body.name) this.game.companion.personality = body.personality;
      this.realmList();
      this.toast("Карточка сохранена");
    } catch (e) { this.toast(e.message, "err"); }
  },
};
