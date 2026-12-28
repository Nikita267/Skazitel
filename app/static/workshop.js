"use strict";
const workTabs = {world:"Мир", hero:"Герой", people:"Персонажи", lore:"Знания", quests:"Квесты",
  items:"Предметы", abilities:"Способности", events:"События"};
const workConditions = {turn:"Ход от",action:"Игрок написал",scene:"В рассказе есть",location:"Место",
  item:"В рюкзаке",ability:"Известна способность",active:"Квест активен",done:"Квест выполнен",gold:"Золота от",weather:"Погода"};
const workEffects = {item:"Дать предмет",take:"Забрать предмет",ability:"Обучить",active:"Открыть квест",
  done:"Завершить квест",failed:"Провалить квест",gold:"Изменить золото",attitude:"Изменить отношение",weather:"Сменить погоду"};
const workshopScreen = {
  async openWorkshop() {
    try {
      const {items} = await api.req("GET","/api/workshop");
      this._work = null;
      const rows = items.map(s=>'<section class="book-card"><h3>'+this.esc(s.title)+'</h3>'+
        '<button data-onclick="workLoad" data-arg="'+this.esc(s.id)+'">Открыть</button></section>');
      this.openBook("Мастерская приключений",
        '<div class="book-actions"><button class="primary" data-onclick="workNew">Новое приключение</button>'+
        '<button data-onclick="workNew" data-arg="example">Пример «Последний маяк»</button>'+
        (this.game ? '<button data-onclick="workLoad" data-arg="game">Из этой партии</button>' : '')+
        '<button data-onclick="workPick">Открыть файл</button>'+
        '<input type="file" id="work-file" accept=".json,application/json" hidden data-onchange="workImport"></div>'+
        '<p class="muted">Сохранённые приключения можно запускать сколько угодно раз. Каждая партия получит отдельный мир.</p>'+
        '<div class="book-grid">'+rows.join("")+'</div>');
    } catch (e) { this.toast(e.message,"err"); }
  },
  workPick() { $("#work-file").click(); },
  async workImport() {
    const input = $("#work-file"), file = input.files[0];
    if (!file) return;
    input.value = "";
    try {
      if (file.size>1048576) throw Error("Сценарий больше 1 МБ");
      const data = await api.req("POST","/api/workshop/check",JSON.parse(await file.text()));
      this.workEdit(data);
    } catch(e) { this.toast("Не удалось открыть приключение. "+e.message,"err"); }
  },
  async workLoad(key) {
    try {
      const url = key==="game" ? "/api/games/"+this.game.id+"/workshop" : "/api/workshop/"+key;
      this.workEdit(await api.req("GET",url));
    } catch(e) { this.toast(e.message,"err"); }
  },
  workNew(type) {
    const s = {format:"skazitel-adventure",version:1,title:"",world:"",description:"",opening:"",rules:"",
      mode:"classic",hero:null,people:[],quests:[],lore:[],items:[],abilities:[],events:[]};
    if (type==="example") Object.assign(s,{
      title:"Последний маяк",world:"Остров Лин",description:"Туман отрезал рыбацкий остров от материка.",
      opening:"Лев: У рифов корабль! Открой дверь маяка, у тебя есть ключ.",
      rules:"Пока маяк тёмный, капитан не видит входа в гавань. Спроси игрока, как подать сигнал.",
      hero:{name:"Ива",profession:"смотритель",race:"человек",gold:5,stats:{wis:14}},
      people:[{name:"Лев",goal:"Спасти команду",companion:true,loyalty:70}],
      quests:[{title:"Зажечь маяк",status:"active"}],items:[{title:"Ключ",start:true},{title:"Фонарь"}],
      lore:[{title:"Маяк",text:"Внутри башни уцелел сигнальный фонарь."}],
      events:[{title:"Внутри башни",text:"На ступеньке стоит заправленный фонарь.",
        when:[{kind:"action",target:"открыва"},{kind:"item",target:"Ключ"}],
        then:[{kind:"take",target:"Ключ"},{kind:"item",target:"Фонарь"}]},
        {title:"Безопасный путь",text:"Капитан видит свободный проход.",
         when:[{kind:"action",target:"зажига"},{kind:"item",target:"Фонарь"}],
         then:[{kind:"done",target:"Зажечь маяк"},{kind:"weather",target:"ясно"},{kind:"gold",amount:10}]}]
    });
    this.workEdit({scenario:s});
  },
  workEdit(data) {
    this._work = {story:data.scenario,id:data.id,revision:data.revision,tab:"world"};
    this.workDraw();
  },
  workAt(path) {
    return path.split(".").reduce((o,k)=>o[k],this._work.story);
  },
  workRead() {
    for (const el of $$("[data-work]",$("#book-body"))) {
      const path = el.dataset.work.split("."), field = path.pop();
      const obj = path.length ? this.workAt(path.join(".")) : this._work.story;
      obj[field] = el.type==="checkbox" ? el.checked : el.type==="number" ? Number(el.value) : el.value;
    }
  },
  workField(path,label,type="line",fallback="") {
    const value = this.workAt(path) ?? fallback;
    const attr = ' data-work="'+path+'"';
    let control;
    if (type==="check") return '<label><input type="checkbox"'+attr+(value?' checked':'')+'> '+label+'</label>';
    if (type==="text") control = '<textarea rows="3"'+attr+'>'+this.esc(value)+'</textarea>';
    else if (typeof type==="object") {
      const opts = Object.entries(type).map(([k,v])=>'<option value="'+this.esc(k)+'"'+(k===value?' selected':'')+'>'+this.esc(v)+'</option>');
      control = '<select'+attr+(path.endsWith(".kind")?' data-onchange="workKind"':'')+'>'+opts.join("")+'</select>';
    } else control = '<input type="'+(type==="number"?"number":"text")+'"'+attr+' value="'+this.esc(String(value))+'">';
    return '<label class="book-field">'+label+control+'</label>';
  },
  workOps(base,group) {
    const actions = group==="when" ? workConditions : workEffects, s = this._work.story;
    const prefix = base+"."+group;
    const rows = this.workAt(prefix).map((op,i)=>{
      const p = prefix+"."+i, k=op.kind;
      let html = this.workField(p+".kind","Вид",actions);
      const ref = {item:"items",take:"items",ability:"abilities",active:"quests",done:"quests",failed:"quests",attitude:"people"}[k];
      if (ref || k==="weather") {
        const choices = ref ? s[ref].map(o=>o.name||o.title).filter(Boolean) : ["ясно","туман","дождь","гроза","снег"];
        const options = {"":ref ? "Выберите из раздела «"+workTabs[ref]+"»" : "Выберите погоду",
          ...Object.fromEntries(choices.map(v=>[v,v]))};
        if (op.target && !choices.includes(op.target)) options[op.target] = "Нет в списке · "+op.target;
        html += this.workField(p+".target","Цель",options);
      } else if (!["turn","gold"].includes(k)) html += this.workField(p+".target",k==="location"?"Название места":"Часть фразы");
      if (["turn","gold","attitude"].includes(k)) html += this.workField(p+".amount","Число","number",1);
      return '<div class="work-operation">'+html+'<button class="mini" data-onclick="workRemove" data-arg="'+p+'">Убрать</button></div>';
    }).join("");
    return '<h4>'+(group==="when"?"Если выполнены все условия":"Тогда по порядку")+'</h4>'+rows+
      '<button class="mini" data-onclick="workAdd" data-arg="'+prefix+'">'+(group==="when"?"Ещё условие":"Ещё действие")+'</button>';
  },
  workRow(tab,i) {
    const base=tab+"."+i, field=(key,...args)=>this.workField(base+"."+key,...args);
    let html = tab==="people" ? field("name","Имя")+field("personality","Характер")+field("goal","Цель")+
      field("location","Место")+field("secret","Тайна")+field("loyalty","Верность от 0 до 100","number",50)+
      field("attitude","Отношение от −100 до 100","number",0)+field("companion","Спутник героя","check",false) :
      field("title","Название");
    if (tab==="quests") html += field("note","Задача","text")+field("status","Состояние",
      {active:"Активен",hidden:"Скрыт до события",done:"Выполнен",failed:"Провален"},"active");
    if (["items","abilities","lore","events"].includes(tab)) html += field("text",tab==="events"?"Что увидит игрок":"Описание","text");
    if (["items","abilities"].includes(tab)) html += field("start","Дать герою в начале","check",false);
    return '<section class="book-card"><div class="book-grid">'+html+'</div>'+
      (tab==="events"?this.workOps(base,"when")+this.workOps(base,"then"):"")+
      '<div class="book-actions"><button class="mini danger" data-onclick="workRemove" data-arg="'+base+'">Удалить запись</button></div></section>';
  },
  workDraw(keep=false) {
    const w=this._work, tab=w.tab, s=w.story, pos=keep ? $("#book-body").scrollTop : 0;
    const tabs=Object.entries(workTabs).map(([k,v])=>'<button class="mini" aria-pressed="'+(k===tab)+'" data-onclick="workTab" data-arg="'+k+'">'+v+'</button>');
    const field=(...args)=>this.workField(...args);
    let html;
    if (tab==="world") {
      html = '<div class="book-grid">'+field("title","Название приключения")+field("world","Название мира")+
        field("mode","Режим",{classic:"Классика",novel:"Новелла",hardcore:"Хардкор"})+'</div>'+
        field("description","Устройство мира","text")+field("opening","Первая сцена","text")+field("rules","Правила для мастера","text");
    } else if (tab==="hero") {
      html = '<label><input type="checkbox" data-onchange="workHero"'+(s.hero?' checked':'')+'> Задать готового героя</label>';
      if (s.hero) {
        const stats={str:"Сила",dex:"Ловкость",con:"Телосложение",int:"Интеллект",wis:"Мудрость",cha:"Харизма"};
        html += '<div class="book-grid">'+field("hero.name","Имя")+field("hero.race","Раса","line","человек")+
          field("hero.profession","Класс","line","странник")+field("hero.appearance","Внешность")+field("hero.personality","Характер")+
          field("hero.gold","Золото","number",10)+field("hero.max_hp","Здоровье от 10 до 40","number",25)+'</div>'+
          '<h4>Характеристики от 6 до 18</h4><div class="book-grid">'+Object.entries(stats).map(([k,v])=>
            field("hero.stats."+k,v,"number",10)).join("")+'</div>';
      } else html+='<p class="muted">При запуске игрок создаст собственного героя.</p>';
    } else {
      html = (tab==="events"?'<p class="muted">События проверяются после ответа мастера сверху вниз. Каждое срабатывает один раз. Условие по тексту ищет часть фразы без учёта регистра.</p>':'')+
        s[tab].map((row,i)=>this.workRow(tab,i)).join("")+
        '<button data-onclick="workAdd" data-arg="'+tab+'">Добавить запись</button>';
    }
    const body = this.openBook("Мастерская приключений",'<div class="book-actions">'+tabs.join("")+'</div>'+
      '<div class="work-page">'+html+'</div><div class="book-actions">'+
      '<button class="primary" data-onclick="workSave">Сохранить</button>'+
      (w.id ? '<button data-onclick="workSave" data-arg="copy">Создать копию</button>' : '')+
      '<button data-onclick="workLaunch">Играть</button><button data-onclick="workExport">Экспорт JSON</button>'+
      '<button data-onclick="workBack">К списку</button>'+
      (w.id ? '<button class="danger" data-onclick="workDelete">Удалить сценарий</button>':'')+'</div>'+
      '<small class="muted">Сохраните изменения перед выходом. Запуск создаёт независимую партию.</small>');
    body.scrollTop=pos;
  },
  workTab(tab) { this.workRead(); this._work.tab=tab; this.workDraw(); },
  workKind() { this.workRead(); this.workDraw(true); },
  workHero(on) {
    this.workRead();
    const w=this._work;
    if (w.story.hero) w.oldHero=w.story.hero;
    w.story.hero=on ? w.oldHero || {name:"",stats:{}} : null;
    this.workDraw(true);
  },
  workAdd(path) {
    this.workRead();
    const op=path.split(".").at(-1);
    const defaults={when:{kind:"turn",amount:1},then:{kind:"gold",amount:1}};
    const event={title:"",text:"",when:[defaults.when],then:[defaults.then]};
    this.workAt(path).push(op==="events" ? event : defaults[op] || {});
    this.workDraw(true);
  },
  workRemove(path) {
    this.workRead();
    const parts=path.split("."), n=Number(parts.pop());
    this.workAt(parts.join(".")).splice(n,1);
    this.workDraw(true);
  },
  async workSave(arg) {
    this.workRead();
    const w=this._work, update=w.id && arg!=="copy";
    try {
      const data=await api.req(update?"PUT":"POST","/api/workshop"+(update?"/"+w.id:""),w.story,
        update?{"If-Match":w.revision}:{});
      if (this._work!==w || $("#book-layer").hidden) return;
      w.id=data.id;
      w.revision=data.revision;
      this.workRead();
      this.workDraw(true);
      this.toast("Приключение сохранено","ok");
    } catch(e) { this.toast(e.message,"err"); }
  },
  async workLaunch() {
    this.workRead();
    const w=this._work;
    if (w.launching) return;
    w.launching=true;
    try {
      const r=await api.req("POST","/api/workshop/launch",w.story);
      this.closeBook();
      await this.openGame(r.id);
    } catch(e) { this.toast(e.message,"err"); }
    finally { w.launching=false; }
  },
  async workExport() {
    this.workRead();
    try {
      const data=await api.req("POST","/api/workshop/check",this._work.story);
      const link=document.createElement("a");
      link.href=URL.createObjectURL(new Blob([JSON.stringify(data.scenario,null,2)],{type:"application/json"}));
      link.download="skazitel-adventure.json";
      link.click();
      setTimeout(()=>URL.revokeObjectURL(link.href),30000);
    } catch(e) { this.toast(e.message,"err"); }
  },
  async workBack() {
    if (await this.dialog({title:"К списку приключений?",text:"Несохранённые правки будут потеряны.",ok:"Выйти"})) await this.openWorkshop();
  },
  async workDelete() {
    const w=this._work;
    if (!await this.dialog({title:"Удалить приключение?",text:"Созданные партии останутся.",danger:true,ok:"Удалить"})) return;
    try {
      await api.req("DELETE","/api/workshop/"+w.id,undefined,{"If-Match":w.revision});
      await this.openWorkshop();
    } catch(e) { this.toast(e.message,"err"); }
  },
  renderWorkshopEvents(m,el) {
    if (!Array.isArray(m.scenario_events)) return;
    for (const line of m.scenario_events) {
      const card=document.createElement("div");
      card.className="work-event";
      card.textContent=String(line);
      el.appendChild(card);
    }
  },
};
