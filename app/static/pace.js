"use strict";
const paceScreen = {
  openBook(title, html) {
    const layer = $("#book-layer");
    if (layer.hidden) this._bookReturn = document.activeElement;
    $("#book-title").textContent = title;
    const body = $("#book-body");
    body.innerHTML = html;
    body.scrollTop = 0;
    layer.hidden = false;
    $("#book-close").focus({preventScroll:true});
    return body;
  },
  closeBook() {
    this.resetTeam?.();
    $("#book-layer").hidden = true;
    $("#book-body").replaceChildren();
    this._bookReturn?.focus?.({preventScroll:true});
    this._bookReturn = null;
  },
  phaseLine(turn) {
    const names = {memory:"Память",judge:"Судья",companion:"Спутник",narrate:"Рассказ",
      settle:"Состояние",save:"Запись",choices:"Варианты",hero:"Герой",master:"Сцена",ai_players:"ИИ-игроки"};
    const types = {turn:"Ход",novel:"Новелла",mp:"Раунд",master:"Мастер",continue:"Продолжение",swipe:"Другой вариант"};
    const seconds = ms => (ms/1000).toLocaleString("ru-RU",{maximumFractionDigits:3})+" с";
    const flags = {ok:"",interrupted:" · обрыв",failed:" · ошибка"};
    const detail = Object.entries(turn.phases).map(([k,v]) => (names[k] || "Прочее")+" "+seconds(v)).join(" · ");
    return '<div class="book-card"><b>'+(types[turn.kind]||"Ход")+" · "+seconds(turn.total_ms)+(flags[turn.outcome]||"")+
      '</b><p>До первых слов — '+(turn.first_ms==null?"нет ответа":seconds(turn.first_ms))+'</p><small>'+detail+'</small></div>';
  },
  async openPace() {
    const id = this.game.id;
    try {
      const r = await api.req("GET","/api/games/"+id+"/pace");
      if (this.game?.id !== id) return;
      const p = r.profile;
      const fields = [["context","Контекст",2048,r.limit,1,r.limit],["tokens","Ответ в токенах",150,2000,1,650],
        ["temperature","Температура",0,2,0.01,0.85],["top_p","Top p",0.01,1,0.01,0.95]];
      this.openBook("Скорость хода",'<p><b>'+this.esc(r.model)+'</b> · '+(r.helper?"помощник настроен":"один мастер")+'</p>'+
        '<div class="book-grid">'+fields.map(([k,label,min,max,step,v]) =>
          '<label class="book-field">'+label+'<input type="number" required data-pace="'+k+'" min="'+min+'" max="'+max+'" step="'+step+'" value="'+(p[k]??v)+'"></label>').join("")+
        '</div><div class="book-actions"><button class="primary" data-onclick="savePace">Сохранить профиль</button>'+
        '<button data-onclick="savePace" data-arg="reset">Сбросить</button></div>'+
        '<p class="muted">Профиль действует в этой партии для выбранной модели. При сбросе используются длина и тон партии.</p>'+
        '<h3>Последние ходы</h3><div class="book-grid">'+(r.turns.map(t=>this.phaseLine(t)).join("")||"Замеры появятся после хода.")+'</div>');
    } catch (e) { this.toast(e.message,"err"); }
  },
  async savePace(arg) {
    const profile={reset:arg==="reset"};
    if (!profile.reset) for (const el of $$("[data-pace]")) {
      if (!el.reportValidity()) return;
      profile[el.dataset.pace]=el.valueAsNumber;
    }
    try {
      await api.req("PUT","/api/games/"+this.game.id+"/pace",profile);
      this.toast(profile.reset?"Профиль сброшен":"Профиль сохранён","ok");
      await this.openPace();
    } catch (e) { this.toast(e.message,"err"); }
  },
};
