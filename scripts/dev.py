"""Nyalakan dan matikan API (uvicorn --reload) dan bot Telegram mode dev (scripts.dev_bot) sekaligus.

    python -m scripts.dev start            # API + bot di latar belakang, log ke data/dev/*.log
    python -m scripts.dev start api        # hanya API (atau: bot)
    python -m scripts.dev stop             # matikan keduanya (atau: stop api / stop bot)
    python -m scripts.dev restart [api|bot]
    python -m scripts.dev status           # jalan atau tidak, plus cek /health API
    python -m scripts.dev logs [api|bot]   # ikuti log (Ctrl+C keluar, proses tetap jalan)
    python -m scripts.dev run              # keduanya di terminal ini; Ctrl+C mematikan keduanya
    python scripts/dev.py                  # tanpa argumen = run (bisa lewat tombol Run di VS Code)

Port API diambil dari --port atau API_PORT (default 8001, sama dengan API_BASE_URL bawaan bot).
Proses dijalankan dengan Python yang sama dengan skrip ini, jadi aktifkan venv dulu.
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUN_DIR = ROOT / "data" / "dev"
IS_WINDOWS = os.name == "nt"
SERVICES = ("api", "bot")
STOP_TIMEOUT = 10.0


def command_for(service: str, port: int) -> list[str]:
    if service == "api":
        return [sys.executable, "-m", "uvicorn", "app.main:app", "--reload", "--port", str(port)]
    return [sys.executable, "-m", "scripts.dev_bot"]


def pid_file(service: str) -> Path:
    return RUN_DIR / f"{service}.pid"


def log_file(service: str) -> Path:
    return RUN_DIR / f"{service}.log"


def is_alive(pid: int) -> bool:
    if IS_WINDOWS:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_pid(service: str) -> int | None:
    """PID yang tercatat dan masih hidup; file PID basi dihapus."""
    f = pid_file(service)
    try:
        pid = int(f.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None
    if is_alive(pid):
        return pid
    f.unlink(missing_ok=True)
    return None


def popen_group_kwargs() -> dict:
    # Grup proses sendiri, supaya proses anak (worker uvicorn, bot di bawah watchfiles) ikut dimatikan.
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def start(service: str, port: int) -> bool:
    pid = read_pid(service)
    if pid:
        print(f"[{service}] sudah jalan (PID {pid}).")
        return True
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    log = open(log_file(service), "ab")
    log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} mulai {service} =====\n".encode())
    log.flush()
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    proc = subprocess.Popen(command_for(service, port), cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, env=env, **popen_group_kwargs())
    log.close()
    pid_file(service).write_text(str(proc.pid))
    time.sleep(1.5)
    if proc.poll() is not None:
        pid_file(service).unlink(missing_ok=True)
        print(f"[{service}] gagal jalan (kode {proc.returncode}). Lihat {log_file(service).relative_to(ROOT)}:")
        print(tail(log_file(service), 15))
        return False
    print(f"[{service}] jalan (PID {proc.pid}), log: {log_file(service).relative_to(ROOT)}")
    return True


def kill_tree(pid: int, sig: int | None = None) -> None:
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        return
    try:
        os.killpg(pid, sig if sig is not None else signal.SIGINT)
    except ProcessLookupError:
        pass


def stop(service: str) -> None:
    pid = read_pid(service)
    if not pid:
        print(f"[{service}] tidak sedang jalan.")
        return
    # SIGINT dulu (setara Ctrl+C, uvicorn dan bot berhenti dengan rapi), lalu paksa bila tidak berhenti.
    kill_tree(pid)
    deadline = time.monotonic() + STOP_TIMEOUT
    while time.monotonic() < deadline and is_alive(pid):
        time.sleep(0.2)
    if is_alive(pid):
        print(f"[{service}] tidak berhenti dalam {STOP_TIMEOUT:.0f} detik, dipaksa.")
        kill_tree(pid, signal.SIGKILL if not IS_WINDOWS else None)
    pid_file(service).unlink(missing_ok=True)
    print(f"[{service}] berhenti.")


def api_health(port: int) -> str:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
            return f"/health {r.status}"
    except Exception as e:  # noqa: BLE001 - hanya untuk ditampilkan
        return f"/health belum menjawab ({e.__class__.__name__})"


def status(port: int) -> None:
    for s in SERVICES:
        pid = read_pid(s)
        extra = f", {api_health(port)}" if s == "api" and pid else ""
        print(f"[{s}] {'jalan (PID %d)' % pid if pid else 'mati'}{extra}")


def tail(path: Path, n: int) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-n:])
    except FileNotFoundError:
        return "(belum ada log)"


def follow_logs(services: list[str]) -> None:
    files = {s: log_file(s) for s in services}
    for s, f in files.items():
        print(f"----- {s}: {f.relative_to(ROOT)} -----")
        print(tail(f, 20))
    positions = {s: (f.stat().st_size if f.exists() else 0) for s, f in files.items()}
    try:
        while True:
            for s, f in files.items():
                if not f.exists():
                    continue
                size = f.stat().st_size
                if size < positions[s]:
                    positions[s] = 0
                if size > positions[s]:
                    with open(f, "rb") as fh:
                        fh.seek(positions[s])
                        chunk = fh.read().decode(errors="replace")
                    positions[s] = size
                    for line in chunk.splitlines():
                        print(f"[{s}] {line}" if len(files) > 1 else line, flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass


def run_foreground(services: list[str], port: int) -> int:
    """Jalankan di terminal ini dengan keluaran digabung (juga ke data/dev/*.log); Ctrl+C mematikan semuanya."""
    for s in services:
        if read_pid(s):
            print(f"[{s}] sudah jalan di latar belakang. Matikan dulu: python -m scripts.dev stop {s}")
            return 1
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    procs: dict[str, subprocess.Popen] = {}

    # Ditutup lewat kill atau terminalnya ditutup: bersihkan anak-anaknya juga, sama seperti Ctrl+C.
    def interrupt(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, interrupt)
    if not IS_WINDOWS:
        signal.signal(signal.SIGHUP, interrupt)

    RUN_DIR.mkdir(parents=True, exist_ok=True)

    def pump(name: str, p: subprocess.Popen) -> None:
        # tampil di terminal sekaligus disimpan ke data/dev/<nama>.log (sama seperti mode start)
        with open(log_file(name), "ab") as log:
            log.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} mulai {name} (run) =====\n".encode())
            for line in iter(p.stdout.readline, b""):
                log.write(line)
                log.flush()
                print(f"[{name}] {line.decode(errors='replace').rstrip()}", flush=True)

    try:
        for s in services:
            p = subprocess.Popen(command_for(s, port), cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, env=env, **popen_group_kwargs())
            procs[s] = p
            threading.Thread(target=pump, args=(s, p), daemon=True).start()
        print(f"[dev] Menjalankan {', '.join(services)}. Ctrl+C untuk berhenti.", flush=True)
        while all(p.poll() is None for p in procs.values()):
            time.sleep(0.5)
        dead = [s for s, p in procs.items() if p.poll() is not None]
        print(f"[dev] {', '.join(dead)} berhenti sendiri; mematikan sisanya.", flush=True)
    except KeyboardInterrupt:
        print("\n[dev] Menghentikan...", flush=True)
    finally:
        for p in procs.values():
            if p.poll() is None:
                kill_tree(p.pid)
        deadline = time.monotonic() + STOP_TIMEOUT
        for p in procs.values():
            try:
                p.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                kill_tree(p.pid, signal.SIGKILL if not IS_WINDOWS else None)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nyalakan/matikan API dan bot Telegram mode dev.")
    parser.add_argument("action", nargs="?", default="run",
                        choices=["start", "stop", "restart", "status", "logs", "run"],
                        help="default: run (tombol Run di VS Code menjalankan keduanya di terminal)")
    parser.add_argument("service", nargs="?", choices=[*SERVICES, "all"], default="all")
    parser.add_argument("--port", type=int, default=int(os.environ.get("API_PORT", "8001")))
    args = parser.parse_args(argv)
    services = list(SERVICES) if args.service == "all" else [args.service]

    if args.action == "status":
        status(args.port)
    elif args.action == "logs":
        follow_logs(services)
    elif args.action == "run":
        return run_foreground(services, args.port)
    else:
        if args.action in ("stop", "restart"):
            for s in reversed(services):  # bot dulu, baru API
                stop(s)
        if args.action in ("start", "restart"):
            ok = all([start(s, args.port) for s in services])  # API dulu, bot butuh API
            return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
