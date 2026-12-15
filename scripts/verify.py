"""Verify loopback startup. Pass --serve to keep the verified pair running."""

import json
import os
import socket
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

root = Path(__file__).resolve().parents[1]


def read(path):
    for _ in range(60):
        if backend.poll() is not None or frontend.poll() is not None:
            raise RuntimeError("server startup failed")
        try:
            with urlopen(f"http://127.0.0.1:{ui_port}/" + path, timeout=35) as response:
                return response.read()
        except URLError:
            time.sleep(0.25)
    raise RuntimeError("loopback check timed out")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--serve", action="store_true")
    mode.add_argument("--alternate", action="store_true", help="Check on ports 5174 and 8001")
    args = parser.parse_args()
    ui_port, api_port = (5174, 8001) if args.alternate else (5173, 8000)
    for port in (ui_port, api_port):
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                parser.error(f"Loopback port {port} unavailable. Check running services.")

    with subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "backend.app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
        ],
        cwd=root,
    ) as backend:
        try:
            with subprocess.Popen(
                [shutil.which("node"), "node_modules/vite/bin/vite.js", "--port", str(ui_port)],
                cwd=root / "frontend",
                env={**os.environ, "VF_ALTERNATE_CHECK": "1" if args.alternate else "0"},
            ) as frontend:
                try:
                    assert b"Void Foundry" in read("")
                    assert b"createRoot" in read("src/main.tsx")
                    assert json.loads(read("api/health"))["database"] == "connected"
                    data = json.loads(read("api/workspace"))
                    assert data["chat_available"] is True
                    print(data["projects"])
                    expected = json.loads(
                        (root / "backend/projects.json").read_text(encoding="utf8")
                    )
                    assert {
                        (p["name"], Path(p["path"]), p["default"])
                        for p in data["projects"]
                    } == {
                        (p["name"], Path(p["root"]), p.get("default", False))
                        for p in expected
                    }
                    assert len(data["agents"]) == len(
                        json.loads(
                            (root / "backend/agents.json").read_text(encoding="utf8")
                        )
                    )
                    assert all(
                        p["execution_enabled"] is False for p in data["projects"]
                    )
                    print(json.loads(read("api/providers")))
                    if backend.poll() is not None or frontend.poll() is not None:
                        raise RuntimeError("server exited during verification")
                    if args.serve:
                        print(
                            "Void Foundry ready at http://127.0.0.1:5173. Ctrl+C stops both servers.",
                            flush=True,
                        )
                        try:
                            while backend.poll() is None and frontend.poll() is None:
                                time.sleep(1)
                        except KeyboardInterrupt:
                            pass
                finally:
                    if frontend.poll() is None:
                        frontend.terminate()
        finally:
            if backend.poll() is None:
                backend.terminate()
