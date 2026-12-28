"use strict";
// Часы, отложенные события и доступные решения.
const worldScreen = {
  async openWorld() {
    const id = this.game.id;
    try {
      const w = await api.req("GET", `/api/games/${id}/world`);
      if (this.game?.id === id) this.worldShow(w);
    } catch (e) { this.toast(e.message, "err"); }
  },

  worldShow(w) {
    this._world = w;
    const esc = value => this.esc(value);
    const groups = w.factions.map((f, index) => {
      const summary = `<strong>${esc(f.name)}</strong> <span>${f.reputation > 0 ? "+" : ""}${esc(f.reputation)}</span>`;
      return w.editable
        ? `<button data-onclick="worldGroup" data-arg="${index}">${summary}</button>`
        : `<span>${summary}</span>`;
    }).join("");
    const names = w.factions.map(f => `<option value="${esc(f.name)}">${esc(f.name)}</option>`).join("");
    const events = w.events.map(row => `<section class="book-card world-event">
      <small>${esc(row.stamp)} · через ${esc(row.due - w.minutes)} мин.</small>
      <strong>${esc(row.title)}</strong><p>${esc(row.effect)}</p>
      ${row.faction ? `<p>${esc(row.faction)} ${row.delta > 0 ? "+" : ""}${esc(row.delta)}</p>` : ""}
      ${w.editable ? `<button data-onclick="worldCancel" data-arg="${esc(row.id)}">Снять событие</button>` : ""}
    </section>`).join("");
    const options = w.options.map((text, index) =>
      `<button data-onclick="worldChoose" data-arg="${index}">${esc(text)}</button>`).join("");
    const weather = w.weather_types.map(value =>
      `<option ${w.weather === value ? "selected" : ""}>${esc(value)}</option>`).join("");
    const log = [...w.log].reverse().map(row => `<li><small>${esc(row.stamp)}</small> ${esc(row.text)}</li>`).join("");
    this.openBook("Живой мир", `
      <div class="world-dial"><strong>${ic("clock")} ${esc(w.stamp)}</strong>
        <span>${esc([w.season, w.phase, w.weather].join(" · "))}</span></div>
      ${w.editable ? `<div class="book-actions world-time">
        <label class="book-field">Ждать, мин.<input id="world-wait" type="number" min="1" max="172800" value="60"></label>
        <button data-onclick="worldChange" data-arg="wait">Пропустить время</button>
        <small class="muted">Сроки событий продолжат идти.</small></div>
        <details class="world-fold"><summary>Погода и длительность хода</summary>
          <div class="book-grid">
            <label class="book-field">Погода до смены суток<select id="world-weather">${weather}</select></label>
            <label class="book-field">Минут за ход (0…1440)<input type="number" min="0" max="1440" id="world-pace" value="${esc(w.pace)}"></label>
          </div><button data-onclick="worldChange" data-arg="settings">Применить</button>
        </details>` : ""}
      ${this.mp?.spectator ? "" : `<h3>Возможные действия</h3>
        <p class="muted">Выберите вариант, чтобы добавить его в поле хода.</p>
        <div class="book-actions world-options">${options}</div>`}
      <h3>Ближайшие события</h3>
      <div class="book-grid">${events || '<p class="muted">Событий со сроком пока нет.</p>'}</div>
      ${w.editable ? `<details class="world-fold"><summary>Назначить событие</summary>
        <div class="book-grid">
          <label class="book-field">Что произойдёт<input id="world-title" maxlength="100" placeholder="Караван уходит"></label>
          <label class="book-field">Через сколько минут<input type="number" id="world-delay" min="1" max="172800" value="1440"></label>
          <label class="book-field">Последствие<input id="world-effect" maxlength="200" placeholder="Проход через перевал закрыт"></label>
          <label class="book-field">Фракция<select id="world-faction"><option value="">Не выбрана</option>${names}</select></label>
          <label class="book-field">Изменение репутации<input type="number" id="world-delta" min="-100" max="100" value="0"></label>
        </div><button data-onclick="worldChange" data-arg="schedule">Добавить в календарь</button>
      </details>` : ""}
      <h3>Фракции и репутация</h3>
      <p class="muted">От +30 можно просить сопровождение, при −30 и ниже нужен посредник.</p>
      <div class="book-actions world-options">${groups || '<span class="muted">Фракции ещё не встречались.</span>'}</div>
      ${w.editable ? `<details id="world-editor" class="world-fold"><summary>Добавить или изменить фракцию</summary>
        <div class="book-grid">
          <label class="book-field">Название<input id="world-name" maxlength="60"></label>
          <label class="book-field">Репутация (−100…100)<input type="number" min="-100" max="100" id="world-reputation" value="0"></label>
        </div><button data-onclick="worldChange" data-arg="faction">Сохранить</button></details>` : ""}
      ${log ? `<h3>Что изменилось</h3><ol class="world-log">${log}</ol>` : ""}`);
  },

  worldGroup(index) {
    const f = this._world.factions[index];
    $("#world-editor").open = true;
    $("#world-name").value = f.name;
    $("#world-reputation").value = f.reputation;
    $("#world-reputation").focus();
  },

  worldChoose(index) {
    const field = $("#vn-overlay").hidden ? $("#action") : $("#vn-action");
    if (field.disabled) return this.toast("Дождитесь следующего хода", "info");
    field.value = [field.value, this._world.options[index]].filter(Boolean).join(" ");
    this.closeBook();
    field.dispatchEvent(new Event("input", {bubbles: true}));
    field.focus();
  },

  worldCancel(event_id) {
    return this.worldChange("cancel", event_id);
  },

  async worldChange(action, event_id) {
    if (this._worldPending || this.busy) return this.toast("Дождитесь окончания хода", "info");
    const id = this.game.id, body = {action};
    const value = key => $(`#world-${key}`).value.trim();
    if (action === "wait") body.minutes = Number(value("wait"));
    if (action === "cancel") body.event_id = event_id;
    if (action === "settings") Object.assign(body, {pace: Number(value("pace")), weather: value("weather")});
    if (action === "faction") Object.assign(body, {name: value("name"), reputation: Number(value("reputation"))});
    if (action === "schedule") Object.assign(body, {
      title: value("title"), effect: value("effect"), minutes: Number(value("delay")),
      faction: value("faction"), delta: Number(value("delta")),
    });
    this._worldPending = true;
    try {
      const data = await api.req("POST", `/api/games/${id}/world`, body);
      if (this.game?.id === id) this.worldShow(data);
    } catch (e) { this.toast(e.message, "err"); }
    finally { this._worldPending = false; }
  },
};
