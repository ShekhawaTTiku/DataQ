"""Launch DataQ on loopback with separate, persistent demo storage."""
from __future__ import annotations

import argparse
import json
import os
import socket
import threading
import time
import webbrowser
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


def use_demo_storage() -> None:
    # The settings and database engine are initialized at import by backend.main.
    os.environ["DATABASE_URL"] = "sqlite:///./data_quality_demo.db"
    os.environ["UPLOAD_DIR"] = "./backend/uploads/demo"


def open_when_ready(url: str) -> None:
    for _ in range(100):
        try:
            with urlopen(url + "/api/health", timeout=1) as response:
                if json.load(response).get("status") == "ok":
                    webbrowser.open(url)
                    return
        except (OSError, ValueError):
            pass
        time.sleep(0.25)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Select a port between 1 and 65535.")
    if not (ROOT / "frontend" / "dist" / "index.html").is_file():
        parser.error("The interface is missing. Run npm ci and npm run build in frontend first.")
    use_demo_storage()
    try:
        import uvicorn
        from backend.main import app
    except ModuleNotFoundError:
        parser.error("Install the project dependencies with py -3.11 -m pip install -r requirements.txt")
    host = "127.0.0.1"
    url = f"http://{host}:{args.port}"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        try:
            listener.bind((host, args.port))
        except OSError:
            parser.error(f"Cannot use {url}. Choose a free port with --port 8010.")
        print(f"Open DataQ at {url}. Press Ctrl+C here to stop.", flush=True)
        print("The demo saves uploads and reports separately from the main workspace.", flush=True)
        if not args.no_browser:
            threading.Thread(target=open_when_ready, args=(url,), daemon=True).start()
        uvicorn.Server(uvicorn.Config(app, host=host, port=args.port)).run(sockets=[listener])


if __name__ == "__main__":
    main()
