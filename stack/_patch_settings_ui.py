# -*- coding: utf-8 -*-
"""Патч UI: кнопка Настройки на меню + модалка с диагностикой и провайдером."""
from pathlib import Path

# ===== index.html =====
p = Path(__file__).resolve().parent.parent / "app" / "static" / "index.html"
t = p.read_text(encoding="utf-8")

t = t.replace(
    '''    <div style="display:flex; gap:10px; justify-content:center; margin-top:16px">
      <button class="primary" onclick="ui.showSetup()">⚔ Новая партия</button>
      <button onclick="ui.checkStatus()">Проверить сервер</button>
    </div>''',
    '''    <div style="display:flex; gap:10px; justify-content:center; margin-top:16px">
      <button class="primary" onclick="ui.showSetup()">⚔ Новая партия</button>
      <button onclick="ui.checkStatus()">Проверить сервер</button>
      <button onclick="ui.openSettings()">⚙ Настройки</button>
    </div>''')

t = t.replace(
    '''<div id="vn-overlay"''',
    '''<div id="settings-modal" onclick="if(event.target===this)ui.closeSettings()">
  <div class="settings-box">
    <h2>⚙ Настройки</h2>

    <h3>Диагностика</h3>
    <div class="diag-row">
      <button onclick="ui.diag('server')">Проверить сервер</button>
      <span class="diag-out" id="diag-server"></span>
    </div>
    <div class="diag-row">
      <button onclick="ui.diag('llm')">Проверить API мастера</button>
      <span class="diag-out" id="diag-llm"></span>
    </div>
    <div class="diag-row">
      <button onclick="ui.diag('sd')">Проверить API художника</button>
      <span class="diag-out" id="diag-sd"></span>
    </div>
    <img id="diag-preview" class="diag-preview" style="display:none">

    <h3>Мастер (текстовая модель)</h3>
    <div class="prov-switch">
      <label><input type="radio" name="prov" value="local" onchange="ui.provSwitch('local')"> Локально (KoboldCpp, без токенов)</label>
      <label><input type="radio" name="prov" value="external" onchange="ui.provSwitch('external')"> Внешний API (OpenAI-совместимый)</label>
    </div>
    <div id="prov-external" style="display:none; flex-direction:column; gap:8px; margin-top:8px">
      <input id="set-base-url" placeholder="Base URL, напр. https://api.openai.com/v1">
      <input id="set-model" placeholder="Модель, напр. gpt-4o-mini">
      <input id="set-api-key" type="password" placeholder="API-ключ (хранится только в памяти сервера)">
      <div class="notehint">ключ не записывается в config.json; после перезапуска введите снова (или задайте переменную окружения SKAZITEL_LLM_KEY)</div>
    </div>
    <div style="margin-top:10px; display:flex; gap:8px">
      <button class="primary" onclick="ui.applyProvider()">Применить и проверить</button>
      <span class="diag-out" id="prov-out"></span>
    </div>

    <h3>Художник (картинки)</h3>
    <div class="set-row"><span>Стиль модели:</span>
      <select id="set-image-style">
        <option value="zimage">zimage — Z-Image (по умолчанию)</option>
        <option value="qwen">qwen — Qwen-Image 2.1</option>
        <option value="pony">pony — Pony V6 XL</option>
      </select>
    </div>
    <div class="set-row"><span>Размер:</span>
      <select id="set-image-size">
        <option value="1024x1024">1024 × 1024 (квадрат)</option>
        <option value="832x1216">832 × 1216 (портрет)</option>
        <option value="1216x832">1216 × 832 (сцена)</option>
      </select>
    </div>
    <label class="autolabel" style="margin-top:6px"><input type="checkbox" id="set-npc"> Авто-портреты новых НПС</label>

    <h3>Прочее</h3>
    <div class="set-row"><span>Креативность мастера (по умолчанию):</span>
      <input id="set-temp" type="number" step="0.05" min="0.1" max="1.5" style="width:80px">
    </div>
    <label class="autolabel" style="margin-top:6px"><input type="checkbox" id="set-autoscroll"> Автопрокрутка чата</label>
    <div style="margin-top:6px"><button class="mini" onclick="localStorage.clear(); ui.toast('Локальные настройки браузера сброшены')">Сбросить настройки браузера</button></div>

    <div style="margin-top:16px; display:flex; justify-content:flex-end; gap:8px">
      <button class="primary" onclick="ui.saveSettings()">Сохранить</button>
      <button onclick="ui.closeSettings()">Закрыть</button>
    </div>
  </div>
</div>
<div id="vn-overlay"''')

p.write_text(t, encoding="utf-8")

# ===== style.css =====
p = Path(__file__).resolve().parent.parent / "app" / "static" / "style.css"
t = p.read_text(encoding="utf-8")
t += """

/* модалка настроек */
#settings-modal { position: fixed; inset: 0; z-index: 80; display: none;
  background: rgba(5,6,9,.8); overflow-y: auto; padding: 30px 16px; }
#settings-modal.open { display: block; }
.settings-box { max-width: 640px; margin: 0 auto; background: var(--bg2);
  border: 1px solid var(--border); border-radius: 14px; padding: 26px 30px; }
.settings-box h2 { color: var(--gold); margin-bottom: 12px; }
.settings-box h3 { color: var(--gold); font-size: 15px; margin: 18px 0 8px;
  border-bottom: 1px solid var(--border); padding-bottom: 4px; }
.diag-row { display: flex; align-items: center; gap: 10px; margin: 6px 0; }
.diag-row button { min-width: 210px; }
.diag-out { font-size: 13px; color: var(--muted); }
.diag-out.ok { color: var(--green); }
.diag-out.err { color: #d38b7b; }
.diag-preview { display: block; width: 192px; border-radius: 8px;
  border: 1px solid var(--border); margin: 8px 0; }
.prov-switch { display: flex; flex-direction: column; gap: 6px; font-size: 14px; }
.prov-switch label { display: flex; gap: 8px; align-items: center; cursor: pointer; }
.prov-switch input { width: auto; }
.set-row { display: flex; align-items: center; gap: 10px; margin: 6px 0; font-size: 14px; }
.set-row select, .set-row input { flex: 1; }
"""
p.write_text(t, encoding="utf-8")
print("index+css ок")
