"""Автодетект моделей KoboldCpp в stack/models/: кто мастер (текст), кто художник (картинки).

Правила классификации по именам файлов:
- GGUF с токеном диффузии (z_image, pony, qwen-image, flux, sdxl…) — художник;
- VAE — *.safetensors с «vae» в имени, пара подбирается по семейству художника;
- из остальных GGUF крупнейший — мастер (30B больше текст-энкодеров 4B/8B),
  подходящий по семейству мелкий — энкодер картинок (--sdllm).

Модели могут лежать и вне папки: поддерживаются ярлыки Windows («имя.gguf.lnk»
— цель резолвится, движку уходит абсолютный путь) и симлинки/жёсткие ссылки.
Битые ярлыки пропускаются.

Выбор пишется в stack/models_pick.json — его читает веб (GET /api/models-info)
и сам этот скрипт при --launch. Запуск вручную: python app/models_detect.py
(сухой прогон) или --launch (поднять KoboldCpp). Флаги --text/--image/--gpul
переопределяют детект.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

STACK_DIR = Path(__file__).resolve().parents[1] / "stack"
MODELS_DIR = STACK_DIR / "models"
PICK_PATH = STACK_DIR / "models_pick.json"

PORT = 5001            # порт движка (см. правило про захардкоженные порты)
CONTEXT = 16384

# токены диффузии в имени файла -> это модель-художник (не мастер и не энкодер)
IMAGE_TOKENS = ("z_image", "z-image", "zimage", "pony", "qwen-image", "qwen_image",
                "flux", "sdxl", "sd_xl", "sd3", "sd35", "stable-diffusion",
                "diffusion", "illustrious", "noobai", "animagine")
# семейство художника -> стиль приложения (app/images.py STYLES) и параметры
STYLE_BY_TOKEN = (("zimage", ("z_image", "z-image", "zimage")),
                  ("qwen", ("qwen-image", "qwen_image")),
                  ("pony", ("pony",)))
PRESET = {  # style -> (gpulayers, steps) — как в прежнем run_kobold.bat
    "zimage": (12, 8),
    "qwen": (13, 8),
    "pony": (26, 25),
    None: (12, 20),      # неизвестный художник: осторожно и нейтрально
}
# какой мелкий текст-энкодер (--sdllm) нужен семейству
ENCODER_HINTS = {"zimage": ("qwen3-4b", "qwen3_4b", "4b-instruct"),
                 "qwen": ("qwen3vl", "vl-8b", "2.5-vl")}
VAE_HINTS = {"zimage": ("z_image", "z-image"), "qwen": ("qwen_image", "qwen-image")}


def _gb(size: int) -> float:
    return round(size / 1024 ** 3, 2)


def _resolve_lnk(lnk: Path) -> Path | None:
    """Куда указывает ярлык Windows (None — не ярлык/цель недоступна/нет PowerShell)."""
    if lnk.suffix.lower() != ".lnk":
        return None
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}').TargetPath"],
            capture_output=True, text=True, timeout=20)
        target = (out.stdout or "").strip().strip('"')
        if out.returncode == 0 and target:
            t = Path(target)
            if t.exists():
                return t
    except Exception:
        pass
    return None


def scan_models(models_dir: Path | None = None) -> dict:
    """Что лежит в папке моделей: gguf-файлы и VAE, отсортированы по размеру.

    Кроме настоящих файлов понимает ярлыки Windows («имя.gguf.lnk» -> модель
    в другом месте) и симлинки: у ярлыков размер берётся у цели, а в поле
    «target» лежит абсолютный путь, который и уходит движку.
    """
    d = Path(models_dir) if models_dir else MODELS_DIR
    out = {"ggufs": [], "vaes": [], "dir": str(d), "exists": d.is_dir()}
    if not d.is_dir():
        return out

    def add(bucket: list, p: Path, display: str, target: Path | None, size: int,
            is_image: bool) -> None:
        entry = {"name": display, "size_gb": _gb(size), "image": is_image}
        if target is not None:
            entry["target"] = str(target)
        bucket.append(entry)

    for p in sorted(d.iterdir()):
        if not p.is_file():
            continue
        low = p.name.lower()
        real, display = p, p.name
        if low.endswith(".lnk"):            # ярлык на модель в другом месте
            real = _resolve_lnk(p)
            if real is None:
                continue                    # битый ярлык — пропускаем молча
            display = p.name[:-4]           # «модель.gguf.lnk» -> «модель.gguf»
            low = display.lower()
        size = real.stat().st_size          # симлинки и ярлыки: размер цели
        if low.endswith(".gguf"):
            add(out["ggufs"], p, display, None if real is p else real, size,
                any(t in low for t in IMAGE_TOKENS))
        elif low.endswith(".safetensors") and "vae" in low:
            add(out["vaes"], p, display, None if real is p else real, size, False)
    out["ggufs"].sort(key=lambda x: -x["size_gb"])
    return out


def _style_of(image_name: str) -> str | None:
    low = image_name.lower()
    for style, tokens in STYLE_BY_TOKEN:
        if any(t in low for t in tokens):
            return style
    return None


def pick(models_dir: Path | None = None, prefer_image: str = "", prefer_text: str = "") -> dict:
    """Собрать конфигурацию запуска из найденных файлов. None-поля — не нашли.

    Для каждой выбранной модели есть и имя (для отображения), и абсолютный
    путь (для движка): у ярлыка/симлинка путь ведёт к цели.
    """
    scan = scan_models(models_dir)
    ggufs = scan["ggufs"]
    images = [g for g in ggufs if g["image"]]
    texts = [g for g in ggufs if not g["image"]]

    def path_of(entry: dict | None) -> str | None:
        if not entry:
            return None
        return entry.get("target") or str(Path(scan["dir"]) / entry["name"])

    image = None
    if prefer_image:
        image = next((g for g in images if g["name"] == prefer_image), None) \
            or next((g for g in ggufs if g["name"] == prefer_image), None)
    if not image:
        # приоритет семейств как в прежнем батнике: zimage -> qwen -> pony -> прочие
        for style, _ in STYLE_BY_TOKEN:
            image = next((g for g in images if _style_of(g["name"]) == style), None)
            if image:
                break
        if not image and images:
            image = images[0]

    text = None
    if prefer_text:
        text = next((g for g in ggufs if g["name"] == prefer_text), None)
    if not text and texts:
        text = texts[0]  # крупнейший не-диффузионный GGUF — мастер

    style = _style_of(image["name"]) if image else None
    gpul, steps = PRESET.get(style, PRESET[None])

    encoder = None
    if style in ENCODER_HINTS and text:
        # энкодер — мелкий текстовый GGUF нужного семейству семейства, не мастер
        for hint in ENCODER_HINTS[style]:
            encoder = next((g for g in texts if hint in g["name"].lower()
                            and g["name"] != text["name"]), None)
            if encoder:
                break

    vae = None
    if style in VAE_HINTS:
        vae = next((v for v in scan["vaes"]
                    if any(t in v["name"].lower() for t in VAE_HINTS[style])), None)

    return {"text": text["name"] if text else None,
            "text_path": path_of(text),
            "text_gb": text["size_gb"] if text else 0,
            "image": image["name"] if image else None,
            "image_path": path_of(image),
            "image_gb": image["size_gb"] if image else 0,
            "encoder": encoder["name"] if encoder else None,
            "encoder_path": path_of(encoder),
            "vae": vae["name"] if vae else None,
            "vae_path": path_of(vae),
            "style": style, "gpul": gpul, "steps": steps,
            "port": PORT}


def save_pick(pk: dict, path: Path | None = None) -> None:
    p = path or PICK_PATH
    pk = {**pk, "launched_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    p.write_text(json.dumps(pk, ensure_ascii=False, indent=1), encoding="utf-8")


def load_pick(path: Path | None = None) -> dict | None:
    p = path or PICK_PATH
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def build_args(pk: dict) -> list[str]:
    """Командная строка koboldcpp.exe по выбранной конфигурации.

    Пути — абсолютные (цели ярлыков/симлинков или файлы в папке моделей):
    движок запускается с cwd=stack/, голое имя файла его бы не нашло.
    """
    args = ["koboldcpp.exe", "--model", pk.get("text_path") or pk["text"]]
    if pk.get("image"):
        args += ["--sdmodel", pk.get("image_path") or pk["image"]]
        if pk.get("vae"):
            args += ["--sdvae", pk.get("vae_path") or pk["vae"]]
        else:
            args += ["--sdvaeauto"]
        if pk.get("encoder"):
            args += ["--sdllm", pk.get("encoder_path") or pk["encoder"]]
    args += ["--usecuda", "--gpulayers", str(pk.get("gpul", 12)),
             "--contextsize", str(CONTEXT), "--quantkv", "q8_0", "--sdflashattention",
             "--host", "127.0.0.1", "--port", str(pk.get("port", PORT))]
    return args


def _say(msg: str) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print(msg)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Автодетект моделей KoboldCpp для «Сказителя»")
    ap.add_argument("--launch", action="store_true", help="запустить koboldcpp.exe (иначе только показать)")
    ap.add_argument("--text", default="", help="переопределить модель мастера (имя файла)")
    ap.add_argument("--image", default="", help="переопределить модель художника (имя файла)")
    ap.add_argument("--gpul", type=int, default=0, help="переопределить число слоёв LLM в VRAM")
    ap.add_argument("--port", type=int, default=PORT)
    a = ap.parse_args(argv)

    pk = pick(prefer_text=a.text, prefer_image=a.image)
    if a.gpul:
        pk["gpul"] = a.gpul
    pk["port"] = a.port

    if not pk["text"]:
        _say("В папке stack/models не найден GGUF для мастера (текстовая модель).")
        _say("Положите модель в stack/models/ или укажите: --text имя_файла.gguf")
        return 1
    _say("Мастер (текст):  " + pk["text"] + f" ({pk['text_gb']} ГБ)")
    if pk["image"]:
        _say("Художник (арт):  " + pk["image"] + f" ({pk['image_gb']} ГБ), стиль: {pk['style'] or 'неизвестен'}")
        if pk["encoder"]:
            _say("Энкодер картинок: " + pk["encoder"])
        if pk["vae"]:
            _say("VAE:             " + pk["vae"])
    else:
        _say("Художник (арт):  не найден — движок будет только для текста")
    _say(f"Слои LLM в VRAM: {pk['gpul']}, шаги картинок: {pk['steps']}")

    if not a.launch:
        _say("Сухой прогон: " + " ".join(build_args(pk)))
        return 0

    save_pick(pk)
    cmd = build_args(pk)
    _say("Запускаю: " + " ".join(cmd))
    return subprocess.call(cmd, cwd=str(STACK_DIR))


if __name__ == "__main__":
    sys.exit(main())
