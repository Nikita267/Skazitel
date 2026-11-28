# -*- coding: utf-8 -*-
"""Сборка релиза: тесты -> версия -> коммит -> тег -> пуш. Дальше GitHub Actions
прогоняет тесты заново, собирает zip (git archive) и создаёт Release с заметками
из коммитов между тегами (.github/workflows/release.yml).

Запуск из корня репозитория:
  python stack/make_release.py 1.3.0            # конкретная версия
  python stack/make_release.py --bump patch     # 1.2.3 -> 1.2.4 (minor/major аналогично)
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PY = ROOT / "app" / "config.py"
_VERSION_RE = re.compile(r'APP_VERSION = "(\d+\.\d+\.\d+)"')


def read_version() -> str:
    m = _VERSION_RE.search(CONFIG_PY.read_text(encoding="utf-8"))
    if not m:
        raise SystemExit(f"в {CONFIG_PY} не найдена строка APP_VERSION = \"x.y.z\"")
    return m.group(1)


def write_version(version: str) -> None:
    src = CONFIG_PY.read_text(encoding="utf-8")
    new, n = _VERSION_RE.subn(f'APP_VERSION = "{version}"', src, count=1)
    if n != 1:
        raise SystemExit("не удалось заменить APP_VERSION")
    CONFIG_PY.write_text(new, encoding="utf-8")


def bump_version(version: str, part: str) -> str:
    """1.2.3 + patch/minor/major -> 1.2.4 / 1.3.0 / 2.0.0."""
    major, minor, patch = (int(x) for x in version.split("."))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise SystemExit(f"неизвестная часть версии: {part} (patch|minor|major)")


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if argv[0] == "--bump":
        version = bump_version(read_version(), argv[1] if len(argv) > 1 else "patch")
    else:
        version = argv[0].lstrip("v")
        if not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise SystemExit(f"версия должна быть вида X.Y.Z, получено: {argv[0]}")

    dirty = _git("status", "--porcelain").stdout.strip()
    if dirty:
        print("Рабочее дерево не чистое — закоммитьте или спрячьте изменения:")
        print(dirty[:500])
        return 1
    tag = f"v{version}"
    if _git("rev-parse", tag).returncode == 0:
        print(f"Тег {tag} уже существует")
        return 1

    print(f"== Прогон тестов перед релизом {tag} (было: v{read_version()})")
    r = subprocess.run([sys.executable, "stack/run_tests.py"], cwd=ROOT)
    if r.returncode != 0:
        print("Тесты красные — релиз отменён")
        return 1

    write_version(version)
    for args in (("add", "app/config.py"),
                 ("commit", "-m", f"Релиз {tag}"),
                 ("tag", tag)):
        g = _git(*args)
        if g.returncode != 0:
            print("git " + " ".join(args), "->", g.stderr.strip()[:300])
            return 1
    for args in (("push", "origin", "main"), ("push", "origin", tag)):
        g = _git(*args)
        if g.returncode != 0:
            print("git " + " ".join(args), "->", g.stderr.strip()[:300])
            print("Тег создан локально; запушите вручную: git push origin main --tags")
            return 1
    print(f"Готово: {tag} запушен. GitHub Actions прогонит тесты и соберёт Release")
    print("с zip-архивом и заметками из коммитов: https://github.com/Nikita267/Skazitel/actions")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
