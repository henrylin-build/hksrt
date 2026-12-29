"""Standalone macOS .app launcher for HKSRT (Apple Silicon MLX Subtitle Workstation)."""

from __future__ import annotations

import argparse
import logging
import multiprocessing
import os
import signal
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path


def _configure_frozen_env() -> Path:
    """Ensure writable data, logs, and model cache dirs exist before importing backend/HF."""
    app_support = Path.home() / "Library" / "Application Support" / "HKSRT"
    logs_dir = app_support / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    if getattr(sys, "frozen", False):
        if not os.environ.get("HKSRT_DATA_DIR"):
            data_dir = app_support / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            os.environ["HKSRT_DATA_DIR"] = str(data_dir)
        if not os.environ.get("HF_HOME") and not os.environ.get("HF_HUB_CACHE"):
            models_dir = app_support / "models"
            models_dir.mkdir(parents=True, exist_ok=True)
            os.environ["HF_HOME"] = str(models_dir)
        # Ensure bundled static ffmpeg/ffprobe are also visible on PATH for any subprocesses
        meipass = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        exe_parent = Path(sys.executable).resolve().parent
        bin_candidates = [
            meipass / "bin",
            exe_parent / "_internal" / "bin",
            exe_parent / "bin",
            exe_parent.parent / "Resources" / "bin",
            exe_parent.parent / "Frameworks" / "bin",
        ]
        prepend = [str(p) for p in bin_candidates if p.is_dir()]
        if prepend:
            cur_path = os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")
            os.environ["PATH"] = os.pathsep.join(prepend + [cur_path])

    custom_log = os.environ.get("HKSRT_LOG_FILE")
    if custom_log:
        custom_path = Path(custom_log).expanduser()
        custom_path.parent.mkdir(parents=True, exist_ok=True)
        return custom_path
    return logs_dir / "backend.log"


def _setup_logging(log_file: Path) -> None:
    handlers: list[logging.Handler] = []
    # When launched as a Tauri sidecar, Tauri already redirects stdout/stderr to backend.log.
    # Avoid opening a competing FileHandler(mode="w") that would duplicate or truncate log output.
    stderr_only = os.environ.get("HKSRT_LOG_STDERR_ONLY", "").strip().lower() in ("1", "true", "yes")
    if not stderr_only or sys.stderr is None:
        handlers.append(logging.FileHandler(log_file, mode="w", encoding="utf-8"))
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
    )


def _find_available_port(host: str, preferred: int, span: int = 20) -> int:
    for port in range(preferred, preferred + span):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def _open_browser_when_ready(url: str, health_url: str, stop_event: threading.Event) -> None:
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline and not stop_event.is_set():
        try:
            with urllib.request.urlopen(health_url, timeout=1.0) as resp:
                if resp.status == 200:
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.25)


def main() -> None:
    multiprocessing.freeze_support()

    parser = argparse.ArgumentParser(description="HKSRT Local Subtitle Workstation")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("HKSRT_PORT", "8766")))
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open the web UI")
    args, _unknown = parser.parse_known_args()

    log_file = _configure_frozen_env()
    _setup_logging(log_file)
    logger = logging.getLogger("hksrt.launcher")

    # When launched headless/managed (e.g. Tauri sidecar with --no-browser), bind the requested
    # port directly so the parent launcher's health poll targets the exact listening port.
    port = args.port if args.no_browser else _find_available_port(args.host, args.port)
    url = f"http://{args.host}:{port}/"
    health_url = f"http://{args.host}:{port}/api/health"
    logger.info("Starting HKSRT on %s (frozen=%s)", url, getattr(sys, "frozen", False))

    import uvicorn

    from backend.main import app

    stop_event = threading.Event()
    if not args.no_browser:
        threading.Thread(
            target=_open_browser_when_ready,
            args=(url, health_url, stop_event),
            daemon=True,
        ).start()

    uvicorn_kwargs: dict[str, object] = {
        "app": app,
        "host": args.host,
        "port": port,
        "log_level": "info",
        "access_log": False,
    }
    if sys.stderr is None:
        uvicorn_kwargs["log_config"] = None
    config = uvicorn.Config(**uvicorn_kwargs)
    server = uvicorn.Server(config)

    def _handle_sig(_signum, _frame):
        stop_event.set()
        server.should_exit = True

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    try:
        server.run()
    finally:
        stop_event.set()
        logger.info("HKSRT server exited cleanly.")


if __name__ == "__main__":
    main()
