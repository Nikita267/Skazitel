"""Генерация картинок из консоли: пишите обычным предложением (можно по-русски).

Примеры:
  python gen.py эльфийка-лучница идёт по ночному лесу среди светлячков --style zimage
  python gen.py уютная таверна --out таверна.png --style pony
  python gen.py "космический рыцарь на фоне разрушенной станции" --style qwen

--style должен совпадать с конфигом run_kobold.bat (какая SD-модель загружена):
  pony   — Pony V6 XL: описание конвертируется в теги через LLM (быстро, теги)
  zimage — Z-Image: предложение идёт как есть, 8 шагов (рекомендуется)
  qwen   — Qwen-Image 2.1: предложение как есть, лучшее качество
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import time
import urllib.request
from pathlib import Path

try:  # адрес движка — из config.json (engine_port), как у всего проекта
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.config import config as _cfg
    KC = f"http://127.0.0.1:{int(getattr(_cfg, 'engine_port', 5001) or 5001)}"
except Exception:
    KC = "http://127.0.0.1:5001"
HERE = Path(__file__).resolve().parent


def llm_to_tags(sentence: str) -> str:
    """Просим локальную LLM превратить предложение в Pony-теги."""
    body = {
        "messages": [
            {"role": "system", "content":
                "You convert image descriptions into comma-separated Danbooru-style tags "
                "for the Pony Diffusion model. Output ONLY the tags on one line, no explanations. "
                "Translate Russian to English. Include: subject count (1girl/1boy), appearance, "
                "clothing, pose, action, location, lighting, style quality words like 'masterpiece'. "
                "Example input: 'эльфийка-лучница в ночном лесу' -> "
                "'1girl, solo, elf, archer, longbow, green cloak, pointed ears, forest at night, "
                "moonlight, fireflies, mist, masterpiece, best quality'"},
            {"role": "user", "content": sentence},
        ],
        "max_tokens": 120,
        "temperature": 0.4,
    }
    req = urllib.request.Request(f"{KC}/v1/chat/completions",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=180) as r:
        tags = json.load(r)["choices"][0]["message"]["content"].strip()
    # отрезаем возможные кавычки/переводы строк
    return tags.strip('"`\n ')


STYLES = {
    # name: (конвертировать в теги, prefix, neg_default, steps, cfg, sampler)
    "pony":   (True,  "score_9, score_8_up, score_7_up, source_anime, ",
               "score_6, score_5, score_4, worst quality, blurry, bad anatomy, watermark, text",
               25, 7, "Euler a"),
    "zimage": (False, "", "low quality, worst quality, blurry, watermark, text", 8, 1.0, "Euler a"),
    "qwen":   (False, "", "low quality, worst quality, blurry, watermark, text", 8, 1.0, "Euler a"),
}


def generate(tags: str, negative: str, steps: int, width: int, height: int,
             prefix: str, cfg: float, sampler: str) -> bytes:
    body = {
        "prompt": f"{prefix}{tags}",
        "negative_prompt": negative,
        "steps": steps, "cfg_scale": cfg, "width": width, "height": height,
        "sampler_name": sampler,
    }
    req = urllib.request.Request(f"{KC}/sdapi/v1/txt2img",
        data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return base64.b64decode(json.load(r)["images"][0])


def main() -> None:
    p = argparse.ArgumentParser(description="Генератор картинок из консоли (обычными предложениями)")
    p.add_argument("prompt", help="описание картинки обычным предложением")
    p.add_argument("--style", choices=STYLES, default="zimage",
                   help="какая SD-модель загружена в KoboldCpp (должна совпадать с run_kobold.bat)")
    p.add_argument("--neg", default=None)
    p.add_argument("--steps", type=int, default=None)
    p.add_argument("--w", type=int, default=832)
    p.add_argument("--h", type=int, default=1216)
    p.add_argument("--out", help="имя файла (по умолчанию gen_ЧЧММСС.png)")
    p.add_argument("--raw", action="store_true", help="не конвертировать промпт через LLM")
    args = p.parse_args()

    to_tags, prefix, neg_def, steps_def, cfg, sampler = STYLES[args.style]
    neg = args.neg or neg_def
    steps = args.steps or steps_def

    prompt = args.prompt
    if to_tags and not args.raw:
        prompt = llm_to_tags(args.prompt)
        print(f"теги: {prompt}")
    print("рисую...", flush=True)
    t0 = time.time()
    try:
        img = generate(prompt, neg, steps, args.w, args.h, prefix, cfg, sampler)
    except urllib.error.HTTPError as e:
        sys.exit(f"ошибка генерации: {e.read().decode()[:200]} (сервер занят другой генерацией?)")
    out = HERE / (args.out or time.strftime("gen_%H%M%S.png"))
    out.write_bytes(img)
    print(f"готово за {time.time() - t0:.1f}с -> {out}")


if __name__ == "__main__":
    main()
