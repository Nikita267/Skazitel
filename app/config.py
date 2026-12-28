"""Конфигурация приложения. При первом запуске создаётся config.json рядом с проектом.

Бэкенд инференса — KoboldCpp (порт 5001): текст через OpenAI-совместимый /v1,
картинки через A1111-совместимый /sdapi/v1. Подойдётся и Ollama (:11434/v1) для текста.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config.json"

# Версия приложения: поднимается stack/make_release.py (релиз тегом v*),
# видна в меню игры и в GET /api/settings
APP_VERSION = "2.7.0"


@dataclass
class Config:
    # --- Инференс (KoboldCpp) ---
    # Порт движка — в одном месте: __post_init__ перестраивает адреса ниже,
    # пока они не переопределены на что-то своё; батники и stack/gen.py
    # читают отсюда же (правило «порты не размазаны по проекту»)
    service_port: int = 0  # необязательный второй локальный движок для коротких ролей
    engine_port: int = 5001
    llm_base_url: str = "http://127.0.0.1:5001/v1"      # OpenAI-совместимый API
    sd_base_url: str = "http://127.0.0.1:5001"          # A1111-совместимый /sdapi/v1
    llm_model: str = "qwen3-30b-a3b-q4_k_m"  # информативное поле
    llm_temperature: float = 0.85
    llm_max_context: int = 16384

    # --- Провайдеры генерации: local | external | hybrid ---
    # local    — только локальный KoboldCpp (токены не нужны)
    # external — только внешний OpenAI-совместимый API
    # hybrid   — сначала приоритетный, при сбое (нет ответа, ошибка, цензура у
    #            картинок) запрос автоматически уходит второму
    # Ключи хранятся ТОЛЬКО в памяти процесса (из UI) или в переменных окружения;
    # в config.json их нет.
    llm_provider: str = "local"              # текст («мастер»)
    hybrid_text_primary: str = "external"    # кто первый в hybrid: local | external
    external_base_url: str = ""              # напр. "https://api.openai.com/v1"
    external_model: str = ""                 # напр. "gpt-4o-mini"
    external_kind: str = "openai"            # openai | openrouter — диалект внешнего API
    api_key_env: str = "SKAZITEL_LLM_KEY"
    external_text_timeout: float = 180.0     # сек: дольше — считаем сбоем и делаем фолбэк
    # Расход внешней ветки (app/usage.py): цены — в любой одной валюте, как у сервиса
    external_price_in: float = 0.0           # входные токены мастера, за 1 млн
    external_price_out: float = 0.0          # выходные токены мастера, за 1 млн
    external_daily_limit: float = 0.0        # общий потолок на день (текст + картинки); 0 — лимита нет
    # Внешняя модель ответила «не могу помочь» с кодом 200 — узнать отказ по первым
    # словам (эвристика, app/llm.py: refusal_opener) и перепоручить запасной ветке
    external_refusal_fallback: bool = False
    # Журнал запросов к модели (app/llmlog.py): последний промпт и ответ каждой роли —
    # только в памяти процесса; выключен, пока игрок не включит галочку
    llm_log: bool = False

    image_provider: str = "local"            # картинки («художник»)
    hybrid_image_primary: str = "external"   # кто первый в hybrid
    image_ext_base_url: str = ""             # OpenAI-совместимый /images/generations
    image_ext_model: str = ""                # напр. "gpt-image-1", "dall-e-3"
    image_ext_kind: str = "openai"           # openai | openrouter
    image_ext_size: str = "1024x1024"        # размер у внешнего API
    image_ext_key_env: str = "SKAZITEL_IMG_KEY"
    external_image_timeout: float = 240.0
    image_ext_price: float = 0.0             # картинка внешнего художника, за штуку

    # --- Картинки: авто-портреты новых НПС ---
    auto_npc_portraits: bool = True

    # --- Изображения: стиль = параметры под загруженную в KC SD-модель ---
    # zimage | qwen | pony (должен совпадать с конфигом run_kobold.bat)
    image_style: str = "zimage"
    image_width: int = 1024
    image_height: int = 1024

    # --- Сервер приложения ---
    host: str = "127.0.0.1"
    port: int = 8431

    # --- Пути ---
    saves_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "saves")

    def __post_init__(self) -> None:
        self.saves_dir.mkdir(parents=True, exist_ok=True)
        # смена engine_port в одном месте тянет за собой адреса движка —
        # но только пока те не были переопределены на сторонние сервисы
        if self.engine_port != 5001:
            for attr, suffix in (("llm_base_url", "/v1"), ("sd_base_url", "")):
                cur = getattr(self, attr).rstrip("/")
                if cur in (f"http://127.0.0.1:5001{suffix}",
                           f"http://127.0.0.1:{self.engine_port}{suffix}"):
                    setattr(self, attr, f"http://127.0.0.1:{self.engine_port}{suffix}")


def load_config() -> Config:
    cfg = Config()
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for key, value in data.items():
                if hasattr(cfg, key):
                    if key.endswith("_dir"):
                        setattr(cfg, key, Path(value))
                    else:
                        setattr(cfg, key, value)
        except Exception as exc:  # повреждённый конфиг — используем дефолты
            print(f"[config] не удалось прочитать {CONFIG_PATH}: {exc}")
    cfg.__post_init__()
    return cfg


def save_config(cfg: Config) -> None:
    data = {k: (str(v) if isinstance(v, Path) else v) for k, v in asdict(cfg).items()}
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)  # атомарная замена, как у сейвов


config = load_config()
