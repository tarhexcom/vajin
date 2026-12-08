"""Pinned OmniVoice packages and isolated, opt-in runtime provisioning."""
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import urlopen

from .hardware import GIB
from .models import Cancelled, Provisioner

OFFICIAL = "k2-fsa/OmniVoice"
ONNX = "moonbox-dev/OmniVoice-ONNX"
OFFICIAL_REV = "3fc979d1cd72492cd679c5ac2611e0d7ac047ba1"
ONNX_REV = "9a2572a58d2b6856f546fee0bc1bd489dc788ca3"
MLX_RUNTIME = (
    "omnivoice[mlx] @ https://github.com/ailuntx/OmniVoice-MLX/archive/"
    "21de4138cc8fc0ef88fad2d8e755973ee1982b97.tar.gz"
)
MLX_SOURCES = {
    "omnivoice-mlx-fp32": ("fp32", "fa8289b8518cf6e227e7eabbd8b23ada125779c4", "float32"),
    "omnivoice-mlx-bf16": ("bfloat16", "6119f7072580cc30c3cbdf496269216b03ad9742", "bfloat16"),
    "omnivoice-mlx-int8": ("8bit", "b222e4d82e7bc20323be736ef05fcfc50defb71b", "float16"),
    "omnivoice-mlx-int4": ("4bit", "e568702be8aa470656cbaa27e33281b3e272b729", "float16"),
}
# Conservative working-memory estimates in GiB. See docs/model-integration.md.
PACKAGES = {
    "omnivoice-onnx-int4": ("ONNX INT4", "int4", 453_200_000, 6),
    "omnivoice-onnx-int8": ("ONNX INT8", "int8", 616_200_000, 8),
    "omnivoice-onnx-fp16": ("ONNX FP16", "fp16", 1_230_000_000, 10),
    "omnivoice": ("PyTorch FP32", "", 2_450_000_000, 12),
    "omnivoice-mlx-fp32": ("MLX FP32", "", 2_450_000_000, 16),
    "omnivoice-mlx-bf16": ("MLX BF16", "", 1_230_000_000, 12),
    "omnivoice-mlx-int8": ("MLX 8-bit", "", 632_000_000, 12),
    "omnivoice-mlx-int4": ("MLX 4-bit", "", 326_000_000, 12),
}
OFFICIAL_FILES = {
    "model.safetensors": 2_450_000_000, "config.json": 2_240, "tokenizer.json": 11_400_000,
    "tokenizer_config.json": 533, "chat_template.jinja": 4_170,
    "audio_tokenizer/model.safetensors": 806_000_000, "audio_tokenizer/config.json": 2_530,
    "audio_tokenizer/preprocessor_config.json": 206,
}
ONNX_FILES = {
    "higgs-audio-2-tokenizer-decoder.onnx": 43_400_000,
    "higgs-audio-2-tokenizer-encoder.onnx": 327_800_000,
    "tokenizer.json": 11_400_000, "pipeline.py": 15_200,
    **{f"ov_frontend/{name}.py": 100 for name in (
        "__init__", "audio_utils", "duration", "instruct", "lang_map", "text", "voice_design",
    )},
}

SPEECH_TAGS = (
    "[laughter]", "[sigh]", "[confirmation-en]", "[question-en]", "[question-ah]",
    "[question-oh]", "[question-ei]", "[question-yi]", "[surprise-ah]", "[surprise-oh]",
    "[surprise-wa]", "[surprise-yo]", "[dissatisfaction-hnn]",
)
SPEECH_TAG = re.compile("(" + "|".join(map(re.escape, SPEECH_TAGS)) + ")")


def preserve_speech_tags(text, transform):
    return "".join(part if index % 2 else transform(part)
                   for index, part in enumerate(SPEECH_TAG.split(text)))


# Vajin's fallback headroom and startup-volume floor. Runtime estimates are not benchmarks.
SYSTEM_MEMORY_RESERVE = 4 * GIB
SYSTEM_DISK_RESERVE = 10 * GIB


def observed_memory_fits(benchmark, budget):
    peak_rss = benchmark.get("peak_rss_bytes", 0)
    peak_gpu = benchmark.get("peak_gpu_bytes", 0)
    gpu_budget = benchmark.get("gpu_budget_bytes")
    # On a unified-memory device the two counters may overlap.
    return max(peak_rss, peak_gpu) <= budget and (gpu_budget is None or peak_gpu <= gpu_budget)


def recommended_package(hardware, models):
    if hardware.get("memory_pressure") in {"warning", "critical"}:
        return None
    system_free = hardware.get("system_disk_free_bytes")
    if system_free is not None and system_free < SYSTEM_DISK_RESERVE:
        return None

    budget = (hardware.get("memory_bytes") or 0) - SYSTEM_MEMORY_RESERVE
    available = hardware.get("available_memory_bytes")
    if available is not None:
        budget = min(budget, available)
    disk_reserve = SYSTEM_DISK_RESERVE if hardware.get("shares_system_disk") else 0
    metal = hardware.get("metal_supported")
    eligible = {model["id"]: model for model in models
                if model["supported"] and model["memory_bytes"] <= budget
                and observed_memory_fits(model.get("benchmark", {}), budget)
                and (metal is not False or model.get("processing_device") not in {"mlx", "mps"})
                and (model["ready"] or model["free_bytes"] >= model["required_bytes"] + disk_reserve)}
    official = eligible.get("omnivoice", {})
    accelerated = ("omnivoice",) if official.get("processing_device") == "mps" else ()
    # Prefer native Apple GPU packages. On CPU, prefer the lower-memory ONNX path.
    preference = (
        "omnivoice-mlx-fp32", "omnivoice-mlx-bf16", "omnivoice-mlx-int8", "omnivoice-mlx-int4",
        *accelerated, "omnivoice-onnx-int8", "omnivoice-onnx-int4", "omnivoice-onnx-fp16", "omnivoice",
    )
    untested = None
    for model_id in preference:
        if model_id not in eligible:
            continue
        benchmark = eligible[model_id].get("benchmark")
        if benchmark:
            if benchmark["elapsed"] <= benchmark["duration"]:
                return model_id
        elif untested is None:
            untested = model_id
    return untested


class OmniProvisioner(Provisioner):
    name = "OmniVoice"

    def __init__(self, path, model_id, runtimes):
        self.variant, self.prefix, size, memory = PACKAGES[model_id]
        self.version = self.variant
        self.memory_bytes = memory * GIB
        self.repo, self.revision = (ONNX, ONNX_REV) if self.prefix else (OFFICIAL, OFFICIAL_REV)
        self.runtime = "onnx" if self.prefix else "torch"
        self.mlx_dtype = None
        if model_id in MLX_SOURCES:
            suffix, self.revision, self.mlx_dtype = MLX_SOURCES[model_id]
            self.repo = f"mlx-community/OmniVoice-{suffix}"
            self.runtime = "mlx"
        self.environment = runtimes / self.runtime
        self.python = self.environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        self.runtime_marker = self.environment / ".vajin-omnivoice-v1"
        machine = platform.machine().lower()
        system = platform.system()
        self.supported = system in {"Darwin", "Linux", "Windows"} and machine in {"x86_64", "amd64", "arm64", "aarch64"}
        apple_silicon = system == "Darwin" and machine == "arm64"
        if system == "Darwin":
            mac_version = platform.mac_ver()[0]
            self.supported = apple_silicon and (not mac_version or int(mac_version.split(".")[0]) >= 14)
        if not self.prefix and system == "Windows" and machine in {"arm64", "aarch64"}:
            self.supported = False
        self.device = "mps" if self.runtime == "torch" and apple_silicon else "cpu"
        allowed_runtime = os.environ.get("PVS_OMNIVOICE_ALLOWED_RUNTIME", "").strip().lower()
        if allowed_runtime and self.runtime != allowed_runtime:
            self.supported = False
        files = {**ONNX_FILES, "lm.onnx": size} if self.prefix else OFFICIAL_FILES
        if self.runtime == "mlx":
            self.supported = self.supported and apple_silicon
            self.device = "mlx"
            files = {**OFFICIAL_FILES, "model.safetensors": size,
                     "model.safetensors.index.json": 37_000, "mlx_manifest.json": 63_000}
        super().__init__(path, artifacts={name: (self.repo, self.revision, estimate, "") for name, estimate in files.items()},
                         manual_artifacts=set(files))
        self.metadata_path = path / ".source-integrity.json"
        try:
            self.apply_metadata(json.loads(self.metadata_path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            pass

    def apply_metadata(self, manifest):
        if not isinstance(manifest, dict) or set(manifest) != set(self.artifacts):
            raise ValueError("Incomplete OmniVoice artifact metadata.")
        for entry in manifest.values():
            if (not isinstance(entry, list) or len(entry) != 2 or type(entry[0]) is not int or entry[0] <= 0
                    or not isinstance(entry[1], str) or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", entry[1])):
                raise ValueError("Invalid OmniVoice artifact metadata.")
        self.artifacts = {name: (self.repo, self.revision, *manifest[name]) for name in self.artifacts}

    def fetch_metadata(self):
        prefix = f"{self.prefix}/" if self.prefix else ""
        with urlopen(f"https://huggingface.co/api/models/{self.repo}/tree/{self.revision}?recursive=true",
                     timeout=20) as response:
            rows = json.load(response)
        manifest = {}
        for row in rows:
            remote = row["path"]
            if remote.startswith(prefix) and (name := remote.removeprefix(prefix)) in self.artifacts:
                lfs = row.get("lfs")
                manifest[name] = [row["size"], lfs["oid"] if lfs else row["oid"]]
        self.apply_metadata(manifest)
        self.valid.clear()
        temporary = self.metadata_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(manifest), encoding="utf-8")
        temporary.replace(self.metadata_path)

    def artifact_url(self, name):
        prefix = f"{self.prefix}/" if self.prefix else ""
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{prefix}{name}"

    def _verify_contents(self, path, name):
        _, _, size, checksum = self.artifacts[name]
        if not checksum or not path.is_file() or path.stat().st_size != size:
            return False
        digest = hashlib.sha256() if len(checksum) == 64 else hashlib.sha1(f"blob {size}\0".encode())
        with path.open("rb") as stream:
            while chunk := stream.read(4 * 1024 * 1024):
                if self.cancel.is_set():
                    raise Cancelled
                digest.update(chunk)
        return digest.hexdigest() == checksum

    def _run(self, action, source):
        if action == "install":
            try:
                self.fetch_metadata()
                for name in self.artifacts:
                    (self.path / name).parent.mkdir(parents=True, exist_ok=True)
            except Exception as error:
                self.job = {"state": "error", "error": str(error)}
                return
        super()._run(action, source)

    def owned_paths(self):
        yield from super().owned_paths()
        yield self.metadata_path
        yield self.metadata_path.with_suffix(".tmp")

    def runtime_ready(self):
        return self.python.is_file() and self.runtime_marker.is_file()

    def status(self):
        state = super().status()
        required = state["download_bytes"] + (300_000_000 if self.prefix else 750_000_000)
        if not self.runtime_ready():
            required += {"onnx": 700_000_000, "torch": 3_000_000_000, "mlx": 4_000_000_000}[self.runtime]
        return {**state, "variant": self.variant, "supported": self.supported,
                "processing_device": self.device, "memory_bytes": self.memory_bytes, "runtime": self.runtime,
                "required_bytes": required, "source_url": f"https://huggingface.co/{self.repo}",
                "ready": self.supported and state["ready"] and self.runtime_ready()}

    def run_setup(self, command):
        with tempfile.TemporaryFile() as logs:
            with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=logs, stderr=subprocess.STDOUT,
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0) as process:
                while process.poll() is None:
                    if self.cancel.wait(0.25):
                        process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                        raise Cancelled
                if process.returncode:
                    logs.seek(max(0, logs.tell() - 1500))
                    raise RuntimeError(logs.read().decode(errors="replace").strip() or "OmniVoice runtime setup failed.")

    def prepare_files(self):
        if self.job["state"] != "install" or self.runtime_ready():
            return
        self.job = {"state": "install", "phase": "runtime"}
        self.run_setup([sys.executable, "-m", "venv", str(self.environment)])
        pip = [str(self.python), "-m", "pip", "install", "--disable-pip-version-check"]
        if self.runtime == "onnx":
            self.run_setup([*pip, "onnxruntime==1.24.4", "tokenizers==0.22.1", "soundfile==0.13.1", "pydub==0.25.1", "numpy>=1.26,<3"])
        else:
            torch = ["torch==2.8.0", "torchaudio==2.8.0"]
            if self.device == "cpu" and platform.system() != "Darwin":
                torch += ["--index-url", "https://download.pytorch.org/whl/cpu"]
            self.run_setup([*pip, *torch])
            package = [MLX_RUNTIME, "mlx==0.32.5"] if self.runtime == "mlx" else ["omnivoice==0.2.1"]
            self.run_setup([*pip, *package, "soundfile==0.13.1"])
        if self.runtime == "mlx":
            self.run_setup([str(self.python), "-I", "-B", "-c",
                            "import mlx.core as mx; from omnivoice.mlx import OmniVoiceMLX; "
                            "mx.eval(mx.ones(1, stream=mx.gpu))"])
        self.runtime_marker.touch()

    def command(self, request, output):
        return [str(self.python), "-I", "-B", str(Path(__file__).with_name("omnivoice_worker.py")),
                str(self.path), self.runtime, self.device, str(request), str(output),
                *([self.mlx_dtype] if self.mlx_dtype else [])]
