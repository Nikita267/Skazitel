# -*- coding: utf-8 -*-
"""Журнал запросов к модели: последний промпт и ответ каждой роли — чтобы настраивать
промпты не вслепую.

Выключен по умолчанию (config.llm_log). Живёт только в памяти процесса: на диск не
пишется, после перезапуска пуст; снятие галочки очищает журнал — текст партии не
остаётся в памяти. По роли хранится один последний вызов (со счётчиками: сколько раз
звали, сколько сбоев), длинные промпт и ответ обрезаются до предела. Роль подписывает
вызывающий код (role=... у chat_stream / chat_json); подписи берутся из каталога
промптов (app/prompts.py), у служебных вызовов — свои.
"""
from __future__ import annotations

import time
from typing import Any

from .config import config

KEEP_PROMPT = 20_000     # знаков на одно сообщение промпта
KEEP_ANSWER = 6_000      # знаков на ответ
OWN_TITLES = {"russify": "Русификация названий", "diag": "Проверка API мастера"}


def role_title(role: str) -> str:
    """Человеческая подпись роли: из каталога промптов, у служебных — своя."""
    from .prompts import ROLES   # здесь, а не на старте: промпты нужны только для подписи
    return ROLES.get(role, {}).get("name") or OWN_TITLES.get(role) or role or "без роли"


def _role_order(role: str) -> tuple[int, str]:
    from .prompts import ROLES
    keys = list(ROLES)
    return (keys.index(role) if role in keys else len(keys)), role


class LLMLog:
    """Один экземпляр на процесс (`llm_log`); все обращения — из петли событий."""

    def __init__(self) -> None:
        self._latest: dict[str, dict[str, Any]] = {}
        self._seq = 0

    def add(self, role: str, messages: list[dict[str, Any]] | None, answer: str = "", *,
            provider: str | None = None, model: str | None = None, seconds: float = 0.0,
            error: str = "") -> None:
        """Записать последний вызов роли (заменяет прежний). Выключен — ничего не делает."""
        if not config.llm_log:
            return
        kept: list[dict[str, str]] = []
        prompt_chars = 0
        truncated = False
        for msg in messages or []:
            if not isinstance(msg, dict):
                continue
            content = str(msg.get("content") or "")
            prompt_chars += len(content)
            truncated = truncated or len(content) > KEEP_PROMPT
            kept.append({"role": str(msg.get("role") or ""), "content": content[:KEEP_PROMPT]})
        text = str(answer or "")
        truncated = truncated or len(text) > KEEP_ANSWER
        prev = self._latest.get(role) or {}
        self._seq += 1
        self._latest[role] = {
            "id": self._seq, "role": role, "title": role_title(role), "ts": time.time(),
            "provider": provider, "model": model, "seconds": round(float(seconds), 3),
            "ok": not error, "error": str(error or "")[:400],
            "calls": int(prev.get("calls") or 0) + 1,   # сколько раз звали роль с момента включения/очистки
            "fail": int(prev.get("fail") or 0) + (1 if error else 0),
            "truncated": truncated, "prompt_chars": prompt_chars, "answer_chars": len(text),
            "messages": kept, "answer": text[:KEEP_ANSWER],
        }

    def entries(self) -> list[dict[str, Any]]:
        """Последний вызов каждой роли — в порядке каталога; без текста (его забирают по id)."""
        return [{k: v for k, v in self._latest[role].items() if k not in ("messages", "answer")}
                for role in sorted(self._latest, key=_role_order)]

    def get(self, entry_id: int) -> dict[str, Any] | None:
        """Запись целиком, с промптом и ответом; None — такой нет (вытеснен или очищен)."""
        for entry in self._latest.values():
            if entry["id"] == entry_id:
                return {**entry, "messages": [dict(m) for m in entry["messages"]]}
        return None

    def clear(self) -> None:
        self._latest.clear()


llm_log = LLMLog()
