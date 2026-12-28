"use strict";
const journalScreen = {
  journalHits(query) {
    const norm=s=>String(s||"").toLowerCase().replace(/ё/g,"е");
    const q=norm(query).trim(), hits=[];
    if (!q) return hits;
    const add=(kind,text,index)=>{
      const pos=norm(text).indexOf(q);
      if (pos>=0) hits.push({kind,text:text.slice(Math.max(0,pos-60),pos+150),index});
    };
    this.game.messages.forEach((m,i)=>add("История",m.content,i));
    (this.game.lore||[]).forEach(e=>add("Знания",e.title+" · "+e.content));
    (this.game.codex||[]).forEach(e=>add("Кодекс",e.title+" · "+e.text));
    (this.game.quests||[]).forEach(e=>add("Квест",e.title+" · "+e.note));
    (this.game.journal||[]).forEach(e=>add("Дневник",e.title+" · "+e.text));
    return hits;
  },
  journalJump(i) {
    this.closeBook();
    const el=$('#chat .msg[data-idx="'+Number(i)+'"]');
    if (el) {el.scrollIntoView({block:"center"}); el.animate?.([{background:"var(--gold-soft)"},{background:"transparent"}],1800);}
  },
  journalSearch() {
    const out=$("[data-results]"), hits=this.journalHits($("[data-search]").value);
    out.innerHTML=hits.length? hits.slice(0,100).map(row=>'<p><b>'+row.kind+'</b> · '+this.esc(row.text)+
      (row.index==null?"":' <button data-onclick="journalJump" data-arg="'+row.index+'">К записи</button>')+'</p>').join(""):"Совпадений нет";
  },
  async journalChange(method,body,id="") {
    try {
      const result=await api.req(method,"/api/games/"+this.game.id+"/journal"+(id?"/"+id:""),body);
      this.game.journal=result.entries;
      if (body?.kind==="bookmark") {
        this.game.messages[body.index].bookmark=result.marks.includes(body.index);
        this.toast(this.game.messages[body.index].bookmark?"Закладка добавлена":"Закладка снята","ok");
        if ($("#book-layer").hidden) return;
      }
      this.renderJournal(result);
    } catch(e) {this.toast(e.message,"err");}
  },
  journalMark(i) { return this.journalChange("POST",{kind:"bookmark",index:Number(i)}); },
  journalDone(id) { return this.journalChange("PATCH",undefined,id); },
  async journalRemove(id) {
    if(await this.dialog({title:"Удалить запись?",text:"Она исчезнет из дневника.",ok:"Удалить",danger:true}))
      return this.journalChange("DELETE",undefined,id);
  },
  journalAdd() {
    const v=k=>$('[data-entry="'+k+'"]').value;
    return this.journalChange("POST",{kind:v("kind"),title:v("title"),text:v("text"),due:Number(v("due"))});
  },
  async openJournal() { return this.journalChange("GET"); },
  renderJournal(j) {
    const kinds={promise:"Обещание",thread:"Сюжетная линия",fact:"Факт мира"};
    const esc=x=>this.esc(String(x??""));
    const jump=i=>'<button data-onclick="journalJump" data-arg="'+Number(i)+'">№ '+(Number(i)+1)+'</button>';
    const html='<div class="book-actions"><input data-search placeholder="История, знания, кодекс, задания…" aria-label="Поиск по партии">'+
      '<button class="primary" data-onclick="journalSearch">Найти</button></div><div data-results></div>'+
      '<details open><summary>Что было раньше · ход '+j.turn+'</summary><p>'+esc(j.recap).replace(/\n/g,"<br>")+'</p></details>'+
      '<details><summary>Закладки · '+j.marks.length+'</summary>'+j.marks.map(i=>'<p>'+jump(i)+" "+esc(this.game.messages[i]?.content?.slice(0,100))+
      ' <button data-onclick="journalMark" data-arg="'+i+'">Снять</button></p>').join("")+'</details>'+
      '<details><summary>Итоги последних ходов</summary>'+j.changes.map(c=>'<p>'+jump(c.index)+' Здоровье '+esc(c.hp)+' · опыт '+esc(c.xp)+' · золото '+esc(c.gold)+
      ' · '+esc([...(c.items||[]),...(c.quests||[])].join(", "))+'</p>').join("")+'</details>'+
      '<h3>Записать в дневник</h3><div class="book-grid"><label class="book-field">Вид<select data-entry="kind"><option value="promise">Обещание</option>'+
      '<option value="thread">Сюжетная линия</option><option value="fact">Подтверждённый факт</option></select></label>'+
      '<label class="book-field">Название<input data-entry="title" maxlength="80"></label><label class="book-field">Через сколько ходов<input type="number" min="0" max="99999" data-entry="due" placeholder="Без срока"></label></div>'+
      '<textarea data-entry="text" maxlength="500" placeholder="Что мастер должен помнить?" aria-label="Содержание"></textarea>'+
      '<div class="book-actions"><button class="primary" data-onclick="journalAdd">Записать</button><small>Подтверждённые факты обновят канон при завершении партии.</small></div>'+
      '<div class="book-grid">'+j.entries.map(e=>'<div class="book-card"><small>'+esc(kinds[e.kind])+' · ход '+esc(e.turn)+' · '+esc(new Date(e.ts).toLocaleDateString("ru-RU"))+'</small>'+
      '<h3>'+esc(e.title)+'</h3><p>'+esc(e.text)+'</p><b>'+(e.done?"Закрыто":e.due?(e.due<=j.turn?"Срок наступил":"К ходу "+esc(e.due)):"Открыто")+'</b>'+
      '<div class="book-actions"><button data-onclick="journalDone" data-arg="'+esc(e.id)+'">'+(e.done?"Вернуть":"Закрыть")+'</button>'+
      '<button data-onclick="journalRemove" data-arg="'+esc(e.id)+'">Удалить</button></div></div>').join("")+'</div>';
    const body=this.openBook("Дневник партии",html);
    $("input[data-search]",body).addEventListener("keydown",ev=>{if(ev.key==="Enter") this.journalSearch();});
  },
};
