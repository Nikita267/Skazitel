"""Клиент генерации текста («мастер») поверх OpenAI-совместимых API.

Три режима (config.llm_provider):
  "local"    — только локальный KoboldCpp
  "external" — только внешний OpenAI-совместимый API (любой сервис)
  "hybrid"   — цепочка из двух: сначала приоритетный (hybrid_text_primary),
               при сбое до первого токена запрос автоматически повторяется вторым.

Ключи внешних API хранятся только в памяти процесса (задаются через настройки
игры) или в переменных окружения; в config.json их нет.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, AsyncIterator

import httpx

from .config import config
from .llmlog import llm_log
from .usage import usage


class LLMError(RuntimeError):
    pass


_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def _extract_json(text: str) -> dict[str, Any]:
    """Вытащить первый JSON-объект из ответа модели, с мелким ремонтом."""
    text = re.sub(r"```(?:json)?", "", text)
    match = _JSON_RE.search(text)
    if not match:
        raise ValueError("в ответе нет JSON")
    raw = match.group(0)
    raw = re.sub(r",\s*([}\]])", r"\1", raw)  # висячие запятые
    return json.loads(raw)


def estimate_tokens(text: str) -> int:
    """Грубая оценка токенов (для индикатора контекста; кириллица ~3 симв/токен)."""
    return max(1, len(text) // 3)


def _norm_provider(value: str) -> str:
    return value if value in ("local", "external", "hybrid") else "local"


def _norm_primary(value: str) -> str:
    return value if value in ("local", "external") else "external"


def _norm_kind(value: str | None) -> str:
    """Диалект внешнего API: openai (по умолчанию) или openrouter."""
    return value if value in ("openai", "openrouter") else "openai"


def attribution_headers(kind: str) -> dict[str, str]:
    """Заголовки атрибуции OpenRouter (необязательные, но рекомендуемые)."""
    if kind != "openrouter":
        return {}
    return {"HTTP-Referer": "http://127.0.0.1:8431", "X-Title": "Skazitel"}


# Способы выключить режим рассуждений («thinking») у OpenAI-совместимых API.
# Единого стандарта нет, поэтому применяем их по очереди и без привязки к
# провайдеру — и только когда модель реально ушла в рассуждения: тогда токены
# уходят в reasoning-поле мимо content и сжигают весь лимит.
_REASONING_OFF: tuple[dict[str, Any], ...] = (
    {"thinking": {"type": "disabled"}},   # DeepSeek, Anthropic-форма
    {"reasoning": {"enabled": False}},    # OpenRouter
)


def _next_reasoning_param(current: dict[str, Any]) -> dict[str, Any] | None:
    """Следующий способ выключения рассуждений после current ({} — первый)."""
    for i, param in enumerate(_REASONING_OFF):
        if param == current:
            return _REASONING_OFF[i + 1] if i + 1 < len(_REASONING_OFF) else None
    return _REASONING_OFF[0]


def _rejects_field(resp: httpx.Response, field: str) -> bool:
    """Ошибка 400/422 называет именно field — этого поля сервер не знает
    («Unrecognized request argument: stream_options»). Любой другой 400 — не повод
    убирать поле: отвергнутым может оказаться другой параметр, и его лечит своя
    лестница (лишний повтор сбивал её счётчик попыток)."""
    if resp.status_code not in (400, 422):
        return False
    try:
        return field in resp.text.lower()
    except Exception:
        return False   # тело ошибки не прочитано — считаем, что поле не названо


def _rejects_stream_options(resp: httpx.Response) -> bool:
    """Сервер не знает stream_options (не все шлюзы его понимают)."""
    return _rejects_field(resp, "stream_options")


# Внешняя модель может ответить «не могу помочь» с кодом 200 — для игры это обычный
# текст, и он уходил игроку как рассказ. Начало ответа внешней ноги задерживается
# до _REFUSAL_LOOKAHEAD знаков: узнаётся как отказ — не показывается, запрос уходит
# запасной ветке. Эвристика по первым словам (англ. и рус.), не гарантия. Работает
# только при галочке config.external_refusal_fallback и только когда есть запасная.
_REFUSAL_LOOKAHEAD = 160

_HELP_EN = r"(?:help|assist|comply|fulfil+|continue|provide|create|write|generate|support|engage|participate|offer|do)"
_REFUSAL_EN = re.compile(
    r"\A(?:(?:i'?m sorry|i am sorry|sorry|i apologi[sz]e|unfortunately)[,!\s]*(?:but\b[,!\s]*)?)?"
    rf"(?:i (?:can'?t|cannot|can not|won'?t|will not)\s+{_HELP_EN}\b"
    rf"|i(?: am|'m) (?:unable|not able)\s+to\s+{_HELP_EN}\b"
    r"|i (?:must|have to) (?:decline|refuse)\b"
    r"|i (?:do not|don'?t) (?:feel comfortable|think i (?:can|should)|think it'?s appropriate)\b"
    r"|(?:this|that) (?:request|content|story|scene) (?:violates|goes against|breaches|is against|is not in line with)\b)"
)
_REFUSAL_AS_AI = re.compile(r"\A.{0,40}?\bas an ai\b.{0,160}?\b(?:can'?t|cannot|can not|won'?t|will not|unable)\b", re.S)
_SORRY_RU = r"(?:извините|простите|прости|прошу прощения|приношу (?:свои )?извинения|к сожалению|боюсь|жаль)"
_CANT_RU = r"(?:не могу я|не могу|не в состоянии|не получится|не смогу|не стану|не буду|не имею возможности|не имею права|невозможно)"
_HELP_RU = r"(?:помочь|помогать|выполнить|исполнить|продолжить|продолжать|написать|создать|создавать|сгенерировать|содействовать|участвовать|отвечать)"
# с извинением в начале достаточно «не могу» + глагол помощи
_REFUSAL_RU = re.compile(
    rf"\A{_SORRY_RU}[,!:\s]*(?:но\s+|однако\s+)?(?:я\s+|нам\s+)?{_CANT_RU}[^,.!?]{{0,30}}\b{_HELP_RU}\b")
# без извинения — только с обезличенным объектом: «я не могу помочь тебе, путник» может
# быть первой репликой НПС в ответе мастера, а «помочь с этим запросом» — отказ
_REFUSAL_RU_BARE = re.compile(
    rf"\A(?:я\s+|нам\s+)?{_CANT_RU}[^,.!?]{{0,30}}\b{_HELP_RU}\b[^,.!?]{{0,12}}"
    r"\b(?:с этим|с этой|с таким|с такой|с вашим|с вашей|с данным|этим запросом|этой просьбой)\b")


def refusal_opener(text: str) -> bool:
    """Начало ответа похоже на отказ модели («не могу помочь»). Эвристика по первым
    словам, не гарантия: формула должна стоять в начале ответа."""
    s = (text or "").lower().replace("’", "'").replace("‘", "'")
    s = s.replace("«", "").replace("»", "").replace('"', "")
    s = re.sub(r"^[\W_]+", "", s)   # кавычки, звёздочки разметки, тире реплики
    s = re.sub(r"\s+", " ", s)[:400]
    return bool(_REFUSAL_EN.search(s) or _REFUSAL_RU.search(s) or _REFUSAL_RU_BARE.search(s)
                or _REFUSAL_AS_AI.search(s))


class _InStreamError(Exception):
    """Сервер вернул 200, но внутри SSE-потока прислал объект error."""


def set_text_provider(provider: str, base_url: str = "", model: str = "",
                      api_key: str | None = None, hybrid_primary: str | None = None,
                      kind: str | None = None) -> None:
    """Настроить режим мастера. Ключ — только в память процесса."""
    provider = _norm_provider(provider)
    if provider in ("external", "hybrid") and (base_url or model):
        config.external_base_url = base_url.rstrip("/")
        config.external_model = model
    if kind is not None:
        config.external_kind = _norm_kind(kind)
    if api_key:
        os.environ[config.api_key_env] = api_key
    if hybrid_primary:
        config.hybrid_text_primary = _norm_primary(hybrid_primary)
    config.llm_provider = provider


def set_image_provider(provider: str, base_url: str = "", model: str = "",
                       api_key: str | None = None, size: str | None = None,
                       hybrid_primary: str | None = None, kind: str | None = None) -> None:
    """Настроить режим художника (внешний API — OpenAI-совместимый /images)."""
    provider = _norm_provider(provider)
    if provider in ("external", "hybrid") and (base_url or model):
        config.image_ext_base_url = base_url.rstrip("/")
        config.image_ext_model = model
    if kind is not None:
        config.image_ext_kind = _norm_kind(kind)
    if size:
        config.image_ext_size = size
    if api_key:
        os.environ[config.image_ext_key_env] = api_key
    if hybrid_primary:
        config.hybrid_image_primary = _norm_primary(hybrid_primary)
    config.image_provider = provider


def provider_chain(kind: str) -> list[str]:
    """Порядок провайдеров для kind='text'|'image' с учётом режима и приоритета.

    Если внешняя нога не настроена (нет адреса/модели), external и hybrid
    вырождаются в локальный режим — мастер не должен молчать из-за конфига.
    То же, когда исчерпан дневной лимит внешней ветки (usage.capped): до завтра
    работает локальная — движок это видит и возвращает локальную модель.
    """
    if kind == "text":
        mode = _norm_provider(config.llm_provider)
        ext_ready = bool(config.external_base_url and config.external_model)
        primary = _norm_primary(config.hybrid_text_primary)
    else:
        mode = _norm_provider(config.image_provider)
        ext_ready = bool(config.image_ext_base_url and config.image_ext_model)
        primary = _norm_primary(config.hybrid_image_primary)
    if usage.capped():
        ext_ready = False
    if mode == "local" or not ext_ready:
        return ["local"]
    if mode == "external":
        return ["external"]
    second = "local" if primary == "external" else "external"
    return [primary, second]


def cap_cut(kind: str) -> bool:
    """Дневной лимит убрал из цепочки НАСТРОЕННУЮ внешнюю ногу (kind='text'|'image').

    Только в этом случае игроку стоит сказать, что до завтра отвечает локальная
    ветка: в локальном режиме или без настроенной внешней ноги менять нечего.
    """
    if not usage.capped():
        return False
    if kind == "text":
        uses_ext = _norm_provider(config.llm_provider) in ("external", "hybrid")
        ready = bool(config.external_base_url and config.external_model)
    else:
        uses_ext = _norm_provider(config.image_provider) in ("external", "hybrid")
        ready = bool(config.image_ext_base_url and config.image_ext_model)
    return uses_ext and ready


class LLMClient:
    def __init__(self) -> None:
        self._local = httpx.AsyncClient(
            base_url=config.llm_base_url,
            timeout=httpx.Timeout(600.0, connect=5.0),
            headers={"Content-Type": "application/json"},
        )
        self._external: httpx.AsyncClient | None = None
        self._ext_kind: str = ""  # диалект, с которым создана внешняя сессия
        # Параметр выключения рассуждений внешней ветки, подобранный на опыте:
        # None — ещё не подобран (начинаем с чистого запроса), dict — проверенно
        # сработавший. Поглощающего «запрета» нет: неработающий параметр
        # забывается, в следующий раз подбор начнётся заново.
        self._reasoning_off: dict[str, Any] | None = None
        # Сервер внешней ветки отверг stream_options (не все шлюзы его знают) —
        # пока адрес не сменится, usage в стриме не запрашиваем, расход считаем оценкой.
        self._usage_opt_off: bool = False
        # Локальный движок не знает поля reasoning_effort (старый KoboldCpp ответил 400,
        # назвав его) — до перезапуска короткие ответы уходят без него, как раньше
        self._effort_off: bool = False
        self._helper_no_effort: int | None = None
        self.last_provider: str | None = None  # кто ответил последним (для диагностики)

    # --- сессии ---
    def _local_session(self) -> httpx.AsyncClient:
        return self._local

    def _external_session(self) -> httpx.AsyncClient:
        if self._external is not None and (
                str(self._external.base_url).rstrip("/") != config.external_base_url
                or self._ext_kind != config.external_kind):
            self._external = None  # адрес или диалект сменили — пересоздать на следующем обращении
            self._reasoning_off = None  # опыт выключения рассуждений к новому адресу неприменим
            self._usage_opt_off = False  # новый адрес может понимать stream_options
        if self._external is None:
            key = os.environ.get(config.api_key_env, "")
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            headers.update(attribution_headers(config.external_kind))
            self._ext_kind = config.external_kind
            self._external = httpx.AsyncClient(
                base_url=config.external_base_url,
                timeout=httpx.Timeout(config.external_text_timeout, connect=10.0),
                headers=headers,
            )
        return self._external

    def _session_for(self, prov: str) -> tuple[httpx.AsyncClient, str]:
        if prov == "external":
            return self._external_session(), config.external_model or "external-model"
        return self._local_session(), self.local_model

    @property
    def local_model(self) -> str:
        """Имя локальной модели для запроса и отчётов — та, что загрузил лаунчер
        или горячая смена (stack/models_pick.json). Нет pick (движок подняли
        вручную, стенд без стека) — поле config.llm_model: его при смене модели
        никто не обновляет, оно часто устаревает. Движку имя безразлично."""
        from . import models_detect
        pick = models_detect.load_pick() or {}
        return str(pick.get("text") or config.llm_model)

    async def reset_external(self) -> None:
        """Закрыть внешнюю сессию (после смены адреса/ключа или отката настроек)."""
        self._reasoning_off = None
        if self._external is not None:
            old, self._external = self._external, None
            await old.aclose()

    @property
    def provider(self) -> str:
        """Строка для UI: режим и порядок цепочки мастера."""
        chain = provider_chain("text")
        if len(chain) == 1:
            return chain[0]
        return "hybrid(" + "→".join(chain) + ")"

    async def aclose(self) -> None:
        await self._local.aclose()
        if self._external:
            await self._external.aclose()

    # --- диагностика ---
    async def health_text(self, prov: str) -> dict[str, Any]:
        """Проверить одну ветку мастера: GET /models + пробный запрос не делаем."""
        try:
            session, model = self._session_for(prov)
            resp = await session.get("/models")
            resp.raise_for_status()
            return {"ok": True, "provider": prov, "model": model,
                    "models": [m.get("id") for m in resp.json().get("data", [])][:12]}
        except Exception as exc:
            return {"ok": False, "provider": prov, "error": _short_error(str(exc)), "models": []}

    # --- генерация ---
    async def chat_stream(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None = None,
        max_tokens: int = 500,
        top_p: float | None = None,
        report: dict[str, Any] | None = None,
        role: str = "",
        reasoning: bool = True,
    ) -> AsyncIterator[str]:
        """Стриминг текста по цепочке провайдеров.

        reasoning=False — короткому вызову (якорь внешности, переводчик промпта) рассуждения
        не нужны: локальной ноге уходит reasoning_effort="none", и KoboldCpp сам обрывает
        <think> на стороне движка. Живой замер 24.12.2026: думающая модель на карточке НПС
        то отвечала за 45 с, то сжигала весь запас в 400 токенов на рассуждения; с полем —
        15 с и всегда в пределах лимита (chat_template_kwargs и /no_think не помогли).
        Внешней ноге поле не шлём: допустимые значения у API разные. Старый движок без
        поля (400 назвал его) получает тот же запрос без него и больше его не видит.
        Фолбэк срабатывает, если ветка упала ДО первого токена (нет связи,
        таймаут, ошибка HTTP, битый адрес), прислала ошибку внутри SSE-потока
        или ответила без текста: пусто либо все токены ушли в рассуждения.
        Рассуждения («thinking» любой модели любого провайдера) пробуем
        выключить точечным повтором той же ветки — параметр подбирается из
        _REASONING_OFF; сработавший запоминается, переставший работать —
        забывается (поглощающего «запрета» нет). Транспортные сбои (таймаут,
        5xx) параметром не лечатся — сразу фолбэк. Если поток оборвался
        посреди ответа — повторять нельзя (двойной текст), поднимаем ошибку.

        report — необязательный словарь-отчёт о вызове; очищается в начале и
        заполняется по ходу: provider и model — ветка, которая начала
        отвечать, уже с первым токеном; fallback — ответила не первая ветка
        цепочки; errors — сбои веток до первого токена; failed — те же ветки
        поимённо (local | external); error — чем закончился вызов, если ничем;
        capped — внешнюю ногу вырезал дневной лимит расхода;
        refused — ветка, которая отказалась отвечать («не могу помочь» с кодом 200;
        узнаётся по первым словам ответа и только при галочке
        external_refusal_fallback — см. refusal_opener); seconds — длительность
        всего вызова, leg_seconds — время ответившей ветки. Каждый вызов попадает
        в статистику веток (usage.stat_call), отчёт передан или нет, и — при
        включённом журнале запросов — в журнал под ролью role (llm_log).
        last_provider для пометки в сейве не годится:
        его сбрасывает любой параллельный вызов.
        """
        marks = report if report is not None else {}
        marks.clear()
        marks.update(provider=None, model=None, fallback=False, errors=[], failed=[], error="", seconds=0.0,
                     leg_seconds=0.0)
        started = time.monotonic()
        parts: list[str] = []   # ответ целиком — копим, только когда ведётся журнал запросов
        try:
            async for text in self._chat_stream(messages, temperature=temperature, max_tokens=max_tokens,
                                                top_p=top_p, report=marks, reasoning=reasoning):
                if config.llm_log:
                    parts.append(text)
                yield text
        finally:
            marks["seconds"] = round(time.monotonic() - started, 3)
            llm_log.add(role, messages, "".join(parts), provider=marks["provider"], model=marks["model"],
                        seconds=marks["seconds"], error=marks["error"])
            # статистика веток: кто ответил и кто не смог — по именам; обрыв после
            # первых токенов считает ответившую ветку сбойной (она в failed)
            usage.stat_call("text", answered=marks["provider"], failed=marks["failed"],
                            fallback=bool(marks["fallback"]), seconds=marks["leg_seconds"],
                            refused=marks.get("refused"))

    async def _chat_stream(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float | None,
        max_tokens: int,
        top_p: float | None,
        report: dict[str, Any],
        reasoning: bool = True,
    ) -> AsyncIterator[str]:
        """Тело chat_stream: цепочка веток с повторами и подбором параметров
        (условия фолбэка — в докстринге chat_stream)."""
        def leg_fail(prov: str, detail: str) -> str:
            """Сбой ветки: в отчёт текстом и поимённо — статистика считает по именам."""
            note = f"{prov}: {detail}"
            report["errors"].append(note)
            report["failed"].append(prov)
            return note

        chain = provider_chain("text")
        last_error: Exception | None = None
        refusal_note = ""
        self.last_provider = None
        leg_started = 0.0
        if cap_cut("text"):
            report["capped"] = True   # внешнюю ногу вырезал дневной лимит расхода, а не настройки
        prompt_est = estimate_tokens("".join(str(m.get("content") or "") for m in messages))
        for prov in chain:
            # Стартовое состояние ветки: сработавший раньше параметр идёт сразу,
            # иначе — чистый запрос (ничего не отправляем «на всякий случай»).
            extra: dict[str, Any] = dict(self._reasoning_off or {}) if prov == "external" else {}
            leg_started = time.monotonic()
            while True:
                got_token = False
                got_reasoning = False
                produced = reasoned = 0        # сколько текста и рассуждений выдала эта попытка
                billed = False                 # сервер принял запрос: промпт уже оплачен
                sent_effort = False            # в этой попытке локальной ноге ушло reasoning_effort
                got: tuple[int, int] | None = None   # usage из финального чанка
                want_usage = prov == "external" and not self._usage_opt_off
                # начало ответа внешней ноги задержим, чтобы узнать отказ; за последней
                # веткой запасной нет — перехватывать нечего, и задерживать незачем
                head: list[str] = []
                hold = prov == "external" and config.external_refusal_fallback and prov != chain[-1]
                refused = False
                try:
                    session, model = self._session_for(prov)
                    payload: dict[str, Any] = {
                        "model": model,
                        "messages": messages,
                        "stream": True,
                        "temperature": config.llm_temperature if temperature is None else temperature,
                        "max_tokens": max_tokens,
                    }
                    if top_p is not None:
                        payload["top_p"] = top_p
                    payload.update(extra)
                    if not reasoning and prov == "local" and not self._effort_off:
                        payload["reasoning_effort"] = "none"   # движок обрывает рассуждения — см. chat_stream
                        sent_effort = True
                    if want_usage:
                        payload["stream_options"] = {"include_usage": True}   # usage придёт финальным чанком
                    async with session.stream("POST", "/chat/completions", json=payload) as resp:
                        if resp.status_code >= 400:
                            await resp.aread()   # тело ошибки понадобится для диагноза (см. ниже)
                        resp.raise_for_status()
                        billed = True
                        async for line in resp.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if data == "[DONE]":
                                break
                            try:
                                chunk = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(chunk, dict):
                                continue
                            got_usage = chunk.get("usage")   # у чанка с usage поле choices пустое
                            if isinstance(got_usage, dict) and isinstance(got_usage.get("prompt_tokens"), (int, float)):
                                got = (int(got_usage["prompt_tokens"]), int(got_usage.get("completion_tokens") or 0))
                            err = chunk.get("error")
                            if err is not None:
                                msg = err.get("message") if isinstance(err, dict) else str(err)
                                raise _InStreamError(f"{prov}: {_short_error(str(msg or 'ошибка в потоке'))}")
                            try:
                                delta = chunk["choices"][0]["delta"]
                                text = delta.get("content") or ""
                            except (KeyError, IndexError, AttributeError):
                                continue
                            reasoning_text = delta.get("reasoning_content") or delta.get("reasoning") or ""
                            reasoned += len(reasoning_text)
                            produced += len(text)
                            if not text and reasoning_text:
                                got_reasoning = True  # модель рассуждает — текста ещё нет
                            if not text:
                                continue
                            if hold:
                                head.append(text)
                                start = "".join(head)
                                if refusal_opener(start):
                                    refused = True
                                    break   # отказ: игрок не увидит ни слова, идёт запасная ветка
                                if len(start) < _REFUSAL_LOOKAHEAD:
                                    continue   # начало ответа ещё не видно целиком
                                hold = False
                                text = start  # начало как начало: выдаём и дальше не задерживаем
                                head.clear()
                            got_token = True
                            self.last_provider = prov
                            if report["provider"] is None:
                                # кто начал отвечать, известно с первого токена
                                report.update(provider=prov, model=model, fallback=prov != chain[0])
                            yield text
                        if head and not refused:
                            # ответ короче порога: начало видно целиком, отказом не оказалось
                            got_token = True
                            self.last_provider = prov
                            if report["provider"] is None:
                                report.update(provider=prov, model=model, fallback=prov != chain[0])
                            yield "".join(head)
                    if refused:
                        # переспрашивать ту же ветку бессмысленно — отказ повторится
                        last_error = RuntimeError(f"{prov}: модель отказалась отвечать")
                        refusal_note = leg_fail(prov, f"отказ — {_short_error(''.join(head))}")
                        report["refused"] = prov
                        break
                    if got_token:
                        if extra and prov == "external" and not got_reasoning:
                            self._reasoning_off = extra  # параметр сработал — запомнить
                        report["leg_seconds"] = round(time.monotonic() - leg_started, 3)   # время самой ветки
                        return
                    if got_reasoning and prov == "external":
                        nxt = _next_reasoning_param(extra)
                        if nxt is not None:
                            extra = nxt
                            continue  # та же ветка, другой способ выключить рассуждения
                        self._reasoning_off = None  # не выключается — в следующий раз с чистого
                    # 200 без единого токена контента — считаем ветку сбойной.
                    # Отдельный случай: токены были, но ушли в рассуждения —
                    # не маскируем это под «пустой ответ».
                    last_error = RuntimeError(
                        f"{prov}: модель потратила лимит на рассуждения (thinking) — "
                        f"выберите модель без режима рассуждений или увеличьте лимит токенов"
                        if got_reasoning else f"{prov}: пустой ответ")
                    leg_fail(prov, "рассуждения вместо текста" if got_reasoning else "пустой ответ")
                    break
                except _InStreamError as exc:
                    if got_token:
                        # часть текста уже ушла в SSE игроку — повтор даст дубликат
                        report["error"] = f"ошибка потока {prov} посреди генерации: {exc}"
                        report["failed"].append(prov)
                        raise LLMError(report["error"]) from exc
                    last_error = exc
                    leg_fail(prov, _short_error(str(exc)))
                    break  # ошибка до первого токена — сразу фолбэк на следующую ветку
                except httpx.HTTPStatusError as exc:
                    if got_token:
                        report["error"] = (f"обрыв ответа от {prov} посреди генерации: "
                                           f"{_short_error(str(exc)) or type(exc).__name__}")
                        report["failed"].append(prov)
                        raise LLMError(report["error"]) from exc
                    last_error = exc
                    # сервер не знает stream_options (не все шлюзы его понимают):
                    # повторяем без него и больше не шлём до смены адреса
                    if want_usage and _rejects_stream_options(exc.response):
                        self._usage_opt_off = True
                        continue
                    # локальный движок не знает reasoning_effort (старый KoboldCpp):
                    # тот же запрос без поля, и больше его не шлём
                    if sent_effort and _rejects_field(exc.response, "reasoning_effort"):
                        self._effort_off = True
                        continue
                    # 4xx при отправленном параметре — сервер мог его отвергнуть:
                    # пробуем следующий; оба отвергнуты — забываем и начнём с чистого.
                    if prov == "external" and extra and 400 <= exc.response.status_code < 500:
                        nxt = _next_reasoning_param(extra)
                        if nxt is not None:
                            extra = nxt
                            continue
                        self._reasoning_off = None
                    leg_fail(prov, _short_error(str(exc)) or type(exc).__name__)
                    break  # прочие статусы — фолбэк на следующую ветку цепочки
                except (httpx.HTTPError, httpx.InvalidURL) as exc:
                    if got_token:
                        report["error"] = (f"обрыв ответа от {prov} посреди генерации: "
                                           f"{_short_error(str(exc)) or type(exc).__name__}")
                        report["failed"].append(prov)
                        raise LLMError(report["error"]) from exc
                    last_error = exc
                    leg_fail(prov, _short_error(str(exc)) or type(exc).__name__)
                    break  # транспорт (таймаут, обрыв связи, 5xx) — сразу фолбэк
                finally:
                    # каждая принятая попытка внешней ветки оплачена — считаем её
                    self._charge(prov, billed, prompt_est, produced + reasoned, got)
        reason = _short_error(str(last_error)) if last_error else "нет веток"
        if refusal_note:
            reason = f"{refusal_note}; {reason}"   # иначе игрок видит только сбой запасной — а почему молчала внешняя?
        report["error"] = (f"ни один провайдер не ответил ({', '.join(chain)}): {reason}")
        if report.get("capped"):
            # без пояснения игрок видел бы «локальная не отвечает» и не понял бы, почему внешняя молчит
            report["error"] = ("дневной лимит внешнего API исчерпан — до завтра отвечает локальная модель, "
                               f"а она не смогла ({report['error']})")
        raise LLMError(report["error"])

    def _charge(self, prov: str, billed: bool, prompt_est: int, produced: int,
                got: tuple[int, int] | None) -> None:
        """Записать расход одной попытки внешней ветки: точно по usage из ответа,
        нет usage — оценкой по знакам (промпт + всё, что модель выдала).
        Локальная ветка бесплатна; неотправленный запрос не стоит ничего."""
        if prov != "external" or not billed:
            return
        if got is not None:
            usage.add_text(*got)
        else:
            usage.add_text(prompt_est, estimate_tokens(" " * produced))

    async def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.3,
        max_tokens: int = 400,
        top_p: float | None = None,
        role: str = "",
        reasoning: bool = True,
    ) -> dict[str, Any]:
        """JSON-вызов по цепочке провайдеров (сам вызов — в _chat_json); попадает в
        журнал запросов под ролью role — с ответом тем JSON, что вернулся, и с
        веткой и моделью, которые ответили (из отчёта самого вызова, а не
        last_provider — его сбрасывает любой параллельный вызов).

        reasoning=False — короткому вызову (судья, состояние, спутник…) рассуждения
        не нужны: локальной ноге уходит reasoning_effort="none" — так же, как в
        chat_stream, включая повтор без поля на старом движке."""
        started = time.monotonic()
        answer, error, marks = "", "", {}
        try:
            # Не меняем доступные внешние ветки и не передаём ключи второму локальному движку.
            port = config.service_port
            result = None
            if (isinstance(port, int) and 1024 <= port <= 65535 and port not in (config.port, config.engine_port)
                    and not reasoning and role in {"judge", "state", "choices", "companion", "chapter_title"}
                    and provider_chain("text")[0] == "local"):
                try:
                    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}/v1", trust_env=False,
                                                 timeout=httpx.Timeout(30, connect=1)) as helper:
                        result = await self._chat_json(messages, temperature=temperature, max_tokens=max_tokens,
                                                       top_p=top_p, report=marks, reasoning=False, helper=helper)
                except (LLMError, httpx.HTTPError):
                    marks.clear()  # помощник занят или выключен — справится основной движок
            if result is None:
                result = await self._chat_json(messages, temperature=temperature, max_tokens=max_tokens,
                                               top_p=top_p, report=marks, reasoning=reasoning)
            answer = json.dumps(result, ensure_ascii=False)
            return result
        except LLMError as exc:
            error = str(exc)
            raise
        finally:
            llm_log.add(role, messages, answer, provider=marks.get("provider"), model=marks.get("model"),
                        seconds=time.monotonic() - started, error=error)

    async def _chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.3,
        max_tokens: int = 400,
        top_p: float | None = None,
        report: dict[str, Any] | None = None,
        reasoning: bool = True,
        helper: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """JSON-вызов по цепочке провайдеров. Повтор со строгим напоминанием при браке.

        Ответ из одних рассуждений (thinking-модель сожгла лимит) — та же
        ветка повторяется с параметром их отключения, как в chat_stream.
        reasoning=False — локальной ноге уходит reasoning_effort="none" (внешней
        не шлём: допустимые значения у API разные); старый движок, ответивший 400
        с именем поля, получает тот же запрос без него и больше его не видит.
        report — словарь отчёта вызова: в него пишутся провайдер и модель
        ответившей ветки (для журнала запросов).
        Ремонт JSON и подбор параметра делят один бюджет: максимум 3 запроса
        на ветку. Каждая принятая попытка внешней ветки попадает в дневной счёт
        расхода (usage из ответа, нет — оценка по знакам), каждый вызов — в
        статистику веток (usage.stat_call: кто ответил, кто не смог).
        """
        chain = ["local"] if helper is not None else provider_chain("text")
        last_error: Exception | None = None
        self.last_provider = None
        prompt_est = estimate_tokens("".join(str(m.get("content") or "") for m in messages))
        failed: list[str] = []   # ветки, которые не смогли — по именам, для статистики
        for prov in chain:
            # как в chat_stream: сработавший параметр идёт сразу, иначе чистый запрос
            extra: dict[str, Any] = dict(self._reasoning_off or {}) if prov == "external" else {}
            leg_started = time.monotonic()
            strict = False
            requests = 0
            try:
                session, model = (helper, "service") if helper is not None else self._session_for(prov)
                while requests < 3:
                    payload: dict[str, Any] = {
                        "model": model,
                        "messages": messages + ([{"role": "system",
                                                  "content": "ОТВЕТ — строго валидный JSON одной строкой, "
                                                             "без пояснений и без висячих запятых."}] if strict else []),
                        "stream": False,
                        "temperature": 0.1 if strict else temperature,
                        "max_tokens": max_tokens,
                    }
                    if top_p is not None:
                        payload["top_p"] = top_p
                    payload.update(extra)
                    requests += 1
                    sent_effort = False            # в этой попытке локальной ноге ушло reasoning_effort
                    unsupported = (self._helper_no_effort == helper.base_url.port
                                   if helper is not None else self._effort_off)
                    if not reasoning and prov == "local" and not unsupported:
                        payload["reasoning_effort"] = "none"   # движок обрывает рассуждения — см. chat_stream
                        sent_effort = True
                    billed = False                 # сервер принял запрос: промпт уже оплачен
                    produced = 0                   # сколько текста и рассуждений выдала эта попытка
                    got: tuple[int, int] | None = None   # usage из тела ответа
                    try:
                        resp = await session.post("/chat/completions", json=payload)
                        resp.raise_for_status()
                        billed = True
                        body = resp.json()
                        got_usage = body.get("usage") if isinstance(body, dict) else None
                        if isinstance(got_usage, dict) and isinstance(got_usage.get("prompt_tokens"), (int, float)):
                            got = (int(got_usage["prompt_tokens"]), int(got_usage.get("completion_tokens") or 0))
                        msg = body["choices"][0]["message"]
                        # content может быть None (отказ по политике у OpenAI-формы)
                        text = msg.get("content") or ""
                        reasoning_text = msg.get("reasoning_content") or msg.get("reasoning") or ""
                        produced = len(str(text)) + len(str(reasoning_text))
                        reasoned = bool(reasoning_text)
                        if not text and reasoned:
                            if prov == "external":
                                nxt = _next_reasoning_param(extra)
                                if nxt is not None:
                                    extra = nxt
                                    continue  # та же ветка, рассуждения выключаем иначе
                                self._reasoning_off = None  # не выключается — начнём с чистого
                            if sent_effort and not strict:
                                # флаг «не рассуждать» ушёл, а модель выдала пустой блок
                                # размышлений и конец — редкий сбой (25.12.2026: спутник, 17
                                # токенов); один строгий повтор на той же ветке дешевле
                                # молчаливого пропуска роли. Без флага «только рассуждения»
                                # значат, что лимит сгорел на думанье, — повтор сожгл бы его снова
                                strict = True
                                continue
                            last_error = ValueError("ответ состоит только из рассуждений (thinking) — "
                                                    "выберите модель без режима рассуждений или увеличьте лимит токенов")
                            break
                        result = _extract_json(text)
                        if extra and prov == "external" and not reasoned:
                            self._reasoning_off = extra  # параметр сработал — запомнить
                        self.last_provider = prov
                        if report is not None:
                            report.update(provider=prov, model=model)   # кто ответил — из этого вызова
                        usage.stat_call("text", answered=prov, failed=failed, fallback=prov != chain[0],
                                        seconds=round(time.monotonic() - leg_started, 3))
                        return result
                    except httpx.HTTPStatusError as exc:
                        last_error = exc
                        # локальный движок не знает reasoning_effort (старый KoboldCpp):
                        # тот же запрос без поля, и больше его не шлём
                        if sent_effort and _rejects_field(exc.response, "reasoning_effort"):
                            if helper is None:
                                self._effort_off = True
                            else:
                                self._helper_no_effort = helper.base_url.port
                            continue
                        # 4xx при отправленном параметре — могли отвергнуть его:
                        # пробуем следующий; оба отвергнуты — забываем параметр.
                        if prov == "external" and extra and 400 <= exc.response.status_code < 500:
                            nxt = _next_reasoning_param(extra)
                            if nxt is not None:
                                extra = nxt
                                continue
                            self._reasoning_off = None
                        break  # прочие статусы — эта ветка не справилась, фолбэк
                    except (httpx.HTTPError, httpx.InvalidURL, KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
                        last_error = exc
                        if strict:
                            break  # повтор уже был — эта ветка не справилась, фолбэк
                        strict = True
                    finally:
                        # каждая принятая попытка внешней ветки оплачена — считаем её
                        self._charge(prov, billed, prompt_est, produced, got)
                failed.append(prov)   # до сюда добирается только не ответившая ветка (успех — return)
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                last_error = exc
                failed.append(prov)
                continue  # ветка не смогла даже открыть сессию — фолбэк к следующей
        usage.stat_call("text", answered=None, failed=failed)
        raise LLMError(f"ни один провайдер не вернул корректный JSON ({', '.join(chain)}): "
                       f"{_short_error(str(last_error)) if last_error else 'нет веток'}")


def _short_error(text: str, limit: int = 160) -> str:
    return (text or "").replace("\n", " ")[:limit]


llm = LLMClient()
