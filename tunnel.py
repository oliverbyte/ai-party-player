"""Makes the pages reachable from the internet through a Cloudflare Tunnel. Everything keeps running on this computer.

The tunnel is a process of its own, so that its address and thus the QR code survive a restart of the app.
It ends when the app has been gone for a while. No keys or files are uploaded, Cloudflare only forwards requests."""

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
STATE = ROOT / ".tunnel.json"
GONE = 600  # seconds without the app until the tunnel closes
CHECK = 5
ADDRESS = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def setup() -> tuple[str, str]:
    """Name and address of a permanent tunnel of one's own Cloudflare account, both empty for a random address."""
    name, url = os.getenv("TUNNEL_NAME", ""), os.getenv("PUBLIC_URL", "").rstrip("/")
    return (name, url) if name and url else ("", "")


def read(port: int) -> dict:
    """What the tunnel process for this port reported last, empty if it is not running."""
    try:
        state = json.loads(STATE.read_text())
        os.kill(state["pid"], 0)
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return state if state.get("port") == port and time.time() - state["at"] < CHECK * 6 else {}


def address(port: int) -> str:
    """The public address, "" while there is none."""
    state = read(port)
    return state.get("url", "") if state.get("ready") else ""


def start(port: int):
    """Start the tunnel process unless it is still running from before."""
    if not shutil.which("cloudflared"):
        print("No tunnel: cloudflared is missing, install it with: brew install cloudflared")
        return
    state = read(port)
    if state and state.get("name", "") != setup()[0]:  # the settings have changed
        os.kill(state["pid"], signal.SIGTERM)
        STATE.unlink(missing_ok=True)
        state = {}
    if not state:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), str(port)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )  # fmt: skip


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def listening(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


def ready(metrics: int) -> bool:
    """Whether the tunnel is connected to Cloudflare."""
    try:
        with urlopen(f"http://127.0.0.1:{metrics}/ready", timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


def supervise(port: int):
    name, fixed = setup()
    seen, pause = time.time(), 5
    signal.signal(signal.SIGTERM, lambda *_: sys.exit())  # closes the tunnel as well
    while time.time() - seen < GONE:
        metrics, found = free_port(), {"url": fixed}
        command = ["cloudflared", "tunnel", "--no-autoupdate", "--metrics", f"127.0.0.1:{metrics}"]
        command += ["--url", f"http://127.0.0.1:{port}"] + (["run", name] if name else [])
        # cloudflared gets none of the keys in our environment.
        env = {k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}
        process = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

        def listen(lines=process.stderr, found=found):
            for line in lines:
                if not found["url"] and (match := ADDRESS.search(line)):
                    found["url"] = match.group(0)

        threading.Thread(target=listen, daemon=True).start()
        try:
            while process.poll() is None and time.time() - seen < GONE:
                if listening(port):
                    seen = time.time()
                up = bool(found["url"]) and ready(metrics)
                pause = 5 if up else pause
                temp = STATE.with_suffix(".tmp")
                temp.write_text(json.dumps({"pid": os.getpid(), "port": port, "name": name, "url": found["url"], "ready": up, "at": time.time()}))
                temp.replace(STATE)
                time.sleep(CHECK)
        finally:
            process.terminate()
            process.wait()
        time.sleep(pause)
        pause = min(pause * 2, 120)  # Cloudflare limits how many addresses one may ask for
    STATE.unlink(missing_ok=True)


if __name__ == "__main__":
    supervise(int(sys.argv[1]))
