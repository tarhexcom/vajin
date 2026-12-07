"""Install the lightweight local shell and control its loopback server."""
import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.version import APP_VERSION

PORT = int(os.environ.get("PVS_PORT", "8000"))
URL = f"http://127.0.0.1:{PORT}"
ENV = ROOT / ".venv-web"
PYTHON = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request(path, *, token=None, url=URL):
    query = urllib.request.Request(url + "/api/" + path,
                                   method="POST" if token else "GET",
                                   headers={"x-studio-token": token} if token else {})
    with HTTP.open(query, timeout=1) as response:
        return json.load(response)


def active_studio():
    try:
        health = request("health")
        if isinstance(health, dict) and health.get("app") == "persian-voice-studio":
            return health
    except (OSError, ValueError):
        pass
    return None


def running():
    return active_studio() is not None


def bind_host():
    # Keep loopback as the default for desktop installs. Colab sets this to
    # 0.0.0.0 so its kernel port proxy can reach the Uvicorn process.
    return os.environ.get("PVS_HOST", "127.0.0.1")


def setup():
    if not (3, 11) <= sys.version_info[:2] <= (3, 12):
        raise SystemExit("Install Python 3.11 from https://www.python.org/downloads/ and rerun setup.")
    if not (ROOT / "frontend/dist/index.html").is_file():
        raise SystemExit("Frontend build is missing. Use the release ZIP, or run npm install and npm run build in frontend.")
    if not PYTHON.is_file():
        subprocess.run([sys.executable, "-m", "venv", str(ENV)], check=True)
    subprocess.run([str(PYTHON), "-m", "pip", "install", "-r", str(ROOT / "backend/requirements.txt")], check=True)
    subprocess.run([str(PYTHON), "-m", "pip", "check"], check=True)
    (ENV / ".studio-ready").touch()


def open_when_ready():
    for _ in range(80):
        active = active_studio()
        if active and active.get("version") == APP_VERSION:
            print(f"Vajin: {URL}", flush=True)
            webbrowser.open(URL)
            return
        time.sleep(.25)


def serve(open_browser=True):
    active = active_studio()
    if active:
        version = active.get("version", "unknown")
        if version != APP_VERSION:
            raise SystemExit(f"Vajin {version} is still running at {URL}. Stop it from Settings, "
                             f"then run the Vajin {APP_VERSION} launcher again.")
        if open_browser:
            webbrowser.open(URL)
        print(f"Vajin is already running at {URL}.")
        return
    if not (ROOT / "frontend/dist/index.html").is_file():
        raise SystemExit("Frontend assets are missing. Run setup with the release ZIP.")
    try:
        import uvicorn
    except ImportError as error:
        raise SystemExit("Setup is required. Run the platform setup script.") from error
    if open_browser:
        threading.Thread(target=open_when_ready, daemon=True).start()
    from backend.app import create_app
    def request_shutdown():
        server.should_exit = True
    server = uvicorn.Server(uvicorn.Config(create_app(request_shutdown), host=bind_host(), port=PORT,
                                           proxy_headers=False, server_header=False))
    try:
        server.run()
    except SystemExit as error:
        raise SystemExit(f"Unable to start on {URL}. Close the application using that port or set PVS_PORT to another port.") from error


def smoke():
    if not PYTHON.is_file():
        raise SystemExit("Install the web environment before running the smoke test.")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory() as data:
        environment = {**os.environ, "PVS_PORT": str(port), "PVS_DATA_DIR": data}
        process = subprocess.Popen([str(PYTHON), str(Path(__file__)), "start", "--no-browser"], env=environment)
        try:
            for _ in range(80):
                if process.poll() is not None:
                    raise SystemExit("The studio exited during startup.")
                try:
                    if request("health", url=url)["app"] == "persian-voice-studio":
                        break
                except OSError:
                    time.sleep(.25)
            else:
                raise SystemExit("The studio did not respond on loopback.")
            with HTTP.open(url + "/", timeout=2) as response:
                if b'id="root"' not in response.read():
                    raise SystemExit("The production frontend did not load.")
            status = request("status", url=url)
            if status["version"] != APP_VERSION:
                raise SystemExit("The running studio reports the wrong package version.")
            request("stop", token=status["token"], url=url)
            if process.wait(timeout=15) != 0:
                raise SystemExit("The studio did not shut down cleanly.")
            print("Startup, frontend response, and authenticated shutdown verified.")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["setup", "start", "stop", "smoke"])
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--install-only", action="store_true")
    args = parser.parse_args()
    if args.command == "smoke":
        smoke()
        return
    if args.command == "setup":
        setup()
        if not args.install_only:
            launch = [str(PYTHON), str(Path(__file__)), "start"]
            if args.no_browser:
                launch.append("--no-browser")
            subprocess.run(launch, check=True)
    elif args.command == "stop":
        if not running():
            print("Vajin is not running.")
            return
        try:
            request("stop", token=request("status")["token"])
        except urllib.error.HTTPError as error:
            raise SystemExit(error.read().decode()) from error
        for _ in range(30):
            if not running():
                print("Vajin stopped.")
                return
            time.sleep(.2)
        raise SystemExit("The studio did not stop in time.")
    else:
        serve(open_browser=not args.no_browser)


if __name__ == "__main__":
    main()
