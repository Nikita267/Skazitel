"use strict";
// Те же ходы новеллы. Переключение реплик не создаёт действий за игрока.
const immersionScreen = {
  openImmersion() {
    if (!this._vnTurns().length) return this.openVN();
    this._stopAudio?.();
    this._cinema = {frame:null, seq:0, voices:false, auto:false, cast:new Map()};
    $("#im-auto").checked = $("#im-voice").checked = false;
    $("#im-panel").hidden = false;
    $("#vn-overlay").classList.add("cinema");
    this.openVN();
  },
  immersionFrame(msg) {
    const c = this._cinema;
    if (!c) return;
    const key = [msg.ts, this._vnBack, msg.content].join("|");
    if (key !== c.frame) {
      c.frame = key;
      c.at = 0;
      c.parts = String(msg.content || "").split(/\n+/).map(s => s.trim()).filter(Boolean).map(s => {
        const speaker = s.match(/^(?:[-–—]\s*)?\*{0,2}([\p{L}][\p{L}\d .'-]{0,38}?)\*{0,2}\s*:\*{0,2}\s*(.+)$/u);
        if (speaker) return {who:speaker[1], line:speaker[2]};
        const prose = s.match(/^[-—–]\s*(.+?)\s*[-—–]\s*(?:сказал[аи]?|ответил[аи]?|крикнул[аи]?|прошептал[аи]?|спросил[аи]?)\s+([А-ЯЁ][а-яё-]+)/u);
        return {who:prose?.[2] || (s.startsWith("—") ? "Собеседник" : "Рассказчик"), line:s};
      });
      if (!c.parts.length) c.parts.push({who:"Рассказчик",line:"…"});
      this.immersionStep(0);
    } else {
      this.renderRich($("#vn-text"), c.parts[c.at].line);
    }
  },
  immersionPortrait(who) {
    const g = this.game, match = name => name?.toLowerCase() === who.toLowerCase();
    const card = (g.lore || []).find(e => match(String(e.title || "").split(/\s*[,—(]|\s+-\s+/)[0].trim()));
    const file = card?.portrait || (match(g.companion?.name) && g.companion.portrait) ||
      (match(g.character?.name) && (g.images || []).find(i=>i.mode==="portrait")?.file);
    return file && /^[a-zA-Z0-9_-]+\.(png|webp|jpe?g)$/i.test(file) ? "/images/"+g.id+"/"+file : "";
  },
  immersionStep(delta) {
    const c = this._cinema;
    if (!c) return;
    const at = c.at + Number(delta);
    if (at >= c.parts.length) {
      if (this._vnBack > 0) this.vnNext();
      else this.immersionAuto(false);
      return;
    }
    if (at < 0) return;
    c.at = at;
    const {who,line} = c.parts[at], face = $("#im-face"), src = this.immersionPortrait(who);
    const mood = /ш[её]пот|тихо|шепч|…/i.test(line) ? "тихо" : /!/.test(line) ? "решительно" :
      /\?/.test(line) ? "вопросительно" : /улыб|сме[хя]|радост/i.test(line) ? "радостно" : "спокойно";
    if (src) face.src = src;
    else face.removeAttribute("src");
    face.hidden = !src;
    face.onerror = () => { face.hidden = true; };
    $("#im-speaker").textContent = who+" · "+mood;
    $("#im-count").textContent = (at+1)+" / "+c.parts.length;
    $("#im-back").disabled = !at;
    $("#im-next").disabled = at+1===c.parts.length && !this._vnBack;
    const box = $("#vn-text");
    this.renderRich(box,line);
    box.scrollTop = 0;
    if (!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)
      box.animate?.([{opacity:0.35,transform:"translateY(5px)"},{opacity:1,transform:"translateY(0)"}],{duration:280});
    this.immersionRead(who,line,mood);
  },
  immersionVoices() { return !!this._cinema?.voices; },
  immersionVoice(on) {
    if (!this._cinema) return;
    if (on && (!window.speechSynthesis || !window.SpeechSynthesisUtterance)) {
      this.toast("Синтез речи недоступен в этом браузере","info");
      on = false;
    }
    this._cinema.voices = $("#im-voice").checked = on;
    this.immersionStep(0);
  },
  immersionAuto(on) {
    if (!this._cinema) return;
    this._cinema.auto = $("#im-auto").checked = on;
    this.immersionStep(0);
  },
  immersionRead(who,line,mood) {
    const c = this._cinema, seq = ++c.seq, synth = window.speechSynthesis;
    clearTimeout(c.timer);
    synth?.cancel();
    if (this.busy) return;
    const advance = delay => {
      if (c !== this._cinema || seq !== c.seq || !c.auto) return;
      clearTimeout(c.timer);
      c.timer = setTimeout(() => {
        if (c === this._cinema && seq === c.seq && !this.busy) this.immersionStep(1);
      },delay);
    };
    const wait = Math.max(2200,line.length * 68);
    if (!c.voices) return advance(wait);
    const speech = new window.SpeechSynthesisUtterance(line.replace(/[*_#~]/g,""));
    speech.lang = "ru-RU";
    const voices = synth.getVoices().filter(v => /^ru/i.test(v.lang) && v.localService);
    if (!c.cast.has(who)) c.cast.set(who,c.cast.size);
    const n = c.cast.get(who);
    if (voices.length) speech.voice = voices[n % voices.length];
    speech.rate = mood === "тихо" ? .84 : mood === "решительно" ? 1.08 : .97;
    speech.pitch = [1,.87,1.12,.96][n%4] + (mood === "вопросительно" ? .08 : 0);
    speech.onend = () => advance(450);
    speech.onerror = () => advance(wait);
    advance(wait*2+6000);
    synth.speak(speech);
  },
  pauseImmersion() {
    if (!this._cinema) return;
    this._cinema.seq++;
    clearTimeout(this._cinema.timer);
    window.speechSynthesis?.cancel();
  },
  stopImmersion() {
    if (!this._cinema) return;
    this.pauseImmersion();
    this._cinema = null;
    this.immersionSound("");
    $("#im-sound").value = "";
    $("#im-panel").hidden = true;
    $("#vn-overlay").classList.remove("cinema");
    if (document.fullscreenElement === $("#vn-overlay")) document.exitFullscreen?.();
  },
  async immersionFull() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await $("#vn-overlay").requestFullscreen();
    } catch { this.toast("Полный экран недоступен","info"); }
  },
  immersionSound(kind) {
    this._ambience?.close();
    this._ambience = null;
    if (!kind || !this._cinema) return;
    // Шум с разными полосами частот и огибающими. Нет фоновых загрузок.
    const options = {rain:[2600,0.07], forest:[640,0.1], inn:[350,0.14], battle:[180,0.2]};
    if (!options[kind]) return;
    try {
      const ctx = this._ambience = new (window.AudioContext || window.webkitAudioContext)();
      const noise = ctx.createBuffer(1,ctx.sampleRate*6,ctx.sampleRate);
      const data = noise.getChannelData(0);
      let wind = 0;
      for (let i=0; i<data.length; i++) {
        const t = i/ctx.sampleRate;
        if (Math.random() < .00012) wind = Math.random();
        const amp = kind==="rain" ? .7 + .3*wind : kind==="forest" ? .55 + .4*Math.sin(t*Math.PI/3) :
          kind==="battle" ? .08+Math.exp(-18*(t%.75)) + wind*.3 : .28+.7*wind;
        data[i] = (2*Math.random()-1)*amp;
      }
      const source = ctx.createBufferSource(), filter = ctx.createBiquadFilter(), gain = ctx.createGain();
      source.buffer = noise;
      source.loop = true;
      filter.type = "bandpass";
      filter.frequency.value = options[kind][0];
      filter.Q.value = kind==="inn" ? 1.6 : .5;
      gain.gain.value = options[kind][1];
      source.connect(filter).connect(gain).connect(ctx.destination);
      source.start();
    } catch {
      this._ambience?.close();
      this._ambience = null;
      $("#im-sound").value = "";
      this.toast("Звук окружения недоступен","info");
    }
  },
};
