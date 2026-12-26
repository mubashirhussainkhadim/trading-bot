#!/usr/bin/env python3
"""
=============================================================
  Mubashir AI Trading Bot — Self-Sufficient Launcher
  Usage:  python run.py [--bot-only | --dashboard-only]
=============================================================
This script is 100% self-sufficient:
  1. Creates a Python virtual environment if it doesn't exist
  2. Installs / upgrades all dependencies automatically
  3. Installs the trading_bot package in editable mode
  4. Launches the dashboard API + trading bot together
     (or individually via flags)
=============================================================
"""

import sys
import os
import subprocess
import argparse
import time
import signal
import threading
from pathlib import Path

# ── Paths ───────────────────────────────────────────────────────────────────
ROOT       = Path(__file__).resolve().parent
VENV_DIR   = ROOT / "venv"
REQ_FILE   = ROOT / "trading_bot" / "requirements.txt"
SETUP_FILE = ROOT / "setup.py"

# Use the OS python3 to bootstrap
PYTHON_EXEC = sys.executable  # whichever python ran this file


# ── Helpers ─────────────────────────────────────────────────────────────────
def _log(msg, color="\033[96m"):
    reset = "\033[0m"
    print(f"{color}[Launcher]{reset} {msg}", flush=True)

def _error(msg):
    print(f"\033[91m[ERROR]\033[0m {msg}", flush=True)

def _ok(msg):
    _log(msg, color="\033[92m")

def _section(title):
    bar = "─" * 55
    print(f"\n\033[1;35m{bar}\n  {title}\n{bar}\033[0m", flush=True)


# ── 1. Virtual-env bootstrap ─────────────────────────────────────────────────
def ensure_venv():
    _section("Step 1 — Virtual Environment")
    venv_python = VENV_DIR / "bin" / "python"

    if not venv_python.exists():
        _log("Creating virtual environment …")
        result = subprocess.run(
            [PYTHON_EXEC, "-m", "venv", str(VENV_DIR)],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            _error(f"Failed to create venv:\n{result.stderr}")
            sys.exit(1)
        _ok("Virtual environment created.")
    else:
        _ok(f"Virtual environment found at {VENV_DIR}")

    return str(venv_python)


# ── 2. Install dependencies ──────────────────────────────────────────────────
def install_deps(venv_python: str):
    _section("Step 2 — Installing Dependencies")
    pip = str(VENV_DIR / "bin" / "pip")

    # Upgrade pip silently
    subprocess.run(
        [pip, "install", "--quiet", "--upgrade", "pip"],
        check=True
    )

    # Install from requirements.txt
    if REQ_FILE.exists():
        _log(f"Installing from {REQ_FILE} …")
        result = subprocess.run(
            [pip, "install", "--quiet", "-r", str(REQ_FILE)],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            _error(f"Dependency install failed:\n{result.stderr}")
            sys.exit(1)
        _ok("Requirements installed.")

    # Also install httpx & certifi (dashboard needs them)
    subprocess.run(
        [pip, "install", "--quiet", "httpx", "certifi", "uvicorn[standard]"],
        check=True
    )

    # Install the package itself in editable mode (fixes ModuleNotFoundError)
    if SETUP_FILE.exists():
        _log("Installing trading_bot package (editable mode) …")
        result = subprocess.run(
            [pip, "install", "--quiet", "-e", str(ROOT)],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            _error(f"Package install failed:\n{result.stderr}")
            sys.exit(1)
        _ok("trading_bot package installed successfully.")


# ── 3. Environment sanity check ──────────────────────────────────────────────
def check_env():
    _section("Step 3 — Environment Check")
    env_file = ROOT / "trading_bot" / "config" / ".env"
    if not env_file.exists():
        _error(f".env file not found at {env_file}")
        _error("Please create trading_bot/config/.env with your API keys.")
        sys.exit(1)

    from dotenv import load_dotenv
    load_dotenv(env_file)

    mode = os.getenv("TRADING_MODE", "TEST").upper()
    
    if mode == "LIVE":
        api_key    = os.getenv("LIVE_API_KEY", "")
        api_secret = os.getenv("LIVE_API_SECRET", "")
    else:
        api_key    = os.getenv("TEST_API_KEY", "")
        api_secret = os.getenv("TEST_API_SECRET", "")

    if not api_key or api_key.startswith("your_") or api_key == "KD69e...": # Basic placeholder check
        _error(f"{mode}_API_KEY is missing or placeholder in .env")
        sys.exit(1)
    if not api_secret or api_secret.startswith("your_"):
        _error(f"{mode}_API_SECRET is missing or placeholder in .env")
        sys.exit(1)

    _ok(f"API keys for {mode} found ✓")

    pairs = os.getenv("TRADING_PAIRS", "AUTO").strip().upper()
    tf    = os.getenv("TIMEFRAME", "1m")
    max_p = os.getenv("MAX_PAIRS", "50")

    print(f"  Mode       : {'🔴 LIVE' if mode == 'LIVE' else '🟡 TEST (DEMO)'}")
    if pairs == "AUTO":
        print(f"  Pairs      : 🌐 AUTO — top {max_p} USDT pairs by volume")
    else:
        print(f"  Pairs      : {pairs}")
    print(f"  Timeframe  : {tf}")



# ── 4. Process launchers ─────────────────────────────────────────────────────
processes = []

def _stream_output(proc, prefix, color):
    reset = "\033[0m"
    for line in iter(proc.stdout.readline, b""):
        text = line.decode("utf-8", errors="replace").rstrip()
        if text:
            print(f"{color}[{prefix}]{reset} {text}", flush=True)


def free_port(port: int):
    """Kill any process already using the given port so we can bind to it."""
    try:
        result = subprocess.run(
            ["lsof", "-ti", f":{port}"],
            capture_output=True, text=True
        )
        pids = result.stdout.strip().split()
        if pids:
            for pid in pids:
                try:
                    os.kill(int(pid), signal.SIGTERM)
                    _log(f"Freed port {port} (killed PID {pid})", color="\033[93m")
                except (ProcessLookupError, PermissionError):
                    pass  # PID already gone or not ours to kill
            time.sleep(1)
    except FileNotFoundError:
        pass  # lsof not available


def launch_dashboard(venv_python: str):
    free_port(8000)   # Kill any stale process holding the port
    _log("Starting Dashboard API on http://localhost:8000 …", color="\033[94m")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen(
        [venv_python, "-m", "trading_bot.dashboard_api"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    processes.append(proc)
    t = threading.Thread(
        target=_stream_output, args=(proc, "Dashboard", "\033[94m"), daemon=True
    )
    t.start()
    return proc


def launch_bot(venv_python: str):
    _log("Starting Trading Bot …", color="\033[92m")
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen(
        [venv_python, "-m", "trading_bot.main"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    processes.append(proc)
    t = threading.Thread(
        target=_stream_output, args=(proc, "Bot     ", "\033[92m"), daemon=True
    )
    t.start()
    return proc


# ── 5. Graceful shutdown ─────────────────────────────────────────────────────
def _shutdown(sig, frame):
    print("\n\033[93m[Launcher] Shutting down all processes …\033[0m", flush=True)
    for p in processes:
        try:
            p.terminate()
        except Exception:
            pass
    time.sleep(1)
    for p in processes:
        try:
            p.kill()
        except Exception:
            pass
    print("\033[93m[Launcher] Goodbye!\033[0m")
    sys.exit(0)


# ── Main ─────────────────────────────────────────────────────────────────────
def main():
    parser = argparse.ArgumentParser(description="Mubashir AI Trading Bot Launcher")
    parser.add_argument("--bot-only",       action="store_true", help="Only run the trading bot")
    parser.add_argument("--dashboard-only", action="store_true", help="Only run the dashboard")
    parser.add_argument("--skip-install",   action="store_true", help="Skip dependency install (faster restart)")
    args = parser.parse_args()

    _log(f"Mubashir AI Trading Bot — starting up")

    signal.signal(signal.SIGINT,  _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    venv_python = ensure_venv()

    if not args.skip_install:
        install_deps(venv_python)

    # Re-exec inside the venv python if we're not already in it
    if sys.executable != venv_python and not args.skip_install:
        _log("Re-launching inside virtual environment …")
        os.execv(venv_python, [venv_python, __file__, "--skip-install"] + sys.argv[1:])

    check_env()

    _section("Step 4 — Launching Services")

    if not args.bot_only:
        launch_dashboard(venv_python)
        time.sleep(2)  # Give dashboard time to bind port

    if not args.dashboard_only:
        launch_bot(venv_python)

    _section("✅  All Systems Running")
    if not args.bot_only:
        _ok("Dashboard → http://localhost:8000")
    _ok("Press Ctrl+C to stop all processes.\n")

    # Keep alive — only abort if ALL processes have exited
    while True:
        dead = [p for p in processes if p.poll() is not None]
        if len(dead) == len(processes):
            _error("All processes have exited. Shutting down.")
            _shutdown(None, None)
        time.sleep(2)


if __name__ == "__main__":
    main()
