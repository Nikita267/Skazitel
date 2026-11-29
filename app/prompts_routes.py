"""Редактор промптов: варианты ролей, активные, импорт/экспорт снапшота."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from fastapi.responses import Response

from . import prompts as registry
router = APIRouter()


class PromptVariantReq(BaseModel):
    """Создание/обновление именованного варианта промпта."""
    name: str
    parts: dict[str, str] = {}
    activate: bool = True


class PromptActiveReq(BaseModel):
    name: str = ""


class PromptImportReq(BaseModel):
    data: dict[str, Any] = {}



# ---------- редактор промптов ----------
@router.get("/api/prompts")
async def get_prompts() -> dict[str, Any]:
    """Реестр промптов одним запросом: роли, пользовательские варианты, активные, текущие тексты."""
    from . import prompts
    ov = prompts.load_overrides()
    roles = [{"id": rid, "name": e["name"], "hint": e["hint"],
              "vars": e["vars"], "parts_default": e["parts"]}
             for rid, e in prompts.ROLES.items()]
    return {"standard": prompts.STANDARD, "roles": roles,
            "variants": {r: sorted(v) for r, v in (ov.get("variants") or {}).items()},
            "active": {r: (ov.get("active") or {}).get(r, prompts.STANDARD) for r in prompts.ROLES},
            "current": {r: prompts.get_parts(r) for r in prompts.ROLES}}


def _check_variant_name(name: str) -> str:
    from . import prompts
    name = (name or "").strip()
    if not name or len(name) > 60 or name == prompts.STANDARD or "/" in name:
        raise HTTPException(400, f"имя варианта: 1–60 символов, не «{prompts.STANDARD}», без слэшей")
    return name


@router.put("/api/prompts/{role}/variant")
async def put_prompt_variant(role: str, req: PromptVariantReq) -> dict[str, Any]:
    """Создать/перезаписать именованный вариант промпта (и сделать активным)."""
    from . import prompts
    entry = prompts.ROLES.get(role)
    if not entry:
        raise HTTPException(404, "неизвестная роль промпта")
    name = _check_variant_name(req.name)
    clean: dict[str, str] = {}
    unknown: list[str] = []
    for part, text in (req.parts or {}).items():
        if part not in entry["parts"]:
            raise HTTPException(400, f"у роли нет части «{part}» (есть: {', '.join(entry['parts'])})")
        if not isinstance(text, str) or not text.strip():
            raise HTTPException(400, f"часть «{part}» пуста")
        bad = prompts.validate_template(role, part, text)
        if bad:
            unknown.append(f"{part}: {', '.join(bad)}")
        clean[part] = text
    if unknown:
        raise HTTPException(400, "неизвестные переменные — " + "; ".join(unknown))
    ov = prompts.load_overrides()
    variants = ov.setdefault("variants", {}).setdefault(role, {})
    updated = name in variants
    variants[name] = clean if clean else dict(entry["parts"])  # пустые parts = копия стандарта
    if req.activate:
        ov.setdefault("active", {})[role] = name
    prompts.save_overrides(ov)
    return {"ok": True, "updated": updated, "active": req.activate}


@router.delete("/api/prompts/{role}/variant/{name}")
async def delete_prompt_variant(role: str, name: str) -> dict[str, Any]:
    """Удалить пользовательский вариант; активный — сброс на стандартный."""
    from . import prompts
    if role not in prompts.ROLES:
        raise HTTPException(404, "неизвестная роль промпта")
    if name == prompts.STANDARD:
        raise HTTPException(400, "стандартный вариант удалить нельзя")
    ov = prompts.load_overrides()
    variants = (ov.get("variants") or {}).get(role) or {}
    if name not in variants:
        raise HTTPException(404, "нет такого варианта")
    del variants[name]
    if not variants:
        ov["variants"].pop(role, None)
    if (ov.get("active") or {}).get(role) == name:
        ov["active"].pop(role, None)   # вернётся стандартный
    prompts.save_overrides(ov)
    return {"ok": True}


@router.put("/api/prompts/{role}/active")
async def put_prompt_active(role: str, req: PromptActiveReq) -> dict[str, Any]:
    """Переключить активный вариант роли («стандартный» — вернуть встроенный)."""
    from . import prompts
    if role not in prompts.ROLES:
        raise HTTPException(404, "неизвестная роль промпта")
    ov = prompts.load_overrides()
    if req.name and req.name != prompts.STANDARD:
        if req.name not in ((ov.get("variants") or {}).get(role) or {}):
            raise HTTPException(404, "нет такого варианта")
        ov.setdefault("active", {})[role] = req.name
    else:
        (ov.get("active") or {}).pop(role, None)
    prompts.save_overrides(ov)
    return {"ok": True, "active": req.name or prompts.STANDARD}


@router.get("/api/prompts/export")
async def export_prompts():
    """Скачать пользовательские промпты файлом (варианты + активные, без стандартных текстов)."""
    from . import prompts
    body = json.dumps(prompts.snapshot_export(), ensure_ascii=False, indent=1)
    return Response(content=body, media_type="application/json",
                    headers={"Content-Disposition": "attachment; filename=skazitel-prompts.json"})


@router.post("/api/prompts/import")
async def import_prompts(req: PromptImportReq) -> dict[str, Any]:
    """Влить экспорт промптов: совпадающие (роль, имя) перезаписываются."""
    from . import prompts
    data = req.data if isinstance(req.data, dict) else {}
    variants_in = data.get("variants")
    if not isinstance(variants_in, dict):
        raise HTTPException(400, "файл не похож на экспорт промптов: нужен объект с полем variants")
    problems: list[str] = []
    to_merge: dict[str, dict[str, dict[str, str]]] = {}
    for role, variants in variants_in.items():
        if role not in prompts.ROLES:
            problems.append(f"неизвестная роль «{role}»")
            continue
        entry = prompts.ROLES[role]
        for name, parts in (variants or {}).items():
            if name == prompts.STANDARD or not isinstance(parts, dict):
                problems.append(f"{role}: имя «{prompts.STANDARD}» зарезервировано" if name == prompts.STANDARD
                                else f"{role}/{name}: части должны быть объектом")
                continue
            bad_parts = []
            for part, text in parts.items():
                if part not in entry["parts"]:
                    bad_parts.append(part)
                    continue
                bad = prompts.validate_template(role, part, str(text))
                if bad:
                    problems.append(f"{role}/{name}: неизвестные переменные {', '.join(bad)}")
            if bad_parts:
                problems.append(f"{role}/{name}: нет частей {', '.join(bad_parts)}")
            to_merge.setdefault(role, {})[name] = {p: t for p, t in parts.items() if p in entry["parts"]}
    if problems:
        raise HTTPException(400, "; ".join(problems[:8]))
    ov = prompts.load_overrides()
    added = updated = 0
    for role, variants in to_merge.items():
        bucket = ov.setdefault("variants", {}).setdefault(role, {})
        for name, parts in variants.items():
            if name in bucket:
                updated += 1
            else:
                added += 1
            bucket[name] = parts
    activated = 0
    for role, name in (data.get("active") or {}).items():
        if role in prompts.ROLES and name in ((ov.get("variants") or {}).get(role) or {}) \
                and name != prompts.STANDARD:
            ov.setdefault("active", {})[role] = name
            activated += 1
    prompts.save_overrides(ov)
    return {"added": added, "updated": updated, "activated": activated}


