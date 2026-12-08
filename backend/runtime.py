import json
import os
import platform
import subprocess
import sys
import threading
from pathlib import Path

REQUIREMENTS = Path(os.environ.get(
    "PVS_ENGINE_REQUIREMENTS", Path(__file__).with_name("requirements-engine.txt")
)).expanduser()
ENGINE_ENV = Path(os.environ.get("PVS_ENGINE_ENV", Path(__file__).resolve().parents[1] / ".venv")).expanduser()
ENGINE_PYTHON = ENGINE_ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
# Compressed download estimates for a fresh environment using standard PyPI
# packages. Working space includes expanded wheels and pip's build/cache files.
SYSTEM_ESTIMATES = {
    ("Darwin", "arm64"): {"download_mb": [250, 400], "workspace_gb": 2, "python_installer_mb": 43.6},
    ("Windows", "amd64"): {"download_mb": [400, 600], "workspace_gb": 3, "python_installer_mb": 25.7},
    ("Windows", "x86_64"): {"download_mb": [400, 600], "workspace_gb": 3, "python_installer_mb": 25.7},
}


def installation_details():
    return {
        "estimate": SYSTEM_ESTIMATES.get((platform.system(), platform.machine().lower())),
        "python_supported": "3.11–3.12",
        "python_installer_version": "3.12.10",
        "packages": [line.strip() for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines()
                     if line.strip() and not line.startswith("#")],
    }


class Runtime:
    def __init__(self):
        self.job = {"state": "idle"}
        self.thread = None
        self.lock = threading.Lock()

    def start(self, install=False):
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise RuntimeError("Runtime setup is already running.")
            self.job = {"state": "installing" if install else "checking", "devices": []}
            self.thread = threading.Thread(target=self._run, args=(install,), daemon=True)
            self.thread.start()

    def _run(self, install):
        try:
            if install:
                if not ENGINE_PYTHON.is_file():
                    subprocess.run([sys.executable, "-m", "venv", str(ENGINE_ENV)], check=True, timeout=90)
                if os.environ.get("PVS_ENGINE_PREINSTALLED") != "1":
                    subprocess.run([str(ENGINE_PYTHON), "-m", "pip", "install", "-r", str(REQUIREMENTS)],
                                   check=True, timeout=3600)
            elif not ENGINE_PYTHON.is_file():
                self.job = {"state": "missing", "devices": []}
                return
            code = """
import json
from backend.inference import check_watermarker
check_watermarker()
import torch
from chatterbox import mtl_tts
import soundfile, num2fawords
devices = ['cpu']
if torch.backends.mps.is_available(): devices.append('mps')
if torch.cuda.is_available(): devices.append('cuda')
print(json.dumps(devices))
"""
            result = subprocess.run([str(ENGINE_PYTHON), "-c", code], check=True, capture_output=True, text=True, timeout=90,
                                    cwd=REQUIREMENTS.parents[1],
                                    env={**os.environ, "HF_HUB_OFFLINE": "1"})
            self.job = {"state": "ready", "devices": json.loads(result.stdout.splitlines()[-1])}
        except (OSError, ValueError, IndexError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            detail = getattr(error, "stderr", None) or str(error)
            if isinstance(detail, bytes):
                detail = detail.decode(errors="replace")
            detail = detail[-1600:]
            self.job = {"state": "error" if install else "missing", "devices": [], "error": detail}
