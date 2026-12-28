"use strict";
// Схема без картографических сервисов. Фон — только выбранный файл из галереи.
const atlasScreen = {
  async openAtlas() {
    const id = this.game.id;
    try {
      const data = await api.req("GET", `/api/games/${id}/atlas`);
      if (this.game?.id === id) this.atlasShow(data, data.current);
    } catch (e) { this.toast(e.message, "err"); }
  },

  _atlasFrom(name) {
    return this._atlas.routes.filter(r => r.start === name || r.end === name).map(route => {
      const destination = route.start === name ? route.end : route.start;
      const index = this._atlas.places.findIndex(p => p.name === destination);
      return {...route, destination, index};
    });
  },

  _atlasMap() {
    const {places, current, background, routes} = this._atlas;
    if (!places.length) return '<p class="muted">Здесь будут места из кодекса. Первое можно добавить вручную.</p>';
    const narrow = typeof window !== "undefined" && window.matchMedia?.("(max-width: 580px)").matches;
    const columns = Math.min(places.length, narrow ? 2 : 3);
    const rows = Math.ceil(places.length / columns);
    const width = 200 * columns, height = 130 * rows;
    const points = new Map(places.map((p, index) => {
      const row = Math.floor(index / columns), column = index % columns;
      return [p.name, {x: 100 + 200 * (row % 2 ? columns - column - 1 : column), y: 65 + 130 * row}];
    }));
    const paths = routes.map(r => {
      const a = points.get(r.start), b = points.get(r.end);
      if (!a || !b) return "";
      const active = r.start === current || r.end === current;
      // Обходим промежуточный узел, когда дорога перескакивает через него.
      const bendX = a.x === b.x && Math.abs(a.y - b.y) > 130 ? (a.x === 100 ? 175 : -175) : 0;
      const bendY = a.y === b.y && Math.abs(a.x - b.x) > 200 ? -105 : 0;
      const control = `${(a.x + b.x) / 2 + bendX} ${(a.y + b.y) / 2 + bendY}`;
      return `<path d="M${a.x} ${a.y} Q${control} ${b.x} ${b.y}" data-active="${active}" vector-effect="non-scaling-stroke"/>`;
    }).join("");
    const exits = this._atlasFrom(current);
    const nodes = places.map((p, index) => {
      const point = points.get(p.name), here = p.name === current;
      const route = exits.find(r => r.index === index);
      const note = [here ? "Отряд" : "", route ? `${this.esc(route.duration)} мин.` : "", p.goal || p.quests.length ? ic("flag", 13) : "",
        p.people.length ? ic("userPlus", 13) + p.people.length : ""].filter(Boolean).join(" · ");
      return `<button class="atlas-node" data-onclick="atlasSelect" data-arg="${index}" data-here="${here}"
        aria-pressed="${this._atlasSelected === index}" style="left:${point.x / width * 100}%;top:${point.y / height * 100}%;width:${78 / columns}%">
        <span>${this.esc(p.name)}</span>${note ? `<small>${note}</small>` : ""}</button>`;
    }).join("");
    const image = background ? `<img class="atlas-art" alt="" src="/images/${encodeURIComponent(this.game.id)}/${encodeURIComponent(background)}">` : "";
    return `<div class="atlas-scroll"><div class="atlas-chart" style="height:${height}px">
      ${image}<svg class="atlas-paths" aria-hidden="true" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none">${paths}</svg>
      ${nodes}</div></div>`;
  },

  atlasSelect(index) {
    this.atlasShow(this._atlas, this._atlas.places[index].name);
  },

  atlasShow(data, selected) {
    this._atlas = data;
    const {current, places, editable, images} = data;
    this._atlasSelected = Math.max(0, places.findIndex(p => p.name === selected));
    const place = places[this._atlasSelected];
    const esc = value => this.esc(value);
    const choices = active => places.map((p, i) =>
      `<option value="${i}" ${p.name === active ? "selected" : ""}>${esc(p.name)}</option>`).join("");
    const to = this._atlasFrom(current).find(r => r.index === this._atlasSelected);
    const roads = this._atlasFrom(place?.name).map(r =>
      `<button data-onclick="atlasSelect" data-arg="${r.index}">${esc(r.destination)} · ${esc(r.duration)} мин.</button>`).join("");
    const goals = place ? [place.goal, ...place.quests].filter(Boolean) : [];
    const panel = place ? `<section class="book-card atlas-panel">
      <h3>${ic("pin")} ${esc(place.name)}${place.name === current ? " · Здесь отряд" : ""}</h3>
      ${goals.length ? `<p>${ic("flag")} ${esc(goals.join(" · "))}</p>` : ""}
      ${place.people.length ? `<p>${ic("userPlus")} ${esc(place.people.join(", "))}</p>` : ""}
      ${to && editable ? `<button class="primary" data-onclick="atlasTravel" data-arg="${to.index}">Отправиться · ${esc(to.duration)} мин.</button>
          <p class="muted">Позиция и часы изменятся сразу. События в пути наступят в срок.</p>` : ""}
      ${roads ? `<small>Дороги отсюда</small><div class="book-actions">${roads}</div>` : '<p class="muted">Дороги отсюда ещё не отмечены.</p>'}
      ${editable ? `<div class="book-actions">
        <label class="book-field">Цель в этом месте<input id="atlas-goal" maxlength="180" value="${esc(place.goal)}"></label>
        <button data-onclick="atlasChange" data-arg="goal">Записать цель</button>
        ${!current ? '<button data-onclick="atlasChange" data-arg="position">Начать здесь</button>' : ""}
      </div>` : ""}</section>` : "";
    const start = current || places[0]?.name;
    const end = place?.name !== start ? place?.name : places.find(p => p.name !== start)?.name;
    const road = this._atlasFrom(start).find(r => r.destination === end);
    const editor = editable ? `<details class="atlas-form" ${places.length < 2 ? "open" : ""}><summary>Места и дороги</summary>
      <div class="book-actions">
        <label class="book-field">Новое место<input id="atlas-name" maxlength="60"></label>
        <button data-onclick="atlasChange" data-arg="place">Нанести на карту</button>
      </div>
      ${places.length > 1 ? `<div class="book-grid">
        <label class="book-field">Откуда<select id="atlas-start" data-onchange="atlasRouteTime">${choices(start)}</select></label>
        <label class="book-field">Куда<select id="atlas-end" data-onchange="atlasRouteTime">${choices(end)}</select></label>
        <label class="book-field">Минут днём в ясную погоду<input id="atlas-minutes" type="number" min="1" max="43200" value="${esc(road?.minutes ?? 60)}"></label>
      </div>
      <div class="book-actions"><button data-onclick="atlasChange" data-arg="route">Сохранить дорогу</button></div>` : ""}
      ${place && current && current !== place.name ? `<p class="muted">Если мастер ошибся, поправьте позицию без изменения времени.</p>
        <button data-onclick="atlasChange" data-arg="position">Перенести отметку к выбранному месту</button>` : ""}
    </details>
    <details class="atlas-form"><summary>Художественный фон</summary>
      ${images.length ? `<div class="book-actions">
        <label class="book-field">Галерея местного художника<select id="atlas-background">
          <option value="">Без фона</option>${images.map(file => `<option ${file === data.background ? "selected" : ""}>${esc(file)}</option>`).join("")}
        </select></label><button data-onclick="atlasChange" data-arg="background">Применить</button>
      </div>` : '<p class="muted">В галерее пока нет работ местного художника.</p>'}
    </details>` : "";
    const body = this.openBook("Карта земель", `
      <div class="atlas-meta"><strong>${ic("map")} ${esc(current || "Позиция не отмечена")}</strong>
        <span>${esc(data.stamp)} · ${esc(data.weather)}</span></div>
      ${this._atlasMap()}
      ${places.length ? `<div class="book-actions">
        <label class="book-field">Показать место<select data-onchange="atlasSelect">${choices(place.name)}</select></label>
        <small class="muted">Время в пути указано с учётом погоды и времени суток.</small></div>` : ""}
      ${panel}${editor}`);
    const node = body?.querySelector('.atlas-node[aria-pressed="true"]');
    if (node) $(".atlas-scroll", body).scrollTop = Math.max(0, node.offsetTop - 130);
  },

  atlasRouteTime() {
    const start = this._atlas.places[$("#atlas-start").value].name;
    const end = this._atlas.places[$("#atlas-end").value].name;
    $("#atlas-minutes").value = this._atlasFrom(start).find(r => r.destination === end)?.minutes ?? 60;
  },

  atlasTravel(index) {
    const route = this._atlasFrom(this._atlas.current).find(r => r.index === Number(index));
    if (route) return this._atlasPost({action: "travel", start: this._atlas.current, end: route.destination, minutes: route.duration});
  },

  atlasChange(action) {
    const {places} = this._atlas;
    const body = {action};
    if (action === "position" || action === "goal") body.name = places[this._atlasSelected].name;
    if (action === "goal") body.goal = $("#atlas-goal").value.trim();
    if (action === "place") body.name = $("#atlas-name").value.trim();
    if (action === "background") body.file = $("#atlas-background").value;
    if (action === "route") Object.assign(body, {start: places[$("#atlas-start").value].name,
      end: places[$("#atlas-end").value].name, minutes: Number($("#atlas-minutes").value)});
    return this._atlasPost(body);
  },

  async _atlasPost(body) {
    if (this._atlasPending || this.busy) return this.toast("Дождитесь окончания хода", "info");
    this._atlasPending = true;
    const id = this.game.id;
    try {
      const data = await api.req("POST", `/api/games/${id}/atlas`, body);
      if (this.game?.id !== id) return;
      this.atlasShow(data, body.end || body.name || data.current);
      this.toast(body.action === "travel" ? "Отряд прибыл. Часы мира обновлены." : "Карта обновлена");
    } catch (e) { this.toast(e.message, "err"); }
    finally { this._atlasPending = false; }
  },
};
