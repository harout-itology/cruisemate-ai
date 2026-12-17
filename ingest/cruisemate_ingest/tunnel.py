"""`make tunnel`: keep the SSH tunnel to the private database open until Ctrl+C.

The database (RDS) is only reachable from inside AWS. On a laptop,
DATABASE_URL points at localhost:<port>, and this runs

    ssh -i <key> -N -L <port>:<db host>:5432 <user@server>

Keep it running in its own terminal while you use the project: the API in
Docker, `make migrate` and `make load` all go through it.
"""

import os
import socket
import subprocess
import time
from pathlib import Path

from dotenv import find_dotenv, load_dotenv
from psycopg.conninfo import conninfo_to_dict

REPO = Path(__file__).resolve().parents[2]


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main(timeout: float = 15) -> None:
    load_dotenv(find_dotenv(usecwd=True) or REPO / ".env")
    url = os.getenv("DATABASE_URL")
    server = os.getenv("SSH_TUNNEL_SERVER")  # e.g. ubuntu@1.2.3.4
    target = os.getenv("SSH_TUNNEL_TARGET")  # e.g. mydb.xxxx.rds.amazonaws.com:5432
    if not url:
        raise SystemExit("set DATABASE_URL in .env")
    if not server or not target:
        raise SystemExit("set SSH_TUNNEL_SERVER and SSH_TUNNEL_TARGET in .env")
    port = int(conninfo_to_dict(url).get("port") or 5432)
    if _port_open(port):
        raise SystemExit(f"something already listens on localhost:{port}; it may be a tunnel you opened earlier")

    key = Path(os.getenv("SSH_TUNNEL_KEY", "CruiseMateAI.pem")).expanduser()
    if not key.is_absolute():
        key = REPO / key
    command = [
        "ssh", "-i", str(key), "-N", "-L", f"{port}:{target}",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "StrictHostKeyChecking=accept-new",  # trust a new server once, refuse a changed key
        "-o", "BatchMode=yes",  # fail instead of asking for a password
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=30",  # notice a dropped connection instead of hanging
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
        print("tunnel open; press Ctrl+C to close it")
        if proc.wait():
            raise SystemExit(f"the SSH tunnel closed: {proc.stderr.read().strip()}")
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
        print("closed SSH tunnel")
