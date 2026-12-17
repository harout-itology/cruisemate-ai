"""Open the SSH tunnel to the private database for as long as a command runs.

The database (RDS) is only reachable from inside AWS. From a laptop,
DATABASE_URL points at localhost:<port>, and this module runs

    ssh -i <key> -N -L <port>:<db host>:5432 <user@server>

in the background, waits until the port answers, and stops ssh afterwards.
Nothing happens when SSH_TUNNEL_SERVER is not set (on the server itself), or
when something already listens on the port (a tunnel you started by hand).
"""

import os
import socket
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from psycopg.conninfo import conninfo_to_dict

REPO = Path(__file__).resolve().parents[2]


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


@contextmanager
def tunnel(url: str, timeout: float = 15):
    server = os.getenv("SSH_TUNNEL_SERVER")  # e.g. ubuntu@1.2.3.4
    target = os.getenv("SSH_TUNNEL_TARGET")  # e.g. mydb.xxxx.rds.amazonaws.com:5432
    params = conninfo_to_dict(url)
    local = params.get("host") in ("localhost", "127.0.0.1")
    if not server or not local:
        yield
        return
    if not target:
        raise SystemExit("set SSH_TUNNEL_TARGET in .env (the database host:port)")
    port = int(params.get("port") or 5432)
    if _port_open(port):  # already open, probably by hand
        yield
        return

    key = Path(os.getenv("SSH_TUNNEL_KEY", "CruiseMateAI.pem")).expanduser()
    if not key.is_absolute():
        key = REPO / key
    command = [
        "ssh", "-i", str(key), "-N", "-L", f"{port}:{target}",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "StrictHostKeyChecking=accept-new",  # trust a new server once, refuse a changed key
        "-o", "BatchMode=yes",  # fail instead of asking for a password
        "-o", "ConnectTimeout=10",
        server,
    ]
    print(f"opening SSH tunnel: localhost:{port} -> {target} via {server}")
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + timeout
        while not _port_open(port):
            if proc.poll() is not None:
                raise SystemExit(f"the SSH tunnel failed: {proc.stderr.read().strip()}")
            if time.monotonic() > deadline:
                raise SystemExit(f"the SSH tunnel did not open within {timeout:.0f}s")
            time.sleep(0.2)
        yield
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        print("closed SSH tunnel")


def main() -> None:
    """`make tunnel`: keep the tunnel open until Ctrl+C, for the API running in Docker on a laptop."""
    from dotenv import find_dotenv, load_dotenv

    load_dotenv(find_dotenv(usecwd=True) or REPO / ".env")
    url = os.getenv("DATABASE_URL")
    if not url:
        raise SystemExit("set DATABASE_URL in .env")
    port = int(conninfo_to_dict(url).get("port") or 5432)
    if _port_open(port):
        raise SystemExit(f"something already listens on localhost:{port}; it may be a tunnel you opened earlier")
    with tunnel(url):
        print("tunnel open; press Ctrl+C to close it")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
