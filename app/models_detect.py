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

try:  # порт движка — из config.json (engine_port), единый источник; дефолт — при сбое
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app.config import config as _cfg
    PORT = int(getattr(_cfg, "engine_port", 5001) or 5001)
except Exception:
    PORT = 5001
CONTEXT = 16384

# токены диффузии в имени файла -> это модель-художник (не мастер и не энкодер)
IMAGE_TOKENS = ("z_image", "z-image", "zimage", "pony", "qwen-image", "qwen_image",
                "flux", "sdxl", "sd_xl", "sd3", "sd35", "stable-diffusion",
                "diffusion", "illustrious", "noobai", "animagine")
# архитектуры GGUF, которые текстовыми LLM не являются: генераторы изображений/
# видео и энкодеры. Имени файла мало («MiniMax-H3-Image» не матчится токенами),
# поэтому имя дополняем честной метой из заголовка GGUF.
NOT_TEXT_ARCHS = {"wan", "flux", "flux1", "flux-dev", "sd", "sdxl", "sd3", "sd35",
                  "stable-diffusion", "clip", "vae", "t5", "t5xxl", "llava",
                  "mmproj", "qwen2-vl", "whisper"}
# из этих не-текстовых движок не грузит ВООБЩЕ никак (видео-конвейеры и
# чистые энкодеры): в меню выбора не показываем, в автоподбор не берём
UNSUPPORTED_ARCHS = {"wan", "clip", "vae", "t5", "t5xxl", "llava", "mmproj", "whisper"}
# голосовые модели: озвучка (TTS) и распознавание речи (Whisper) — отдельная
# роль: не мастер, не энкодер картинок, в текстовый пул не попадают
VOICE_TOKENS = {"tts": ("qwen3-tts", "q3tts", "tts-", "-tts", "kokoro"),
                "stt": ("whisper", "qwen3-asr")}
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
VAE_HINTS = {"zimage": ("z_image", "z-image", "zimage"), "qwen": ("qwen_image", "qwen-image")}

# калибровка автотюна: пресеты выше настроены на 16 ГБ VRAM и модель ~17.3 ГБ;
# относительно этой точки и масштабируем (koboldcpp стримит часть весов,
# поэтому честный «бюджет байт» здесь хуже эмпирической привязки)
_TUNE_ANCHOR_VRAM = 16.0
_TUNE_ANCHOR_MODEL_GB = 17.28


def _gb(size: int) -> float:
    return round(size / 1024 ** 3, 2)


_LNK_CACHE: dict = {}   # (путь, mtime, размер) -> Path | False: резолв ярлыков недёшев


# ---------- железо: VRAM/RAM ----------
_HW_CACHE: dict | None = None


def detect_hardware(refresh: bool = False) -> dict:
    """VRAM (nvidia-smi) и полная RAM (GlobalMemoryStatusEx). Кэшируется.

    vram_gb=None — видеокарта не определилась: автотюн отключается,
    работают прежние пресеты. CUDA-сборке koboldcpp нужна NVIDIA,
    поэтому nvidia-smi покрывает практические случаи.
    """
    global _HW_CACHE
    if _HW_CACHE is not None and not refresh:
        return _HW_CACHE
    hw: dict = {"vram_mb": None, "vram_gb": None, "gpu_name": "", "ram_mb": 0, "ram_gb": 0}
    try:
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        ms = _MS()
        ms.dwLength = ctypes.sizeof(_MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):  # type: ignore[attr-defined]
            hw["ram_mb"] = int(ms.ullTotalPhys / 1024 / 1024)
            hw["ram_gb"] = round(hw["ram_mb"] / 1024, 1)
    except Exception:
        pass
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,name",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=15)
        if out.returncode == 0 and (out.stdout or "").strip():
            first = out.stdout.strip().splitlines()[0]
            parts = [p.strip() for p in first.split(",", 1)]
            if parts and parts[0].isdigit():
                hw["vram_mb"] = int(parts[0])
                hw["vram_gb"] = round(hw["vram_mb"] / 1024, 1)
                hw["gpu_name"] = parts[1] if len(parts) > 1 else ""
    except Exception:
        pass
    _HW_CACHE = hw
    return hw


# ---------- заголовок GGUF: число слоёв модели ----------
class _Skip:
    """Прочитанное, но ненужное значение (массивы токенизатора и т.п.)."""


_GGUF_FIXED = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1,
               10: 8, 11: 8, 12: 8}


def gguf_meta(path: str | Path, want: tuple | None = None) -> dict:
    """Минимальный разбор заголовка GGUF: ранние метаданные без загрузки весов.

    Возвращает {general.architecture, general.block_count} — число слоёв модели
    нужно автотюну. Ключ слоёв бывает и «{архитектура}.block_count» (частый
    вариант у свежих конвертаций) — понимаем оба. Битый/чужой формат -> {}.
    """
    try:
        import struct
        with open(path, "rb") as f:
            def u(fmt: str):
                size = struct.calcsize(fmt)
                buf = f.read(size)
                if len(buf) != size:
                    raise EOFError
                return struct.unpack(fmt, buf)[0]

            def read_value(vt: int):
                if vt == 8:                                    # строка
                    ln = u("<Q")
                    if ln > 1 << 20:
                        raise ValueError("слишком длинная строка")
                    return f.read(ln).decode("utf-8", "replace")
                if vt == 9:                                    # массив
                    et = u("<I")
                    cnt = u("<Q")
                    if cnt > 5_000_000:
                        raise ValueError("слишком большой массив")
                    for _ in range(min(cnt, 5_000_000)):
                        read_value(et)
                    return _Skip()
                size = _GGUF_FIXED.get(vt)
                if size is None:
                    raise ValueError(f"неизвестный тип {vt}")
                data = f.read(size)
                if len(data) != size:
                    raise EOFError
                fmts = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i",
                        6: "<f", 7: "<B", 10: "<Q", 11: "<q", 12: "<d"}
                fmt = fmts.get(vt)
                if fmt is None:
                    return _Skip()
                val = struct.unpack(fmt, data)[0]
                return bool(val) if vt == 7 else val

            if f.read(4) != b"GGUF":
                return {}
            u("<I")            # версия
            u("<Q")            # число тензоров
            nkv = u("<Q")      # число метаполей
            if nkv > 100_000:
                return {}
            out: dict = {}
            for _ in range(nkv):
                klen = u("<Q")
                if klen > 4096:
                    return out
                key = f.read(klen).decode("utf-8", "replace")
                val = read_value(u("<I"))
                if key == "general.architecture" and isinstance(val, str):
                    out["general.architecture"] = val
                elif key.endswith(".block_count") and isinstance(val, int):
                    # general.block_count или {архитектура}.block_count
                    out.setdefault("general.block_count", val)
                if "general.architecture" in out and "general.block_count" in out:
                    break
            return out
    except Exception:
        return {}


def autotune_gpul(preset_gpul: int, text_gb: float, hw: dict | None,
                  blocks: int | None) -> int:
    """Слои мастера в VRAM по фактическому железу и размеру модели.

    Точка отсчёта — пресеты, откалиброванные на 16 ГБ VRAM и модели 17.3 ГБ:
    масштабируем линейно по VRAM и обратно по размеру модели, ограничиваем
    общим числом слоёв из GGUF. Железо не определилось — пресет как был.
    """
    vram = (hw or {}).get("vram_gb")
    if not vram or not text_gb:
        return preset_gpul
    k = (vram / _TUNE_ANCHOR_VRAM) * (_TUNE_ANCHOR_MODEL_GB / max(text_gb, 0.1))
    tuned = int(round(preset_gpul * k))
    if blocks:
        tuned = min(tuned, blocks)
    return max(1, min(tuned, 64))


def _resolve_lnk(lnk: Path) -> Path | None:
    """Куда указывает ярлык Windows (None — не ярлык/цель недоступна/нет PowerShell).

    Резолв через PowerShell небыстрый, поэтому кэшируется по пути+mtime ярлыка
    (скан папки вызывается и настройками игры в браузере).
    """
    if lnk.suffix.lower() != ".lnk":
        return None
    try:
        st = lnk.stat()
        key = (str(lnk), st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    hit = _LNK_CACHE.get(key)
    if isinstance(hit, Path):
        if hit.exists():
            return hit
        _LNK_CACHE.pop(key, None)   # цель исчезла — ярлык пересматриваем заново
        # отрицательный результат не кэшируем: цель может появиться позже
    try:
        ps_path = str(lnk).replace("'", "''")   # апостроф в имени не ломает команду
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             f"(New-Object -ComObject WScript.Shell).CreateShortcut('{ps_path}').TargetPath"],
            capture_output=True, text=True, timeout=20)
        target = (out.stdout or "").strip().strip('"')
        if out.returncode == 0 and target:
            t = Path(target)
            if t.exists():
                _LNK_CACHE[key] = t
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
    out = {"ggufs": [], "vaes": [], "skipped": [], "dir": str(d), "exists": d.is_dir()}
    if not d.is_dir():
        return out

    def add(bucket: list, p: Path, display: str, target: Path | None, size: int,
            is_image: bool, voice: str = "") -> None:
        entry = {"name": display, "size": size, "size_gb": _gb(size), "image": is_image,
                 "voice": voice}
        if target is not None:
            entry["target"] = str(target)
        bucket.append(entry)

    def voice_of(name_low: str) -> str:
        for role, tokens in VOICE_TOKENS.items():
            if any(t in name_low for t in tokens):
                return role
        return ""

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
        try:
            size = real.stat().st_size      # симлинки и ярлыки: размер цели
        except OSError:
            continue                        # цель исчезла между взглядами — пропускаем
        if low.endswith(".gguf"):
            # диффузионность смотрим и по имени, и по архитектуре из заголовка:
            # «MiniMax-H3-Image» по токенам не узнать, а arch 'wan' всё выдаёт
            try:
                arch = gguf_meta(real).get("general.architecture", "")
            except Exception:
                arch = ""
            if arch in UNSUPPORTED_ARCHS:
                # видеоконвейеры/энкодеры движок не грузит никак — в выбор не даём
                out["skipped"].append(display)
                continue
            is_image = any(t in low for t in IMAGE_TOKENS) or arch in NOT_TEXT_ARCHS
            add(out["ggufs"], p, display, None if real is p else real, size,
                is_image, voice_of(low))
        elif low.endswith(".safetensors") and "vae" in low:
            add(out["vaes"], p, display, None if real is p else real, size, False)
    out["ggufs"].sort(key=lambda x: -x["size"])   # по байтам: округление ГБ давало бы ничьи
    return out


def _style_of(image_name: str) -> str | None:
    low = image_name.lower()
    for style, tokens in STYLE_BY_TOKEN:
        if any(t in low for t in tokens):
            return style
    return None


def pick(models_dir: Path | None = None, prefer_image: str = "", prefer_text: str = "",
         strict_encoder: bool = True) -> dict:
    """Собрать конфигурацию запуска из найденных файлов. None-поля — не нашли.

    Для каждой выбранной модели есть и имя (для отображения), и абсолютный
    путь (для движка): у ярлыка/симлинка путь ведёт к цели. strict_encoder —
    эвристика запуска «энкодер крупнее мастера не подключаем»: при горячей
    смене моделей (kcpps) художнику энкодер нужен всегда, там передают False.
    """
    scan = scan_models(models_dir)
    ggufs = scan["ggufs"]
    images = [g for g in ggufs if g["image"]]
    texts = [g for g in ggufs if not g["image"] and not g.get("voice")]
    tts = next((g for g in ggufs if g.get("voice") == "tts"), None)
    stt = next((g for g in ggufs if g.get("voice") == "stt"), None)

    def path_of(entry: dict | None) -> str | None:
        if not entry:
            return None
        return entry.get("target") or str(Path(scan["dir"]) / entry["name"])

    def _norm(name: str) -> str:
        return name.replace(chr(92), "/").split("/")[-1].lower()

    want_image = _norm(prefer_image) if prefer_image else ""
    want_text = _norm(prefer_text) if prefer_text else ""
    image = None
    if want_image:
        image = next((g for g in images if _norm(g["name"]) == want_image), None) \
            or next((g for g in ggufs if _norm(g["name"]) == want_image), None)
    if not image:
        # приоритет семейств как в прежнем батнике: zimage -> qwen -> pony -> прочие
        for style, _ in STYLE_BY_TOKEN:
            image = next((g for g in images if _style_of(g["name"]) == style), None)
            if image:
                break
        if not image and images:
            image = images[0]

    text = None
    if want_text:
        text = next((g for g in ggufs if _norm(g["name"]) == want_text), None)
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
        if encoder is None and not strict_encoder:
            # единственный кандидат — сам мастер (Qwen3VL мастером при художнике
            # qwen-image): горячей смене разрешаем совмещение ролей — движок
            # грузит файл дважды, отдельной копией для текст-энкодера картинок
            for hint in ENCODER_HINTS[style]:
                encoder = next((g for g in texts if hint in g["name"].lower()), None)
                if encoder:
                    break
    if encoder and text and strict_encoder and encoder.get("size", 0) >= text.get("size", 0):
        # «энкодер» не меньше самого мастера: роли перепутаны (мастер явно мелкий) —
        # текст важнее картинок, энкодер не подключаем. Горячая смена (strict_encoder=False)
        # энкодер оставляет: без него диффузионному художнику не с чем работать
        encoder = None

    vae = None
    if style in VAE_HINTS:
        vae = next((v for v in scan["vaes"]
                    if any(t in v["name"].lower() for t in VAE_HINTS[style])), None)

    # автотюн по железу: сколько слоёв мастера реально влезает в VRAM
    hw = detect_hardware()
    blocks = None
    if text and hw.get("vram_gb"):
        meta = gguf_meta(path_of(text) or "")
        try:
            blocks = int(meta.get("general.block_count") or 0) or None
        except (TypeError, ValueError):
            blocks = None
    tuned_gpul = autotune_gpul(gpul, text["size_gb"] if text else 0, hw, blocks)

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
            "tts": tts["name"] if tts else None,
            "tts_path": path_of(tts),
            "stt": stt["name"] if stt else None,
            "stt_path": path_of(stt),
            "style": style, "gpul": tuned_gpul, "steps": steps,
            "hw": {"gpu": hw.get("gpu_name", ""), "vram_gb": hw.get("vram_gb"),
                   "ram_gb": hw.get("ram_gb"), "layers_total": blocks},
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


def build_args(pk: dict, no_sd: bool = False, no_quantkv: bool = False,
               ctx: int = CONTEXT, admin: bool = False) -> list[str]:
    """Командная строка koboldcpp.exe по выбранной конфигурации.

    Пути — абсолютные (цели ярлыков/симлинков или файлы в папке моделей):
    движок запускается с cwd=stack/, голое имя файла его бы не нашло.
    no_sd — только текстовый мастер; no_quantkv — без квантования KV-кэша
    (часть архитектур с ним не поднимается). admin — включить админ-API
    горячей смены моделей (--admin/--admindir), см. build_kcpps.
    """
    args = [str(STACK_DIR / "koboldcpp.exe"),   # абсолютный путь: cwd запуска любой
            "--model", pk.get("text_path") or pk["text"]]
    if pk.get("image") and not no_sd:
        args += ["--sdmodel", pk.get("image_path") or pk["image"]]
        if pk.get("vae"):
            args += ["--sdvae", pk.get("vae_path") or pk["vae"]]
        else:
            args += ["--sdvaeauto"]
        if pk.get("encoder"):
            args += ["--sdllm", pk.get("encoder_path") or pk["encoder"]]
    args += ["--usecuda", "--gpulayers", str(pk.get("gpul", 12)),
             "--contextsize", str(ctx or CONTEXT)]
    if not no_quantkv:
        args += ["--quantkv", "q8_0"]
    if pk.get("image") and not no_sd:
        args += ["--sdflashattention"]
    if admin:
        args += ["--admin", "--admindir", str(MODELS_DIR.resolve())]
    if pk.get("tts"):
        args += ["--ttsmodel", pk.get("tts_path") or pk["tts"]]
    if pk.get("stt"):
        args += ["--transcribemodel", pk.get("stt_path") or pk["stt"]]
    args += ["--host", "127.0.0.1", "--port", str(pk.get("port", PORT))]
    return args


def build_kcpps(pk: dict, ctx: int = CONTEXT,
                drop_text: bool = False, drop_image: bool = False) -> dict:
    """Конфиг koboldcpp (.kcpps) для горячей смены моделей без рестарта.

    Плоский JSON с ключами как у CLI-флагов; недостающие поля при перезагрузке
    берутся из дефолтов запуска (reload_config сбрасывает args и накрывает
    файлом — опущенное поле означает «не грузить»). host/port не включаем:
    при смене модели движок сохраняет свои адрес и порт.

    drop_text — конфиг с nomodel: движок поднимется только с художником
    (ветка мастера ушла на внешний API); требует pk["image"], иначе движку
    нечего грузить вовсе — проверяет вызывающий. drop_image — конфиг без
    sd-полей: движок поднимется только с мастером.
    """
    cfg: dict = {}
    if drop_text:
        # тот же режим, что у встроенного автослипа KoboldCpp (swapReqType nomodel)
        cfg["nomodel"] = True
    else:
        cfg.update({
            "model": pk.get("text_path") or pk["text"],
            "gpulayers": int(pk.get("gpul", 12)),
            "contextsize": ctx or CONTEXT,
            # usecuda — список строк: движок делает "lowvram" in usecuda,
            # булеан роняет разбор конфига и экземпляр поднимается без моделей
            "usecuda": ["normal"],
            "quantkv": "q8_0",
        })
    if pk.get("image") and not drop_image:
        cfg["sdmodel"] = pk.get("image_path") or pk["image"]
        if pk.get("vae"):
            cfg["sdvae"] = pk.get("vae_path") or pk["vae"]
        if pk.get("encoder"):
            cfg["sdllm"] = pk.get("encoder_path") or pk["encoder"]
        cfg["sdflashattention"] = True
    if pk.get("tts"):
        cfg["ttsmodel"] = pk.get("tts_path") or pk["tts"]
    if pk.get("stt"):
        cfg["transcribemodel"] = pk.get("stt_path") or pk["stt"]
    return cfg


_ADMIN_SUPPORT: bool | None = None  # кэш проверки koboldcpp.exe


def engine_supports_admin() -> bool:
    """Знает ли установленный koboldcpp.exe флаги --admin/--admindir.

    Старый exe от незнакомого флага падает при запуске — флаги добавляем
    только после проверки --help. Нет exe/не удалось спросить — False
    (запуск работает, горячая смена моделей из веба недоступна).
    """
    global _ADMIN_SUPPORT
    if _ADMIN_SUPPORT is None:
        _ADMIN_SUPPORT = False
        exe = STACK_DIR / "koboldcpp.exe"
        if exe.is_file():
            try:
                out = subprocess.run([str(exe), "--help"], capture_output=True, timeout=40,
                                     text=True, encoding="utf-8", errors="replace")
                _ADMIN_SUPPORT = "--admin" in (out.stdout or "") + (out.stderr or "")
            except Exception:
                _ADMIN_SUPPORT = False
    return _ADMIN_SUPPORT


_LAUNCH_LOG = "kobold_launch.log"
_LOAD_TIMEOUT = 900  # секунд на загрузку моделей одной попытки (40 ГБ грузятся долго)


def _port_ready(port: int, timeout: float = 1.0) -> bool:
    """Отвечает ли порт движка (koboldcpp открывает его только после загрузки моделей)."""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def retry_ladder(base: dict) -> list[dict]:
    """Лестница попыток запуска: от конфигурации пользователя к самым безопасным.

    Каждая следующая ступень только ужесточает предыдущую (KV-квант, художник,
    слои в VRAM, контекст) — перебираем, пока движок не поднимется.
    """
    steps: list[dict] = [
        {},                                                    # как сконфигурировано
        {"no_quantkv": True},                                  # архитектура не любит KV-квант
        {"no_sd": True},                                       # освободить VRAM: только мастер
        {"no_quantkv": True, "no_sd": True},
        {"no_quantkv": True, "no_sd": True, "gpul_halve": True},
        {"no_quantkv": True, "no_sd": True, "gpul_zero": True, "ctx": 8192},  # минимум: CPU
    ]
    out, seen = [], []
    for st in steps:
        merged = {**base, **st}
        key = tuple(sorted(merged.items()))
        if key not in seen:
            seen.append(key)
            out.append(merged)
    return out


def _ladder_desc(flags: dict, base_gpul: int) -> str:
    bits = []
    if flags.get("no_quantkv"):
        bits.append("без KV-квантования")
    if flags.get("no_sd"):
        bits.append("без художника (только текст)")
    if flags.get("gpul_zero"):
        bits.append("без GPU (медленно, но запустится)")
    elif flags.get("gpul_halve"):
        bits.append(f"половина слоёв в VRAM ({max(1, base_gpul // 2)})")
    if flags.get("ctx"):
        bits.append(f"контекст {flags['ctx']}")
    return "как сконфигурировано" if not bits else ", ".join(bits)


def _looks_fatal(lines: list[str]) -> str | None:
    """Ошибка, которую перебор флагов не исправит (возвращаемая строка — подсказка)."""
    low = "\n".join(lines).lower()
    if "the reported gguf arch is" in low and _looks_fatal_arch(lines):
        return ("модель с не-текстовой архитектурой (генератор изображений/видео или "
                "энкодер) — текстовым мастером быть не может; выберите другую модель "
                "или возьмите автоподбор")
    if any(t in low for t in ("unknown model architecture", "unknown architecture",
                              "unrecognized", "arch this")):
        return "модель новее движка — обновите stack/koboldcpp.exe (koboldcpp releases)"
    if "chat template" in low and "not found" in low:
        return "у модели нет чат-шаблона (base-модель) — нужен instruct-вариант"
    return None


def _looks_fatal_arch(lines: list[str]) -> bool:
    """Arch из сообщения движка — не текстовая (wan/clip/t5 и прочие конвейеры)."""
    for l in lines:
        i = l.lower().find("the reported gguf arch is:")
        if i >= 0:
            arch = l[i + len("the reported gguf arch is:"):].strip().strip("'\"").lower()
            return arch in UNSUPPORTED_ARCHS or arch in NOT_TEXT_ARCHS
    return False


def _advice() -> None:
    _say("Что чаще всего помогает:")
    _say("  обновите stack/koboldcpp.exe — если архитектура модели движку незнакома")
    _say("  положите в stack/models/ менее требовательную модель мастера")
    _say("  полный лог всех попыток: stack/kobold_launch.log")


def _run_until_ready(cmd: list[str], port: int, lf, hold: list):
    """Крутить процесс, пока не поднимется порт (успех) или он не выйдет (провал).

    Лог с старта льётся в консоль и файл; после успеха (hold[0]=True) читатель
    продолжает сливать вывод движка в файл — иначе пайп забьётся и работающий
    koboldcpp зависнет на первом же логе. Возвращает (процесс|None, код|None,
    хвост_лога).
    """
    import queue as _q
    import threading
    from collections import deque
    try:
        proc = subprocess.Popen(cmd, cwd=str(STACK_DIR), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", bufsize=1)
    except OSError as exc:
        _say(f"Не удалось запустить koboldcpp.exe: {exc}")
        return None, 1, []

    hold[0] = False   # каждая попытка стартует с чистого hold: прошлая не должна слепить нас
    lines: _q.Queue = _q.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            try:
                lf.write(line)
                lf.flush()
            except Exception:
                pass
            if not hold[0]:
                lines.put(line)
        lines.put(None)  # вывод закрыт

    threading.Thread(target=_reader, daemon=True).start()
    tail: deque[str] = deque(maxlen=40)
    started = time.time()

    def _drain() -> None:
        while True:
            try:
                rest = lines.get(timeout=0.5)
            except _q.Empty:
                return
            if rest is None:
                return
            sys.stdout.write(rest)
            sys.stdout.flush()
            tail.append(rest)

    while True:
        try:
            line = lines.get(timeout=1.5)
        except _q.Empty:
            line = None
        if line is not None:
            sys.stdout.write(line)
            sys.stdout.flush()
            tail.append(line)
        if _port_ready(port):
            time.sleep(2.0)  # дать серверу осесть: некоторые сборки открывают порт до полной загрузки
            if proc.poll() is not None:  # поднялся и тут же умер — это провал
                _drain()   # hold не поднимаем: лестница должна видеть вывод следующих попыток
                return None, proc.returncode or 1, list(tail)
            hold[0] = True   # дальше вывод только в файл, консоль не спамим
            return proc, None, list(tail)
        if proc.poll() is not None:
            _drain()
            return None, proc.returncode or 1, list(tail)
        if time.time() - started > _LOAD_TIMEOUT:  # зависание без прогресса
            proc.kill()
            return None, 124, list(tail)


def launch_auto(pk: dict, base: dict, ctx_default: int) -> int:
    """Запустить koboldcpp, перебирая безопасные конфигурации, пока не поднимется.

    Для не разбирающегося в настройках пользователя: одного запуска батника
    достаточно — скрипт сам отключит KV-квант/художника/слои, если мешают.
    """
    import copy
    exe = STACK_DIR / "koboldcpp.exe"
    if not exe.is_file():
        _say("Не найден stack/koboldcpp.exe — положите движок в папку stack.")
        return 1
    if _port_ready(pk["port"]):
        _say(f"Порт {pk['port']} уже отвечает — KoboldCpp, похоже, уже запущен. Ничего не делаю.")
        return 0
    try:  # лог каждой сессии запуска — с чистого листа
        (STACK_DIR / _LAUNCH_LOG).write_text("", encoding="utf-8")
    except Exception:
        pass

    original_pk = copy.deepcopy(pk)   # если все попытки провалятся — веб не должен
    base_gpul = pk["gpul"]            # думать, что художника нет: откатим выбор
    admin = engine_supports_admin()   # горячая смена моделей из веба, если exe умеет
    ladder = retry_ladder(base)
    rc, tail = 1, []
    lf = (STACK_DIR / _LAUNCH_LOG).open("a", encoding="utf-8")
    hold = [False]
    try:
        for i, flags in enumerate(ladder, 1):
            pk["gpul"] = (0 if flags.get("gpul_zero")
                          else max(1, base_gpul // 2) if flags.get("gpul_halve") else base_gpul)
            if flags.get("no_sd"):
                pk["image"] = None
                pk["image_path"] = None
                pk["image_gb"] = 0
                pk["image_disabled"] = True
            save_pick(pk)  # веб сразу видит актуальный режим
            _say("")
            _say(f"== Попытка {i} из {len(ladder)}: {_ladder_desc(flags, base_gpul)}")
            cmd = build_args(pk, no_sd=bool(flags.get("no_sd")),
                             no_quantkv=bool(flags.get("no_quantkv")),
                             ctx=int(flags.get("ctx") or ctx_default), admin=admin)
            _say("Запуск: " + " ".join(cmd))
            proc, rc, tail = _run_until_ready(cmd, pk["port"], lf, hold)
            if proc is not None:
                _say("")
                _say(f"Движок поднялся на порту {pk['port']}. "
                     f"Режим: {_ladder_desc(flags, base_gpul)}.")
                _say("Окно можно оставить открытым; остановка — закрыть окно или Ctrl+C.")
                try:
                    return proc.wait()
                except KeyboardInterrupt:
                    proc.terminate()
                    return 0
                # lf не закрываем: нить-читатель дописывает хвост, каждая строка
                # уже во flush; файл закроет ОС при выходе процесса
            fatal = _looks_fatal(tail)
            if fatal:
                _say(f"Попытки бессмысленны: {fatal}.")
                _say("Последние строки лога:")
                for line in tail:
                    _say("  " + line.rstrip())
                original_pk["last_error"] = fatal
                save_pick(original_pk)
                return rc or 1
            _say("-- не поднялся, пробую более безопасную конфигурацию --")
    except KeyboardInterrupt:
        # прервали посреди лестницы: веб не должен думать, что художник отключён навсегда
        original_pk["last_error"] = "запуск прерван пользователем"
        save_pick(original_pk)
        _say("Остановлено пользователем; конфигурация в вебе возвращена к исходной.")
        return 130
    _say("")
    _say("Все варианты исчерпаны. Последние строки лога:")
    for line in tail:
        _say("  " + line.rstrip())
    _advice()
    original_pk["last_error"] = "движок не поднялся ни в одном режиме"
    save_pick(original_pk)
    return rc or 1


def _say(msg: str) -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    print(msg)


def _menu(title: str, entries: list[str], input_fn, say) -> int:
    """Показать нумерованный список и вернуть индекс; 0 — «автоматически».

    Пустой ввод (Enter) и неинтерактивный stdin (EOF) дают автодетект;
    пять неверных вводов подряд — тоже, чтобы не зацикливать запуск.
    """
    say("")
    say(title)
    for i, e in enumerate(entries):
        say(f"  {i}. {e}")
    for _ in range(5):
        try:
            raw = (input_fn("Ваш выбор [0]: ") or "").strip()
        except (EOFError, OSError):
            return 0
        if not raw:
            return 0
        if raw.isdigit() and int(raw) < len(entries):
            return int(raw)
        say(f"Введите число от 0 до {len(entries) - 1} или просто Enter.")
    return 0


def choose_models(scan: dict | None = None, input_fn=input, say=_say,
                  ask_text: bool = True, ask_image: bool = True) -> dict | None:
    """Интерактивный выбор мастера и художника из найденных моделей.

    Возвращает {"text": имя, "image": имя, "no_sd": bool} — пустые поля
    означают автодетект (так же, как флаги --text/--image без значения).
    None — выбирать не из чего. Явные переопределения (--text/--image/--no-sd)
    гасят соответствующий вопрос: пользователь уже решил.
    """
    scan = scan if scan is not None else scan_models()
    ggufs = scan.get("ggufs") or []
    if not ggufs:
        return None
    texts = [g for g in ggufs if not g["image"] and not g.get("voice")]
    images = [g for g in ggufs if g["image"]]
    out = {"text": "", "image": "", "no_sd": False}

    say("")
    say("Выбор моделей (Enter — автоматический подбор)")
    if scan.get("skipped"):
        say(f"  (пропущены как несовместимые с движком: {', '.join(scan['skipped'])})")
    if ask_text and len(texts) >= 2:
        entries = [f"автоматически (крупнейший GGUF: {texts[0]['name']})"]
        entries += [f"{g['name']} ({g['size_gb']} ГБ)" for g in texts]
        idx = _menu("Мастер (текстовая модель):", entries, input_fn, say)
        if idx > 0:
            out["text"] = texts[idx - 1]["name"]
    if ask_image and images:
        entries = ["автоматически (zimage -> qwen -> pony -> прочие)"]
        entries += [f"{g['name']} ({g['size_gb']} ГБ, стиль {_style_of(g['name']) or 'неизвестен'})"
                    for g in images]
        entries.append("без художника (только текст)")
        idx = _menu("Художник (модель картинок):", entries, input_fn, say)
        if idx == len(entries) - 1:
            out["no_sd"] = True
        elif idx > 0:
            out["image"] = images[idx - 1]["name"]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Автодетект моделей KoboldCpp для «Сказителя»")
    ap.add_argument("--launch", action="store_true", help="запустить koboldcpp.exe (иначе только показать)")
    ap.add_argument("--choose", action="store_true",
                    help="спросить у пользователя модели мастера и художника (меню)")
    ap.add_argument("--auto", action="store_true",
                    help="без вопросов даже при --choose (для запуска полного стека)")
    ap.add_argument("--text", default="", help="переопределить модель мастера (имя файла)")
    ap.add_argument("--image", default="", help="переопределить модель художника (имя файла)")
    ap.add_argument("--gpul", type=int, default=0, help="переопределить число слоёв LLM в VRAM")
    ap.add_argument("--no-sd", action="store_true", help="только мастер: без художника (освобождает VRAM)")
    ap.add_argument("--no-quantkv", action="store_true", help="без квантования KV-кэша (помогает ряду архитектур)")
    ap.add_argument("--ctx", type=int, default=CONTEXT, help=f"размер контекста (по умолчанию {CONTEXT})")
    ap.add_argument("--port", type=int, default=PORT)
    a = ap.parse_args(argv)

    # выбор моделей: явные флаги важнее меню, меню включается только в живом
    # терминале (start_game*.bat передаёт --auto — полный стек не спрашивает)
    prefer_text, prefer_image, no_sd = a.text, "" if a.no_sd else a.image, a.no_sd
    if a.choose and not a.auto and sys.stdin and sys.stdin.isatty():
        sel = choose_models(ask_text=not a.text, ask_image=not (a.image or a.no_sd))
        if sel:
            prefer_text = sel["text"] or prefer_text
            if sel["no_sd"]:
                no_sd, prefer_image = True, ""
            elif sel["image"]:
                prefer_image = sel["image"]
    pk = pick(prefer_text=prefer_text, prefer_image=prefer_image)
    if a.gpul:
        pk["gpul"] = a.gpul
    pk["port"] = a.port
    if no_sd:
        pk["image"] = None
        pk["image_path"] = None
        pk["image_gb"] = 0

    hw = pk.get("hw") or {}
    if hw.get("vram_gb"):
        gpu = hw.get("gpu") or "GPU"
        layers = hw.get("layers_total")
        _say(f"Железо: {gpu}, VRAM {hw['vram_gb']} ГБ, RAM {hw.get('ram_gb', '?')} ГБ"
             + (f" (в модели {layers} слоёв)" if layers else ""))
    else:
        _say("Железо: VRAM не определилась — слои LLM по пресету (автотюн выключен)")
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
        _say("Художник (арт):  не задействован (не найден или --no-sd)")
    total_layers = (pk.get("hw") or {}).get("layers_total")
    _say(f"Слои LLM в VRAM: {pk['gpul']}" + (f" из {total_layers}" if total_layers else "")
         + f", шаги картинок: {pk['steps']}")

    if not a.launch:
        _say("Сухой прогон: " + " ".join(build_args(pk, no_sd=a.no_sd, no_quantkv=a.no_quantkv,
                                                   ctx=a.ctx, admin=engine_supports_admin())))
        return 0

    # автоматика: перебираем безопасные конфигурации, пока движок не поднимется;
    # флаги пользователя — стартовая точка (их не включаем обратно)
    _say("Лог всех попыток: " + str(STACK_DIR / _LAUNCH_LOG))
    try:
        return launch_auto(pk, {"no_sd": a.no_sd, "no_quantkv": a.no_quantkv}, a.ctx)
    except KeyboardInterrupt:
        _say("Остановлено пользователем.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
