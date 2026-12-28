// Другие судьбы. Номера ходов могут повторяться после отката и смены варианта.
// Действия всегда привязаны к идентификатору записи, которую видел игрок.
"use strict";

const fatesScreen = {
  async _fateAction(run) {
    if (!this.game || this._fateBusy) return;
    if (this.busy) return this.toast("Дождитесь конца хода", "err");
    this._fateBusy = true;
    try { await run(this.game.id); }
    catch (e) { this.toast(e.message, "err"); }
    finally { this._fateBusy = false; }
  },

  async openFates() {
    await this._fateAction(gid => this._readFates(gid));
  },

  _fateName(p) {
    const turn = p.turn ? `Ход ${p.turn}` : "Начало";
    return [p.title, turn, fmt.date(p.created), p.kind === "auto" && p.excerpt?.slice(0, 40)].filter(Boolean).join(" · ");
  },

  async _readFates(gid, selected) {
    const data = await api.req("GET", `/api/games/${gid}/fates`);
    if (this.game?.id !== gid) return;
    const points = data.points;
    const current = points.find(p => p.id === selected) || points[0];
    this._fates = { gid, points, current };
    const group = (title, items) => items.length ? `<optgroup label="${title}">${items.map(p =>
      `<option value="${this.esc(p.id)}" ${p === current ? "selected" : ""}>${this.esc(this._fateName(p))}</option>`
    ).join("")}</optgroup>` : "";
    const gaps = data.missing_turns;
    this.openBook("Другие судьбы", `
      <section class="book-card fates-save">
        <label class="book-field">Название сохранения
          <input id="fates-title" maxlength="60" placeholder="Например, перед переправой">
        </label>
        <div class="book-actions">
          <button type="button" class="primary" data-onclick="saveFate">${ic("pin", 15)}Сохранить</button>
          <button type="button" data-onclick="saveFate" data-arg="quick">${ic("clock", 15)}Сохранить быстро</button>
        </div>
        <p class="muted">Быстрое сохранение заменяет только предыдущее быстрое.</p>
      </section>
      ${gaps ? `<p class="fates-warning">${ic("info", 15)} Для части истории нет полных снимков.
        Пропущено: ${this.esc(gaps)} ${fmt.plural(gaps, "ход", "хода", "ходов")}. Можно сохранить текущее состояние.</p>` : ""}
      ${this.game.mp ? '<p class="fates-warning">Ведущий может открыть одиночную ветку. Участники и приглашения останутся в сетевой партии.</p>' : ""}
      ${current ? `<section class="book-card fates-choose">
        <label class="book-field">Сохранение или ход
          <select data-onchange="chooseFate">
            ${group("Сохранения", points.filter(p => p.kind !== "auto"))}
            ${group("Ходы и варианты", points.filter(p => p.kind === "auto"))}
          </select>
        </label>
        <div class="fates-scene" aria-live="polite">
          <strong id="fates-info"></strong>
          <p id="fates-excerpt"></p>
          <p class="muted" id="fates-note"></p>
        </div>
        <div class="book-actions">
          <button type="button" class="primary" data-onclick="branchFate">${ic("plus", 15)}Новая ветка</button>
          ${this.game.mp ? "" : `<button type="button" data-onclick="restoreFate">${ic("rewind", 15)}Восстановить</button>`}
          <button type="button" class="danger" id="fates-delete" data-onclick="deleteFate">${ic("trash", 15)}Удалить</button>
        </div>
        <p class="muted">Новая ветка появится в списке партий. Исходная партия останется на месте.</p>
      </section>` : '<p class="muted">Снимки появятся после сохранения или следующего хода.</p>'}`);
    if (current) this.chooseFate(current.id);
  },

  chooseFate(id) {
    const point = this._fates.points.find(p => p.id === id);
    if (!point) return;
    this._fates.current = point;
    $("#fates-info").textContent = [point.hero, `Опыт ${point.xp}`, point.chapter].filter(Boolean).join(" · ");
    $("#fates-excerpt").textContent = point.excerpt || "До первого хода";
    $("#fates-note").textContent = [
      point.campaign && `Для ветки будет создана копия кампании «${point.campaign}».`,
      point.missing_images && `Недоступно иллюстраций: ${point.missing_images}.`
    ].filter(Boolean).join(" ");
    $("#fates-delete").hidden = point.kind === "auto";
  },

  async saveFate(arg) {
    const quick = arg === "quick";
    const title = quick ? "" : $("#fates-title").value.trim();
    if (!quick && !title) return this.toast("Дайте сохранению название", "err");
    await this._fateAction(async gid => {
      const result = await api.req("POST", `/api/games/${gid}/fates`, { title, quick });
      this.toast("Сохранено", "ok");
      await this._readFates(gid, result.id);
    });
  },

  async branchFate() {
    await this._fateAction(async gid => {
      const { current } = this._fates;
      const title = await this.dialog({ title: "Новая ветка", text: this._fateName(current), ok: "Открыть ветку",
        input: { value: `${this.game.title.slice(0, 40)} · ход ${current.turn}`, placeholder: "Название партии" } });
      if (title === null || this.game?.id !== gid) return;
      await this._useFate(gid, current, "branch", { title: title.trim().slice(0, 60) });
    });
  },

  async restoreFate() {
    if (this.game?.mp) return;
    await this._fateAction(async gid => {
      const { current } = this._fates;
      const ok = await this.dialog({ title: "Восстановить партию?", danger: true, ok: "Восстановить",
        text: `${this._fateName(current)}. Нынешнее состояние останется в списке как «Перед восстановлением».` +
          (current.campaign ? " Если канон изменился, игра создаст отдельную копию кампании." : "") });
      if (ok && this.game?.id === gid) await this._useFate(gid, current, "restore", {});
    });
  },

  async _useFate(gid, point, action, body) {
    if (this._fates.gid !== gid || this.busy) return;
    const result = await api.req("POST", `/api/games/${gid}/fates/${encodeURIComponent(point.id)}/${action}`, body);
    if (this.game?.id !== gid) return;
    this.closeBook();
    await this.openGame(result.id);
    this.toast(action === "branch" ? "Ветка создана" : "Партия восстановлена", "ok");
  },

  async deleteFate() {
    await this._fateAction(async gid => {
      const { current } = this._fates;
      if (current.kind === "auto") return;
      const ok = await this.dialog({ title: "Удалить сохранение?", danger: true, ok: "Удалить",
        text: `${this._fateName(current)}. Партия и её ветки сохранятся.` });
      if (!ok || this.game?.id !== gid) return;
      await api.req("DELETE", `/api/games/${gid}/fates/${encodeURIComponent(current.id)}`);
      await this._readFates(gid);
    });
  },
};
