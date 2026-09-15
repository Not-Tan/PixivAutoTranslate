"""Windowless Windows launcher; supervised by Task Scheduler."""

from __future__ import annotations

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import msvcrt
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from urllib.parse import urlparse
from urllib.request import ProxyHandler, build_opener


ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
STATE = BACKEND / ".cache"
LOG = logging.getLogger("pixiv.launcher")


def command() -> list[str]:
    # The extension polls job status more than once a second per page; logging
    # each request would bury startup errors and fill the rotating log in days.
    return [str(PYTHON), "-u", "-m", "uvicorn", "pixiv_translate.app:app",
            "--app-dir", "src", "--host", "127.0.0.1", "--port", "8000",
            "--env-file", ".env", "--no-access-log"]


def ollama_ready(base_url: str) -> bool:
    try:
        with build_opener(ProxyHandler({})).open(
            base_url.rstrip("/") + "/api/tags", timeout=2
        ) as reply:
            return isinstance(json.load(reply).get("models"), list)
    except (OSError, ValueError, AttributeError):
        return False


def wait_for_ollama(base_url: str, seconds: int) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ollama_ready(base_url):
            return True
        time.sleep(2)
    return False


def ensure_ollama(base_url: str) -> subprocess.Popen | None:
    parsed = urlparse(base_url)
    if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise RuntimeError("Ollama must use an HTTP loopback URL.")
    if ollama_ready(base_url):
        return None
    LOG.info("Waiting up to 30 seconds for Ollama's Windows startup.")
    if wait_for_ollama(base_url, 30):
        return None
    executable = shutil.which("ollama")
    if not executable:
        candidate = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/ollama.exe"
        if candidate.is_file():
            executable = str(candidate)
    if not executable:
        raise RuntimeError("Ollama was not found. Install/start the Ollama Windows application.")
    LOG.info("Starting local Ollama server.")
    environment = os.environ.copy()
    environment["OLLAMA_HOST"] = parsed.netloc
    process = subprocess.Popen(
        [executable, "serve"], env=environment,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if wait_for_ollama(base_url, 120):
        # Another Ollama instance may have won the startup race.
        return process if process.poll() is None else None
    stop_child(process)
    raise RuntimeError("Ollama did not become ready within 120 seconds; check Ollama's logs.")


def stop_child(process: subprocess.Popen | None) -> None:
    if process is not None and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Validate installation without starting servers.")
    args = parser.parse_args()
    if not PYTHON.is_file() or not (BACKEND / ".env").is_file():
        raise RuntimeError("The root .venv and backend/.env must exist before enabling startup.")
    os.chdir(BACKEND)
    from dotenv import load_dotenv
    load_dotenv(BACKEND / ".env", override=True)
    import uvicorn  # noqa: F401 -- validate the installed environment
    if args.check:
        print(json.dumps({"python": str(PYTHON), "working_directory": str(BACKEND),
                          "command": command(), "log": str(STATE / "logs/startup.log")}))
        return 0

    (STATE / "logs").mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(STATE / "logs/startup.log", maxBytes=5_000_000,
                                 backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    lock = (STATE / "background-backend.lock").open("a+b")
    lock.seek(0, 2)
    if lock.tell() == 0:
        lock.write(b"0")
        lock.flush()
    lock.seek(0)
    try:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        LOG.info("A background launcher is already running; skipping duplicate.")
        lock.close()
        return 0

    backend_process = None
    ollama_process = None
    try:
        with socket.socket() as probe:
            probe.settimeout(2)
            if probe.connect_ex(("127.0.0.1", 8000)) == 0:
                raise RuntimeError("Port 8000 is already in use. Close the manually started backend; Task Scheduler will retry.")
        if os.getenv("PIXIV_AT_TRANSLATOR_PROVIDER", "mock").lower() == "ollama":
            ollama_process = ensure_ollama(os.getenv("PIXIV_AT_OLLAMA_URL", "http://127.0.0.1:11434"))
        LOG.info("Starting backend on 127.0.0.1:8000; model warmup may take several minutes.")
        environment = os.environ.copy()
        environment["PYTHONIOENCODING"] = "utf-8"
        backend_process = subprocess.Popen(
            command(), cwd=BACKEND, env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        for line in backend_process.stdout:
            LOG.info(line.rstrip())
        code = backend_process.wait()
        LOG.error("Backend exited with code %s; Task Scheduler will retry.", code)
        return code or 1
    except Exception:
        LOG.exception("Background startup failed; Task Scheduler will retry.")
        return 1
    finally:
        stop_child(backend_process)
        stop_child(ollama_process)
        lock.close()


if __name__ == "__main__":
    raise SystemExit(main())
