/* Сетевая партия. Личные данные существуют в браузере только пока открыта книга. */
"use strict";

const teamScreen = {
  async openTeam() {
    this.resetTeam();
    if (!this.game?.mp) {
      this.openBook("Отряд", `<section class="book-card">
        <h3>Соберите друзей</h3>
        <p>В сетевой игре у каждого свой лист. Вещи можно передавать друг другу, а решения принимать голосованием.</p>
        <button class="primary" data-onclick="teamInvite">${ic("userPlus")} Позвать друга</button>
      </section>`);
      return;
    }
    if (!this.mp?.secret) {
      this.toast("Откройте партию в браузере, в котором вы заняли место", "info");
      return;
    }
    const root = this.openBook("Отряд", '<p class="muted">Собираем листы героев…</p>');
    this._team = { root, gid: this.game.id, pid: this.mp.player_id, tab: "roster", drafts: {}, seq: 0 };
    await this.teamRefresh();
  },

  teamInvite() {
    this.closeBook();
    return this.inviteFriend();
  },

  resetTeam() {
    if (this._team) {
      this._team.root.innerHTML = "";
      this._team = null;
    }
  },

  _teamHere(s) {
    return s && s === this._team && this.game?.id === s.gid && this.mp?.player_id === s.pid;
  },

  _teamField(name) {
    return $(`[data-team="${name}"]`);
  },

  _teamValue(name) {
    return (this._teamField(name)?.value || "").trim();
  },

  _teamRemember(clear = []) {
    const s = this._team;
    for (const el of s.root.querySelectorAll?.("[data-team]") || []) {
      if ("value" in el && el.type !== "checkbox") s.drafts[el.dataset.team] = el.value;
    }
    for (const name of clear) delete s.drafts[name];
  },

  _teamSync(players) {
    if (!this.game?.mp) return;
    for (const p of players) {
      if (p.role === "host") {
        this.game.character = p.hero;
        this.game.xp = p.xp;
      } else {
        const old = this.game.mp.players.find((x) => x.player_id === p.player_id);
        if (old) { old.hero = p.hero; old.xp = p.xp; }
      }
    }
    this.renderSheet();
  },

  teamChanged(p) {
    if (p.sheets) this._teamSync(p.sheets);
    const s = this._team;
    if (p.kind === "message") this.toast("В отряде новое личное сообщение", "info");
    if (p.kind === "offer") this.toast("В отряде новое предложение обмена", "info");
    if (p.kind === "withdrawn") this.toast("Предложение обмена снято", "info");
    if (p.kind === "question" && !s?.writing) this.toast("В отряде началось голосование", "info");
    if (!this._teamHere(s) || s.writing || !s.data) return;
    // Не сбиваем курсор и набор текста при чужих действиях.
    s.changed = true;
    const tip = this._teamField("notice");
    if (tip) tip.hidden = false;
  },

  async teamRefresh() {
    const s = this._team;
    if (!this._teamHere(s) || s.writing) return;
    const seq = ++s.seq;
    s.refreshing = true;
    try {
      const data = await api.req("GET", `/api/games/${s.gid}/team`, undefined, { "X-Mp-Secret": this.mp.secret });
      if (!this._teamHere(s) || seq !== s.seq || data.me !== s.pid) return;
      this._teamRemember(s.clear);
      s.clear = [];
      s.changed = false;
      s.data = data;
      this._teamSync(data.players);
      this._teamRender();
    } catch (e) {
      if (!this._teamHere(s) || seq !== s.seq) return;
      if (!s.data || e.status === 403 || e.status === 404) {
        s.data = null;
        s.drafts = {};
        s.root.innerHTML = '<button data-onclick="teamRefresh">Обновить отряд</button>';
      }
      this.toast(e.message, "err");
    } finally { if (seq === s.seq) s.refreshing = false; }
  },

  async _teamSave(method, action, body, text, clear = []) {
    const s = this._team;
    if (!this._teamHere(s) || !s.data || s.writing || s.refreshing) return;
    s.writing = true;
    ++s.seq;
    try {
      await api.req(method, `/api/games/${s.gid}/team/${action}`, body, { "X-Mp-Secret": this.mp.secret });
      if (!this._teamHere(s)) return;
      s.clear = clear;
      this.toast(text, "ok");
    } catch (e) {
      if (!this._teamHere(s)) return;
      this.toast(e.message, "err");
      if (e.status !== 409 && e.status !== 403) {
        this._teamRemember();
        this._teamRender();
        return;
      }
    } finally { s.writing = false; }
    await this.teamRefresh();
  },

  teamTab(name) {
    const s = this._team;
    if (!s?.data || s.writing) return;
    this._teamRemember();
    s.tab = name;
    this._teamRender();
    s.root.scrollTop = 0;
  },

  _teamRender() {
    const s = this._team, d = s.data, me = d.players.find((p) => p.player_id === d.me);
    const active = me?.hero && d.role !== "spectator";
    const tabs = [["roster", "Состав"], ...(active ? [["mine", "Мой лист"], ["trade", "Обмен"],
      ["private", "Личное"]] : []), ["poll", "Голосование"]];
    if (!tabs.some(([key]) => key === s.tab)) s.tab = "roster";
    const others = d.players.filter((p) => p.hero && p.player_id !== d.me && ["host", "player"].includes(p.role));
    let body;
    switch (s.tab) {
      case "mine": body = this._teamMine(me); break;
      case "trade": body = this._teamTrade(d, me, others); break;
      case "private": body = this._teamPrivate(d, others); break;
      case "poll": body = this._teamBallot(d, active); break;
      default: body = this._teamRoster(d);
    }
    s.root.innerHTML = `<div class="team-page">
      <nav class="book-actions" aria-label="Разделы отряда">
        ${tabs.map(([key, title]) => `<button data-onclick="teamTab" data-arg="${key}"
          aria-pressed="${s.tab === key}">${title}${key === "trade" && d.offers.length ? ` (${d.offers.length})` : ""}</button>`).join("")}
        <button data-onclick="teamRefresh" title="Обновить отряд" aria-label="Обновить отряд">${ic("refresh")}</button>
      </nav>
      <button data-onclick="teamRefresh" data-team="notice" ${s.changed ? "" : "hidden"}>Есть изменения. Обновить отряд</button>
      ${d.busy ? '<p class="muted">Мастер рассказывает. До конца сцены доступны только личные записи и переписка.</p>' : ""}
      ${d.settlement_failed ? '<p class="team-alert">Не удалось разобрать последствия последнего раунда. Ведущий может поправить листы вручную.</p>' : ""}
      ${body}</div>`;
    for (const el of s.root.querySelectorAll?.("[data-team]") || []) {
      const value = s.drafts[el.dataset.team];
      if (value !== undefined && (el.tagName !== "SELECT" || [...el.options].some((o) => o.value === value))) el.value = value;
    }
  },

  _teamName(d, id) {
    const p = d.players.find((player) => player.player_id === id);
    if (!p) return "Вышедший игрок";
    const name = p.hero?.name || p.name;
    const sameName = d.players.some((peer) => peer !== p && peer.name === p.name && peer.hero?.name === p.hero?.name);
    const label = name === p.name ? name : `${name} (${p.name})`;
    return this.esc(sameName ? `${label} · ${id.slice(-4)}` : label);
  },

  _teamOptions(d, players) {
    return players.map((p) => `<option value="${this.esc(p.player_id)}">${this._teamName(d, p.player_id)}</option>`).join("");
  },

  _teamSummary(p) {
    const h = p.hero;
    if (!h) return "";
    const e = (v) => this.esc(v);
    return `<div class="team-summary">
        ${this._team.data.mode === "novel" ? "" : `<span>${ic("heart", 14)} ${e(h.hp)} / ${e(h.max_hp)} HP</span>
        <span>Уровень ${e(h.level || 1)}</span><span>${e(p.xp)} опыта</span>`}
        <span>${ic("coin", 14)} ${e(h.gold || 0)}</span>
      </div>`;
  },

  _teamRoster(d) {
    const host = d.role === "host", novel = d.mode === "novel", disabled = d.busy ? "disabled" : "";
    const role = { host: "Ведущий", player: "Игрок", ai: "ИИ-сопартиец", spectator: "Наблюдатель" };
    const mode = novel ? "В новелле кубики не бросают." : d.separate_checks
      ? "Судья проверяет каждое действие по листу его автора."
      : "Одна проверка на отряд по листу ведущего.";
    const seats = d.players.map((p) => {
      const h = p.hero;
      return `<section class="book-card">
        <span class="team-role">${role[p.role]}${p.player_id === d.me ? " · вы" : ""}</span>
        <h3>${this._teamName(d, p.player_id)}</h3>
        ${h ? `<p class="muted">${this.esc([h.race, h.class].filter(Boolean).join(" · "))}</p>
          ${this._teamSummary(p)}
          <p>${ic("bag", 14)} ${this.esc((h.inventory || []).join(", ") || "Склад пуст")}</p>
          ${h.equipment?.length ? `<p>В руках · ${this.esc(h.equipment.map((x) => x.name).join(", "))}</p>` : ""}`
        : `<p class="muted">${p.role === "spectator" ? "Читает историю" : "Создаёт героя"}</p>`}
      </section>`;
    }).join("");
    return `<section class="book-card">
      <h3>${ic("users")} ${role[d.role]} · раунд ${this.esc((d.round || 0) + 1)}</h3>
      <p>${d.role === "spectator" ? "Вы видите листы и результаты голосования. Наблюдатели не ходят."
        : host ? "Вы управляете правилами, наградами и голосованиями. Обмен требует согласия получателя."
        : "Вы управляете вещами и очками своего героя. Правила и награды определяет ведущий."}</p>
      ${host ? `<label class="team-check"><input type="checkbox" data-onchange="teamRules"
        ${d.separate_checks ? "checked" : ""} ${disabled}> Раздельные ${novel ? "последствия" : "проверки и последствия"}</label>` : ""}
      <p class="muted">${mode} ${d.separate_checks ? "Последствия сцены разбираются по героям. Раунд займёт больше времени." : "Мастер меняет только лист ведущего."}</p>
    </section>
    <div class="book-grid">${seats}</div>
    ${host ? `<section class="book-card"><h3>Правка листа</h3>
      <label class="book-field">Герой<select data-team="sheet-target"><option value="">Выберите героя</option>${this._teamOptions(d, d.players.filter((p) => p.hero))}</select></label>
      <div class="team-fields">
        ${novel ? "" : `<label class="book-field">Изменение HP<input data-team="hp" type="number" placeholder="−3 или 2" min="-60" max="60"></label>
          <label class="book-field">Добавить опыт<input data-team="xp" type="number" min="0" max="10000" placeholder="0"></label>`}
        <label class="book-field">Выдать на склад<input data-team="item" maxlength="60" placeholder="Название вещи"></label>
      </div>
      <button data-onclick="teamSaveSheet" ${disabled}>Применить к герою</button>
    </section>` : ""}`;
  },

  teamRules(on) {
    return this._teamSave("PUT", "rules", { separate_checks: on }, "Правила обновлены");
  },

  teamSaveSheet() {
    const body = { player_id: this._teamValue("sheet-target"), item: this._teamValue("item"),
      hp_change: Number(this._teamValue("hp")), xp_award: Number(this._teamValue("xp")) };
    if (!body.player_id) return this.toast("Выберите героя для правки", "info");
    return this._teamSave("PATCH", "sheet", body, "Лист обновлён", ["hp", "xp", "item"]);
  },

  _teamMine(me) {
    const d = this._team.data, h = me.hero, inv = h.inventory || [], disabled = d.busy ? "disabled" : "";
    const statOptions = Object.keys(STAT_RU).map((k) => `<option value="${k}">${STAT_RU[k]}</option>`).join("");
    const button = (arg, name) => `<button data-onclick="teamItem" data-arg="${arg}" ${disabled}>${name}</button>`;
    const row = (name, buttons) => `<div class="team-row"><span>${this.esc(name)}</span><div class="book-actions">${buttons}</div></div>`;
    return `<section class="book-card">
        <h3>${this.esc(h.name)}</h3>${this._teamSummary(me)}
        ${d.mode === "novel" ? "" : `<p class="muted">Свободные очки · ${this.esc(h.stat_points || 0)}</p>
          <div class="team-summary">${Object.keys(STAT_RU).map((k) => `<span>${STAT_RU[k]} ${this.esc(h.stats[k])}
            ${h.stat_points > 0 && h.stats[k] < 20 ? button(`stat:${k}`, "+1") : ""}</span>`).join("")}</div>`}
        ${h.abilities?.length ? `<p>Способности · ${this.esc(h.abilities.join(", "))}</p>` : ""}
      </section>
      ${h.pending_loot?.length ? `<section class="book-card"><h3>Находки</h3>
        ${h.pending_loot.map((name, i) => row(name, button(`take:${i}`, "Взять") + button(`discard:${i}`, "Оставить"))).join("")}
      </section>` : ""}
      <section class="book-card"><h3>${ic("bag")} Склад · ${inv.length} / ${this.esc(me.capacity)}</h3>
        ${inv.length ? `<label class="book-field">Бонус от предмета в руках (+1)
          <select data-team="bonus">${statOptions}</select></label>` : "<p>На складе пока нет вещей.</p>"}
        ${inv.map((name, i) => row(name, button(`equip:${i}`, "Взять в руки"))).join("")}
        <h3>Снаряжение</h3>
        ${(h.equipment || []).map((x, i) => row(`${x.name} · ${STAT_RU[x.stat]} ${x.mod > 0 ? "+" : ""}${x.mod}`,
          button(`unequip:${i}`, "Снять"))).join("") || '<p class="muted">Ничего не надето</p>'}
      </section>`;
  },

  teamItem(arg) {
    const [action, key] = arg.split(":"), d = this._team.data;
    const h = d.players.find((p) => p.player_id === d.me).hero;
    const body = { action };
    if (action === "stat") body.stat = key;
    else if (action === "equip") { body.item = h.inventory[key]; body.stat = this._teamValue("bonus"); }
    else if (action === "unequip") body.item = h.equipment[key].name;
    else body.item = h.pending_loot[key];
    return this._teamSave("POST", "item", body, "Лист обновлён");
  },

  _teamItems(items) {
    return (items || []).map((name) => `<option value="${this.esc(name)}">${this.esc(name)}</option>`).join("");
  },

  _teamTrade(d, me, others) {
    const target = others.find((p) => p.player_id === this._team.drafts["trade-target"]) || others[0];
    const disabled = d.busy ? "disabled" : "";
    const offers = d.offers.map((o) => {
      const mine = o.sender === d.me;
      const button = (action, name) => `<button data-onclick="teamAnswer" data-arg="${action}:${this.esc(o.id)}" ${disabled}>${name}</button>`;
      return `<section class="book-card">
        <h3>${mine ? "Ваше предложение" : "Вам предлагают обмен"}</h3>
        <p>${this._teamName(d, o.sender)} передаёт «${this.esc(o.item)}» игроку ${this._teamName(d, o.target)}.</p>
        <p>${o.want ? `Взамен — «${this.esc(o.want)}».` : "Это подарок."}</p>
        <div class="book-actions">${mine ? button("cancel", "Отозвать") :
          button("accept", o.want ? "Подтвердить обмен" : "Принять подарок") + button("decline", "Отклонить")}</div>
      </section>`;
    }).join("");
    if (!target || !me.hero.inventory?.length) {
      return offers + `<p class="muted">${!target ? "Для обмена нужен ещё один игрок с героем." :
        "Нет свободных вещей. Снимите предмет в разделе «Мой лист»."}</p>`;
    }
    return offers + `<section class="book-card"><h3>Предложить обмен</h3>
      <p class="muted">Вещи перейдут на новые склады, когда получатель согласится.</p>
      <label class="book-field">Кому<select data-team="trade-target" data-onchange="teamRecipient">${this._teamOptions(d, others)}</select></label>
      <div class="team-fields">
        <label class="book-field">Отдаю<select data-team="give">${this._teamItems(me.hero.inventory)}</select></label>
        <label class="book-field">Прошу взамен<select data-team="want"><option value="">Ничего, это подарок</option>${this._teamItems(target.hero.inventory)}</select></label>
      </div>
      <button class="primary" data-onclick="teamOffer" ${disabled}>Отправить предложение</button>
    </section>`;
  },

  teamRecipient(id) {
    this._teamRemember(["want"]);
    this._team.drafts["trade-target"] = id;
    this._teamRender();
  },

  teamOffer() {
    return this._teamSave("POST", "offer", { player_id: this._teamValue("trade-target"),
      item: this._teamValue("give"), want: this._teamValue("want") }, "Предложение отправлено", ["want"]);
  },

  teamAnswer(arg) {
    const [action, offer_id] = arg.split(":");
    const result = { accept: "Предметы переданы", cancel: "Предложение отозвано", decline: "Предложение отклонено" };
    return this._teamSave("POST", "answer", { action, offer_id }, result[action]);
  },

  _teamPrivate(d, others) {
    if (d.private_error) return '<p class="team-alert">Личные записи недоступны. Проверьте файл team-private.json на компьютере ведущего.</p>';
    const messages = d.messages.slice().reverse().map((m) => {
      const mine = m.sender === d.me;
      const label = mine ? `Кому · ${this._teamName(d, m.target)}` : `От кого · ${this._teamName(d, m.sender)}`;
      return `<article class="team-letter">
        <div class="muted">${label} · ${this.esc(fmt.date(m.ts))}</div>
        <p>${this.esc(m.text)}</p></article>`;
    }).join("");
    return `<section class="book-card">
      <h3>${ic("lock")} Скрытая цель</h3>
      <p class="muted">В игре цель видите только вы, письма — вы и адресат. Записи хранятся открытым текстом на компьютере ведущего. Модель их не получает.</p>
      <label class="book-field">Моя цель<textarea data-team="goal" rows="2" maxlength="500" placeholder="Например, разыскать печать до рассвета">${this.esc(d.goal)}</textarea></label>
      <button data-onclick="teamGoal">Сохранить цель</button>
    </section>
    <section class="book-card"><h3>Личные сообщения</h3>
      ${others.length ? `<label class="book-field">Кому<select data-team="recipient"><option value="">Выберите адресата</option>${this._teamOptions(d, others)}</select></label>
        <label class="book-field">Сообщение<textarea data-team="message" rows="3" maxlength="1000"></textarea></label>
        <button data-onclick="teamMessage" class="primary">${ic("send", 14)} Отправить лично</button>` :
        '<p class="muted">Пока нет других игроков с героями.</p>'}
      ${messages || '<p class="muted">Писем пока нет.</p>'}
    </section>`;
  },

  teamGoal() {
    return this._teamSave("PUT", "goal", { text: this._teamValue("goal") }, "Цель сохранена", ["goal"]);
  },

  teamMessage() {
    if (!this._teamValue("recipient")) return this.toast("Выберите адресата", "info");
    return this._teamSave("POST", "message", { text: this._teamValue("message"), player_id: this._teamValue("recipient") },
      "Сообщение отправлено", ["message"]);
  },

  _teamBallot(d, active) {
    const p = d.poll, host = d.role === "host", disabled = d.busy ? "disabled" : "";
    const total = p ? p.counts.reduce((a, b) => a + b, 0) : 0;
    const ballot = p ? `<section class="book-card">
      <span class="team-role">${p.closed ? "Итоги" : "Голосование открыто"} · голосов ${total}</span>
      <h3>${this.esc(p.question)}</h3>
      ${p.options.map((name, i) => `<div class="team-choice">
        <div class="team-row"><b>${this.esc(name)} · ${this.esc(p.counts[i])}</b>
          ${p.mine === i ? '<span class="team-role">Ваш голос</span>' :
            active && !p.closed ? `<button data-onclick="teamVote" data-arg="${i}" ${disabled}>Голосовать</button>` : ""}
        </div>
        <progress max="${total || 1}" value="${this.esc(p.counts[i])}" aria-label="${this.esc(name)}"></progress>
      </div>`).join("")}
      ${!p.closed && active ? '<p class="muted">До закрытия можно поменять выбор. Голосование открытое.</p>' : ""}
      ${!p.closed && host ? `<button data-onclick="teamClosePoll" ${disabled}>Завершить голосование</button>` : ""}
    </section>` : '<p class="muted">Ведущий пока не предложил вопрос.</p>';
    return ballot + (host && (!p || p.closed) ? `<section class="book-card"><h3>Новый вопрос</h3>
      <label class="book-field">Что решаем?<input data-team="question" maxlength="240" placeholder="Например, где остановиться на ночлег?"></label>
      <label class="book-field">От 2 до 6 вариантов, по одному в строке<textarea data-team="options" rows="4" maxlength="485"></textarea></label>
      <button data-onclick="teamPoll" class="primary" ${disabled}>Начать голосование</button>
    </section>` : "");
  },

  teamPoll() {
    const options = this._teamValue("options").split("\n").map((s) => s.trim()).filter(Boolean);
    return this._teamSave("POST", "poll", { question: this._teamValue("question"), options }, "Голосование началось", ["question", "options"]);
  },

  teamVote(choice) {
    return this._teamSave("POST", "vote", { poll_id: this._team.data.poll.id, choice: Number(choice) }, "Ваш голос учтён");
  },

  teamClosePoll() {
    return this._teamSave("POST", "close", { poll_id: this._team.data.poll.id }, "Голосование завершено");
  },
};
