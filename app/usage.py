# -*- coding: utf-8 -*-
"""Расход внешней ветки за день и дневной потолок.

Считаются только платные обращения: токены внешнего мастера (usage ответа API;
нет usage — оценка по знакам) и картинки внешнего художника. Локальная ветка
бесплатна и в счёт не попадает. Счёт ведётся за календарный день на машине
игрока и хранится в saves/usage.json — перезапуск сервера его не сбрасывает;
история держится KEEP_DAYS дней. Цены и лимит — в настройках (app/config.py):
external_price_in / external_price_out за 1 млн токенов, image_ext_price за
картинку, external_daily_limit — общий потолок на день (0 — лимита нет).
Без цен стоимость не считается, лимит по деньгам не срабатывает.

Исчерпанный лимит убирает внешнюю ногу из provider_chain (app/llm.py): запросы
идут локальной ветке, а движок возвращает локальную модель — как при любом
возврате к локальной ветке. Об этом игрок узнаёт один раз за день (cap_notice).

Здесь же статистика веток (ключ stats в том же файле): сколько раз ответила каждая
ветка мастера и художника, сколько сбоев и отказов, среднее время ответа ветки,
сколько раз сработала запасная. В отличие от расхода в полночь не обнуляется —
копится до сброса (stat_reset). Время считается самой ветки: ожидание сбойной
не приписывается той, что выручила.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from .config import config

KEEP_DAYS = 31            # сколько дней истории держим в файле
MILLION = 1_000_000


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _empty_day() -> dict[str, Any]:
    return {"text": {"in": 0, "out": 0}, "image": {"n": 0}}


def _count(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _seconds(value: Any) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


def _empty_stats() -> dict[str, Any]:
    leg = {"ok": 0, "fail": 0, "refused": 0, "sec": 0.0}
    return {"since": _today(), "fallbacks": {"text": 0, "image": 0},
            "text": {"local": dict(leg), "external": dict(leg)},
            "image": {"local": dict(leg), "external": dict(leg)}}


def _money(value: float) -> str:
    """Деньги без хвоста нулей: 0.000254 -> «0.000254», 4.0 -> «4», 12.5 -> «12.5»."""
    text = f"{value:.6f}" if value < 0.01 else f"{value:.4f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


class Usage:
    """Один экземпляр на процесс (`usage`); все обращения — из петли событий.

    Файл читается лениво и только один раз для каждого пути (saves_dir в тестах
    уводят во временный каталог), запись — атомарная, как у сейвов. Сбой записи
    или битый файл не роняют ход: счётчик начинает заново.
    """

    def __init__(self) -> None:
        self._data: dict[str, Any] | None = None
        self._from: Path | None = None
        self._pruned_for = ""   # в какой день история последний раз подрезалась

    # --- хранение ---
    def _path(self) -> Path:
        return Path(config.saves_dir) / "usage.json"

    def _load(self) -> dict[str, Any]:
        path = self._path()
        if self._data is None or self._from != path:
            self._from = path
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded = None
            self._data = loaded if isinstance(loaded, dict) else {}
            self._pruned_for = ""
        data = self._data
        if not isinstance(data.get("days"), dict):
            data["days"] = {}
        return data

    def _save(self) -> None:
        data = self._data
        if data is None:
            return
        path = self._path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass   # расход посчитан в памяти; ход счётчик не роняет

    def reset(self) -> None:
        """Забыть загруженное — следующее обращение перечитает файл (тесты)."""
        self._data, self._from = None, None

    # --- день ---
    def _day(self) -> dict[str, Any]:
        data = self._load()
        key = _today()
        days: dict[str, Any] = data["days"]
        day = days.get(key)
        if not isinstance(day, dict):
            day = _empty_day()
            days[key] = day
        for name, fields in (("text", ("in", "out")), ("image", ("n",))):
            bucket = day.get(name)
            if not isinstance(bucket, dict):
                bucket = day[name] = {}
            for field in fields:
                bucket[field] = _count(bucket.get(field, 0))
        if self._pruned_for != key:   # новый день (или первый запуск): историю подрезаем
            self._pruned_for = key
            for old in sorted(k for k in days if k != key)[:-KEEP_DAYS]:
                del days[old]
        return day

    def add_text(self, prompt_tokens: int, completion_tokens: int) -> None:
        """Записать одну оплаченную попытку внешнего мастера (точную или оценку)."""
        if prompt_tokens <= 0 and completion_tokens <= 0:
            return
        text = self._day()["text"]
        text["in"] += _count(prompt_tokens)
        text["out"] += _count(completion_tokens)
        self._save()

    def add_image(self, n: int = 1) -> None:
        self._day()["image"]["n"] += _count(n)
        self._save()

    def today(self) -> dict[str, Any]:
        day = self._day()
        return {"date": _today(), "text": dict(day["text"]), "image": dict(day["image"])}

    def cost(self) -> float:
        """Стоимость сегодняшнего расхода по ценам из настроек."""
        day = self._day()
        return ((day["text"]["in"] * config.external_price_in
                 + day["text"]["out"] * config.external_price_out) / MILLION
                + day["image"]["n"] * config.image_ext_price)

    def capped(self) -> bool:
        limit = config.external_daily_limit
        return limit > 0 and self.cost() >= limit

    def cap_notice(self) -> str:
        """Текст уведомления об исчерпанном лимите — один раз за день.

        '' — лимит не исчерпан либо сегодня уже сообщали: ход зовёт на каждом
        ответе, а игроку достаточно одного уведомления.
        """
        if not self.capped():
            return ""
        data = self._load()
        key = _today()
        if data.get("capped_notified") == key:
            return ""
        data["capped_notified"] = key
        self._save()
        return (f"Дневной лимит внешнего API исчерпан (потрачено {_money(self.cost())} "
                f"из {_money(config.external_daily_limit)}) — до завтра отвечает локальная модель.")

    def snapshot(self) -> dict[str, Any]:
        """Всё, что показывают настройки: расход за день, цена, лимит."""
        return {**self.today(), "cost": self.cost(), "limit": config.external_daily_limit,
                "capped": self.capped(),
                "prices": {"in": config.external_price_in, "out": config.external_price_out,
                           "image": config.image_ext_price}}

    # --- статистика веток ---
    def _stats(self) -> dict[str, Any]:
        """Счётчики веток с нормализацией: битый файл начинает счёт с нуля."""
        data = self._load()
        stats = data.get("stats")
        if not isinstance(stats, dict):
            stats = data["stats"] = _empty_stats()
        fallbacks = stats.get("fallbacks")
        if not isinstance(fallbacks, dict):
            stats["fallbacks"] = fallbacks = {}
        for kind in ("text", "image"):
            bucket = stats.get(kind)
            if not isinstance(bucket, dict):
                stats[kind] = bucket = {}
            fallbacks[kind] = _count(fallbacks.get(kind, 0))
            for prov in ("local", "external"):
                leg = bucket.get(prov)
                if not isinstance(leg, dict):
                    bucket[prov] = leg = {}
                for field in ("ok", "fail", "refused"):
                    leg[field] = _count(leg.get(field, 0))
                leg["sec"] = _seconds(leg.get("sec", 0.0))
        if not isinstance(stats.get("since"), str) or not stats["since"]:
            stats["since"] = _today()
        return stats

    def stat_call(self, kind: str, answered: str | None, failed: list[str], fallback: bool = False,
                  seconds: float = 0.0, refused: str | None = None) -> None:
        """Одно обращение к цепочке веток (text | image): кто ответил, кто не смог.

        Отказ — тоже сбой ветки (fail), отказы считаются отдельным счётчиком.
        Ответившая и одновременно сбойная ветка (обрыв после первых токенов) —
        только сбой: ответом не считается. Запасная сработала, если ответила
        не первая ветка цепочки."""
        stats = self._stats()
        for prov in failed:
            if prov in stats[kind]:
                stats[kind][prov]["fail"] += 1
        if refused and refused in stats[kind]:
            stats[kind][refused]["refused"] += 1
        if answered and answered not in failed and answered in stats[kind]:
            leg = stats[kind][answered]
            leg["ok"] += 1
            leg["sec"] += _seconds(seconds)
            if fallback:
                stats["fallbacks"][kind] += 1
        self._save()

    def stats_view(self) -> dict[str, Any]:
        """Статистика для настроек: по ветке — ответы, сбои, отказы, среднее время."""
        stats = self._stats()
        out: dict[str, Any] = {"since": stats["since"], "fallbacks": dict(stats["fallbacks"])}
        for kind in ("text", "image"):
            out[kind] = {}
            for prov, leg in stats[kind].items():
                out[kind][prov] = {"ok": leg["ok"], "fail": leg["fail"], "refused": leg["refused"],
                                   "avg": round(leg["sec"] / leg["ok"], 1) if leg["ok"] else 0.0}
        return out

    def stat_reset(self) -> dict[str, Any]:
        """Статистика — с чистого листа; расход за день в том же файле не трогается."""
        self._load()["stats"] = _empty_stats()
        self._save()
        return self.stats_view()


usage = Usage()
