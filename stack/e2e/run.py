# -*- coding: utf-8 -*-
"""Прогон e2e-сценария в настоящем браузере.

Поднимает приложение с фейковым движком (server.py) на свободном порту, гоняет
Playwright-сценарий (scenario.js), гасит сервер. Код возврата — код сценария.

Сценарий гоняет CI (job e2e в tests.yml): по принципу 2 плана развития
Playwright — только для тестов и только в CI, локально он не нужен. Если всё же
нужно прогнать у себя, один раз поставьте playwright и браузер:
    npm install                     # в stack/e2e
    npx playwright install chromium # там же; можно не качать браузер:
                                    # E2E_CHANNEL=chrome или msedge возьмёт системный

Запуск: python stack/e2e/run.py
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    server = subprocess.Popen([sys.executable, str(HERE / "server.py"), "--port", str(port)],
                              cwd=ROOT, env=env)
    try:
        for _ in range(100):                      # до 20 секунд на импорт приложения
            if server.poll() is not None:
                print("сервер e2e упал при старте")
                return 2
            try:
                if httpx.get(base + "/api/games", timeout=1.0).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        else:
            print("сервер e2e не поднялся за 20 секунд")
            return 2

        r = subprocess.run(["node", str(HERE / "scenario.js"), base], cwd=ROOT, env=env)
        return r.returncode
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()


if __name__ == "__main__":
    sys.exit(main())
