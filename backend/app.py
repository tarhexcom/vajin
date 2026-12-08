import asyncio
import os
import platform
import secrets
import shlex
import subprocess
import sys
import wave
from contextlib import ExitStack, asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from .hardware import detect_hardware, recommendation_limits
from .jobs import Generator
from .models import Provisioner
from .omnivoice import PACKAGES, SPEECH_TAGS, OmniProvisioner, preserve_speech_tags, recommended_package
from .pronunciation import WORD, apply_pronunciations, word_key
from .runtime import Runtime, installation_details
from .storage import Storage, data_directory
from .version import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]
PORT = int(os.environ.get("PVS_PORT", "8000"))
ORIGIN = f"http://127.0.0.1:{PORT}"
TOKEN = secrets.token_urlsafe(32)
VOICE_LIMIT = 25 * 1024 * 1024
CSP = ("default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
       "form-action 'self'; media-src 'self' blob:; img-src 'self' data:")
TEXT_LIMIT = 100_000
CHATTERBOX_ID = "chatterbox"
ModelId = Literal[CHATTERBOX_ID, *PACKAGES]


class Install(BaseModel):
    directory: str | None = Field(default=None, max_length=4096)


class Options(BaseModel):
    exaggeration: float = Field(0.55, ge=0.25, le=0.70)
    temperature: float = Field(0.60, ge=0.1, le=1)
    cfg_weight: float = Field(0.50, ge=0, le=1)
    repetition_penalty: float = Field(1.6, ge=1, le=3)
    seed: int | None = Field(None, ge=0, le=4294967295)


class OmniOptions(BaseModel):
    num_step: int = Field(32, ge=8, le=64)
    speed: float = Field(1.0, ge=0.5, le=2.0)
    guidance_scale: float = Field(2.0, ge=0.0, le=6.0)
    seed: int | None = Field(None, ge=0, le=4294967295)


class Generate(BaseModel):
    text: str = Field(min_length=1, max_length=TEXT_LIMIT)
    voice_id: UUID | None = None
    options: Options = Field(default_factory=Options)
    omni_options: OmniOptions = Field(default_factory=OmniOptions)


class NarrationExport(BaseModel):
    clips: list[UUID] = Field(min_length=1, max_length=256)


class Preferences(BaseModel):
    language: str = Field(pattern=r"^(fa|en)$")
    theme: str = Field(pattern=r"^(system|dark|light)$")
    device: str = Field(pattern=r"^(auto|cpu|mps|cuda)$")
    model_id: ModelId | None = None


class VoiceInfo(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=400)
    reference_text: str | None = Field(None, max_length=4000)


class Pronunciation(BaseModel):
    word: str = Field(min_length=1, max_length=80)
    pronunciation: str = Field(min_length=1, max_length=120)


class StopOptions(BaseModel):
    open_terminal: bool = False


def restart_command(system: str, data: Path) -> str:
    overrides = {}
    if PORT != 8000:
        overrides["PVS_PORT"] = str(PORT)
    if os.environ.get("PVS_DATA_DIR"):
        overrides["PVS_DATA_DIR"] = str(data)
    if system == "Windows":
        quotes = str.maketrans({char: char * 2 for char in "'‘’‚‛"})
        commands = [f"Set-Location -LiteralPath '{str(ROOT).translate(quotes)}' -ErrorAction Stop"]
        for key, value in overrides.items():
            commands.append(f"$env:{key} = '{value.translate(quotes)}'")
        commands.append(r".\start.bat")
        return "& { " + "; ".join(commands) + " }"
    environment = "".join(f"{key}={shlex.quote(value)} " for key, value in overrides.items())
    path = shlex.quote(str(ROOT / "start.command"))
    return f"{environment}/bin/bash {path}"


def open_restart_terminal(system: str) -> bool:
    try:
        if system == "Darwin":
            result = subprocess.run(
                ["/usr/bin/open", "-b", "com.apple.Terminal", str(ROOT)], timeout=5,
            )
            return result.returncode == 0
        if system == "Windows":
            powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
            subprocess.Popen([str(powershell), "-NoLogo", "-NoProfile"], cwd=ROOT,
                             creationflags=subprocess.CREATE_NEW_CONSOLE)
            return True
    except (OSError, KeyError, subprocess.TimeoutExpired):
        pass
    return False


def create_app(request_shutdown=None):
    # Colab's port proxy is opt-in. Trust only the exact HTTPS origin returned
    # by google.colab.kernel.proxyPort(), never a wildcard Host or Origin.
    colab_proxy_origin = os.environ.get("PVS_COLAB_PROXY_ORIGIN", "").rstrip("/")
    proxy_parts = urlsplit(colab_proxy_origin)
    colab_proxy_valid = (
        proxy_parts.scheme == "https"
        and bool(proxy_parts.netloc)
        and not proxy_parts.username
        and not proxy_parts.password
        and proxy_parts.path in {"", "/"}
        and not proxy_parts.query
        and not proxy_parts.fragment
    )
    colab_proxy_origin = colab_proxy_origin if colab_proxy_valid else ""
    colab_proxy_host = proxy_parts.netloc if colab_proxy_valid else ""

    raw_space_host = (
        os.environ.get("PVS_PUBLIC_HOST")
        or os.environ.get("HF_SPACE_HOST")
        or os.environ.get("SPACE_HOST", "")
    ).split(",", 1)[0].strip().lower()
    space_public_host = ""
    if raw_space_host:
        try:
            space_parts = urlsplit("//" + raw_space_host)
            if (
                space_parts.netloc == raw_space_host
                and space_parts.hostname
                and not space_parts.username
                and not space_parts.password
                and space_parts.path in {"", "/"}
                and not space_parts.query
                and not space_parts.fragment
                and ":" not in raw_space_host
            ):
                space_public_host = space_parts.hostname.lower()
        except ValueError:
            space_public_host = ""
    space_public_origin = f"https://{space_public_host}" if space_public_host else ""

    pending = Storage(data_directory())
    model = Provisioner(pending.path / "models")
    # Keep executable OmniVoice virtual environments on the local runtime when
    # a notebook uses mounted Drive for persistent model/data storage. Drive
    # FUSE does not provide normal local-filesystem semantics for venvs.
    omni_runtime_root = Path(os.environ.get("PVS_OMNIVOICE_RUNTIME_DIR", pending.path / "omnivoice-runtimes")).expanduser()
    omni_runtime_root.mkdir(parents=True, exist_ok=True)
    omni_variants = {key: OmniProvisioner(pending.path / "models" / key, key, omni_runtime_root)
                     for key in PACKAGES}
    provisioners = {CHATTERBOX_ID: model, **omni_variants}
    generator = Generator(model, pending, omni_variants)
    runtime = Runtime()
    runtime_installation = installation_details()
    hardware = detect_hardware()

    @asynccontextmanager
    async def lifespan(app):
        model.start("validate")
        for variant in omni_variants.values():
            if variant.supported:
                variant.start("validate")
        runtime.start()
        yield
        model.cancel.set()
        for variant in omni_variants.values():
            variant.cancel.set()
        generator.stop()

    app = FastAPI(title="Vajin – Persian AI Voice Studio", version=APP_VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)

        @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        fetch_site = request.headers.get("sec-fetch-site", "")
        fetch_mode = request.headers.get("sec-fetch-mode", "")
        fetch_dest = request.headers.get("sec-fetch-dest", "")
        local_hosts = {f"127.0.0.1:{PORT}", "127.0.0.1", f"localhost:{PORT}", "localhost"}
        trusted_colab_origin = bool(colab_proxy_origin) and origin == colab_proxy_origin
        trusted_space_origin = bool(space_public_origin) and origin == space_public_origin
        space_host_allowed = bool(space_public_host) and host.lower() in {
            space_public_host, f"{space_public_host}:{PORT}"
        }

        host_name = host.rsplit(":", 1)[0].strip("[]").lower() if host.count(":") <= 1 else host.lower()
        colab_loopback_host = bool(colab_proxy_origin) and host_name in {"127.0.0.1", "localhost"}

        proxy_navigation = (
            bool(colab_proxy_origin)
            and request.method in {"GET", "HEAD"}
            and fetch_mode == "navigate"
            and fetch_dest in {"document", "iframe"}
            and not origin
        )
        proxy_same_origin_fetch = (
            bool(colab_proxy_origin)
            and fetch_site == "same-origin"
            and not origin
        )
        space_safe_read = (
            space_host_allowed
            and request.method in {"GET", "HEAD", "OPTIONS"}
            and not origin
            and fetch_site in {"", "none", "same-origin", "same-site"}
        )
        host_allowed = (
            host in local_hosts
            or (bool(colab_proxy_host) and host == colab_proxy_host)
            or trusted_colab_origin
            or colab_loopback_host
            or proxy_navigation
            or proxy_same_origin_fetch
            or space_host_allowed
            or trusted_space_origin
        )
        if not host_allowed:
            if colab_proxy_origin or space_public_host:
                print(
                    "Rejected request host/origin:",
                    repr(host),
                    "| Origin:",
                    repr(origin),
                    "| Fetch-Site:",
                    repr(fetch_site),
                    "| Fetch-Mode:",
                    repr(fetch_mode),
                    "| Fetch-Dest:",
                    repr(fetch_dest),
                    flush=True,
                )
            return PlainTextResponse("Invalid host", 400)

        remote = fetch_site in {"cross-site", "same-site"}
        allowed_origins = {ORIGIN}
        if space_public_origin:
            allowed_origins.add(space_public_origin)
        if (remote or (origin and origin not in allowed_origins)) and not (
            trusted_colab_origin or proxy_navigation or trusted_space_origin or space_safe_read
        ):
            return PlainTextResponse("Cross-origin requests are blocked", 403)
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            token = request.headers.get("x-studio-token", "")
            if not secrets.compare_digest(token.encode(), TOKEN.encode()):
                return PlainTextResponse("Invalid local session token", 403)
            length = request.headers.get("content-length", "0")
            if request.headers.get("transfer-encoding") or not length.isascii() or not length.isdecimal():
                return PlainTextResponse("A valid Content-Length is required", 411)
            limit = VOICE_LIMIT + 1024 * 1024 if request.url.path == "/api/voices" else 1024 * 1024
            if len(length) > 10 or int(length) > limit:
                return JSONResponse({"detail": "Request is too large."}, status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = CSP
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    def preferences():
        return pending.get("settings", "preferences") or {"language": "fa", "theme": "system", "device": "auto"}

    def benchmark_signature(variant):
        try:
            runtime_version = variant.runtime_marker.stat().st_mtime_ns
        except OSError:
            return None
        return [1, variant.revision, variant.device, runtime_version, hardware]

    def speech_models():
        chatterbox_status = model.status()
        models = [{**chatterbox_status, "id": CHATTERBOX_ID, "supported": True,
                   "usable": chatterbox_status["ready"] and runtime.job["state"] == "ready"
                   and chatterbox_status["job"]["state"] != "install"}]
        benchmarks = {item["id"]: item for item in pending.list("model_benchmarks")}
        for key, variant in omni_variants.items():
            status = variant.status()
            usable = status["ready"] and status["job"]["state"] != "install"
            model_status = {**status, "id": key, "usable": usable, "speech_tags": SPEECH_TAGS}
            benchmark = benchmarks.get(key)
            if usable and benchmark and benchmark["signature"] == benchmark_signature(variant):
                model_status["benchmark"] = {name: value for name, value in benchmark.items()
                                             if name not in {"id", "signature"}}
            models.append(model_status)
        return models

    def active_speech_model(models):
        ready = [model_status["id"] for model_status in models if model_status["usable"]]
        preferred = preferences().get("model_id")
        return preferred if preferred in ready else next(iter(ready), None)

    def device():
        devices = runtime.job["devices"]
        selected = preferences()["device"]
        if selected == "auto":
            # Use CPU unless an accelerator has passed the real synthesis test.
            candidate = generator.job.get("device")
            return candidate if generator.job.get("checked") and candidate in devices else "cpu"
        if selected not in devices:
            raise HTTPException(409, f"{selected.upper()} is not currently available.")
        return selected

    def get_item(kind, key):
        item = pending.get(kind, key.hex)
        if item is None:
            raise HTTPException(404, "Item not found.")
        return item

    @app.get("/docs", include_in_schema=False)
    def docs():
        return HTMLResponse('<!doctype html><meta charset="utf-8"><title>Vajin API</title>'
                            '<h1>Vajin API</h1><p><a href="/openapi.json">OpenAPI schema</a></p>')

    @app.get("/api/health")
    def health():
        return {"app": "persian-voice-studio", "version": app.version}

    @app.get("/api/status")
    def status():
        models = speech_models()
        model_status = models[0]
        active = active_speech_model(models)
        runtime_status = runtime.job
        if active:
            startup_page = "studio"
        elif any(item["job"]["state"] == "validate" for item in models) or runtime_status["state"] in {"idle", "checking"}:
            startup_page = None
        else:
            startup_page = "setup"
        current_hardware = {**hardware, **recommendation_limits(hardware, pending.path / "models")}
        recommended = recommended_package(current_hardware, models[1:])
        return {"token": TOKEN, "model": model_status, "models": models, "active_model": active, "runtime": runtime_status,
                "hardware": current_hardware, "recommended_model": recommended,
                "startup_page": startup_page, "runtime_installation": runtime_installation,
                "generation": generator.job, "active_device": generator.device,
                "preferences": preferences(), "platform": f"{platform.system()} {platform.machine()}",
                "python": platform.python_version(), "data": str(pending.path), "version": app.version}

    @app.post("/api/runtime")
    def install_runtime():
        if sys.prefix == sys.base_prefix:
            raise HTTPException(409, "Run the platform setup script to create the isolated Python environment.")
        try:
            runtime.start(install=True)
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error
        return runtime.job

    @app.post("/api/model")
    def install_model(body: Install):
        return install_speech_model(CHATTERBOX_ID, body)

    @app.post("/api/models/{model_id}/install")
    def install_speech_model(model_id: ModelId, body: Install):
        path = Path(body.directory).expanduser() if body.directory else None
        if path is not None and (not path.is_absolute() or not path.is_dir()):
            raise HTTPException(422, "Enter the absolute path of the folder containing the downloaded files.")
        selected = provisioners[model_id]
        if model_id in PACKAGES and not selected.supported:
            raise HTTPException(409, "OmniVoice is unavailable on this operating system or processor.")
        with generator.lock:
            if generator.active:
                raise HTTPException(409, "Wait for generation to finish.")
            if model_id in PACKAGES and any(
                variant.worker and variant.worker.is_alive() for variant in omni_variants.values()
            ):
                raise HTTPException(409, "Wait for OmniVoice setup to finish.")
            try:
                selected.start("install", path)
                generator.stop()
            except RuntimeError as error:
                raise HTTPException(409, str(error)) from error
        return selected.job

    @app.delete("/api/models/{model_id}")
    def delete_speech_model(model_id: ModelId, confirmed: bool = False):
        if not confirmed:
            raise HTTPException(422, "Confirm model deletion first.")
        with generator.lock:
            if generator.active:
                raise HTTPException(409, detail={"code": "generation_busy", "message": "Wait for generation to finish."})
            if model_id in PACKAGES and any(
                variant.job["state"] == "install" for variant in omni_variants.values()
            ):
                raise HTTPException(409, detail={"code": "model_busy", "message": "Wait for OmniVoice setup to finish."})
            models = speech_models()
            was_active = active_speech_model(models) == model_id
            selected = provisioners[model_id]
            if model_id == CHATTERBOX_ID and generator.process:
                generator.stop()
            try:
                selected.remove()
            except RuntimeError as error:
                raise HTTPException(409, detail={"code": "model_busy", "message": str(error)}) from error
            except OSError as error:
                raise HTTPException(500, detail={"code": "model_removal_failed",
                                                  "message": "Some model files could not be removed."}) from error
            if generator.job.get("model_id") == model_id and (
                generator.job.get("checked") or generator.job.get("error")
            ):
                generator.job = {"state": "idle"}
            saved = preferences()
            remaining = active_speech_model(speech_models())
            if was_active or saved.get("model_id") == model_id:
                pending.put("settings", {"id": "preferences", **saved, "model_id": remaining})
            return {"active_model": remaining}

    @app.post("/api/model/validate")
    def validate():
        try:
            model.start("validate")
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error
        return model.job

    @app.post("/api/model/cancel")
    def cancel_download():
        return cancel_model_download(CHATTERBOX_ID)

    @app.post("/api/models/{model_id}/cancel")
    def cancel_model_download(model_id: ModelId):
        provisioners[model_id].cancel.set()
        return {"ok": True}

    def start_generation(job, check=False, model_id=None, omni_options=None, reference_text=None):
        with generator.lock:
            models = speech_models()
            model_id = model_id or active_speech_model(models)
            selected = next((item for item in models if item["id"] == model_id), None)
            if selected is None or not selected["usable"]:
                raise HTTPException(409, "Finish installing the runtime and model first.")
            if selected["job"]["state"] == "install":
                raise HTTPException(409, "Wait for the model installation to finish.")
            if model_id in PACKAGES and not check:
                if job["reference"] and not reference_text:
                    raise HTTPException(422, {"code": "reference_text_required",
                                              "message": "Save the recording transcript in Voices to use it with OmniVoice."})
                entries = pending.list("pronunciations")
                spoken = preserve_speech_tags(job["text"], lambda text: apply_pronunciations(text, entries))
                if len(spoken) > TEXT_LIMIT:
                    raise HTTPException(422, "The text exceeds the synthesis limit after applying pronunciations.")
                job = {**job, "options": omni_options, "spoken_text": spoken, "reference_text": reference_text}
            if check and model_id in PACKAGES:
                job = {**job, "benchmark_signature": benchmark_signature(omni_variants[model_id])}
            try:
                return generator.start({**job, "model_id": model_id,
                                        "model_version": provisioners[model_id].version,
                                        "device": provisioners[model_id].device if model_id in PACKAGES else device()}, check=check)
            except RuntimeError as error:
                raise HTTPException(409, str(error)) from error

    @app.post("/api/model/test")
    def test_model():
        return start_generation({}, check=True, model_id=CHATTERBOX_ID)

    @app.post("/api/models/{model_id}/test")
    def test_speech_model(model_id: ModelId):
        return start_generation({}, check=True, model_id=model_id)

    @app.post("/api/generate")
    def generate(body: Generate):
        text = body.text.strip()
        if not text:
            raise HTTPException(422, "Enter text to synthesize.")
        voice = get_item("voices", body.voice_id) if body.voice_id else None
        spoken_text = apply_pronunciations(text, pending.list("pronunciations"))
        if len(spoken_text) > TEXT_LIMIT:
            raise HTTPException(422, "The text exceeds the synthesis limit after applying pronunciations.")
        return start_generation({
            "text": text, "spoken_text": spoken_text, "options": body.options.model_dump(),
            "voice_id": voice["id"] if voice else None, "voice": voice["name"] if voice else None,
            "reference": str(pending.path / "voices" / f"{voice['id']}.wav") if voice else None,
        }, omni_options=body.omni_options.model_dump(), reference_text=(voice.get("reference_text") or "").strip() if voice else None)

    @app.get("/api/pronunciations")
    def pronunciations():
        return pending.list("pronunciations")

    @app.post("/api/pronunciations")
    def save_pronunciation(body: Pronunciation):
        word = body.word.strip()
        pronunciation = body.pronunciation.strip()
        if not WORD.fullmatch(word) or not any(character.isalpha() for character in word):
            raise HTTPException(422, "Enter a single word.")
        if not pronunciation or len(pronunciation.splitlines()) != 1:
            raise HTTPException(422, "Enter a pronunciation on one line.")
        return pending.put("pronunciations", {
            "id": word_key(word), "word": word, "pronunciation": pronunciation,
        })

    @app.delete("/api/pronunciations/{key}")
    def delete_pronunciation(key: str):
        pending.delete("pronunciations", key)
        return {"ok": True}

    @app.post("/api/generate/cancel")
    @app.post("/api/model/unload")
    def cancel_generation():
        return generator.stop()

    @app.get("/api/voices")
    def voices():
        return pending.list("voices")

    @app.post("/api/voices")
    async def create_voice(name: str = Form(max_length=80), description: str = Form(default="", max_length=400),
                           consent: bool = Form(), audio: UploadFile = File(),
                           reference_text: str = Form(default="", max_length=4000)):
        if not consent or not name.strip():
            raise HTTPException(422, {"code": "voice_form", "message": "Enter a voice name and confirm permission to use this recording."})
        if Path(audio.filename or "").suffix.lower() not in {".wav", ".mp3", ".flac", ".ogg"}:
            raise HTTPException(415, "Choose a WAV, MP3, FLAC, or OGG recording.")
        if runtime.job["state"] != "ready" and not any(variant.status()["ready"] for variant in omni_variants.values()):
            raise HTTPException(409, "Set up a speech model first.")
        import soundfile as sf
        key = uuid4().hex
        raw = pending.path / "tmp" / key
        path = pending.path / "voices" / f"{key}.wav"
        try:
            size = 0
            with raw.open("wb") as file:
                while block := await audio.read(1024 * 1024):
                    size += len(block)
                    if size > VOICE_LIMIT:
                        raise HTTPException(413, "Reference audio must be 25 MB or smaller.")
                    file.write(block)
            def convert():
                with sf.SoundFile(raw) as stream:
                    duration = len(stream) / stream.samplerate
                    if not 5 <= duration <= 30:
                        raise HTTPException(422, {
                            "code": "voice_duration", "seconds": duration,
                            "message": f"The recording is {duration:.2f} seconds. Choose a 5–30 second recording.",
                        })
                    if not 8000 <= stream.samplerate <= 96000 or stream.channels > 8:
                        raise HTTPException(422, {
                            "code": "voice_format",
                            "message": "Use a recording at 8–96 kHz with up to 8 channels.",
                        })
                    waveform = stream.read(dtype="float32", always_2d=True).mean(axis=1)
                    if not (abs(waveform) > 0.001).any():
                        raise HTTPException(422, {"code": "voice_silent", "message": "The recording is silent."})
                    sf.write(path, waveform, stream.samplerate, format="WAV", subtype="PCM_16")
                return duration
            duration = await asyncio.to_thread(convert)
            return pending.put("voices", {"id": key, "name": name.strip(), "description": description.strip(),
                                          "duration": duration, "reference_text": reference_text.strip()})
        except sf.LibsndfileError as error:
            path.unlink(missing_ok=True)
            raise HTTPException(422, {"code": "voice_decode", "message": "This audio file could not be decoded."}) from error
        finally:
            raw.unlink(missing_ok=True)

    @app.put("/api/voices/{key}")
    def edit_voice(key: UUID, info: VoiceInfo):
        item = get_item("voices", key)
        if not info.name.strip():
            raise HTTPException(422, "Enter a voice name.")
        updated = {**item, "name": info.name.strip(), "description": info.description.strip()}
        if "reference_text" in info.model_fields_set:
            updated["reference_text"] = (info.reference_text or "").strip()
        return pending.put("voices", updated)

    @app.get("/api/voices/{key}/audio")
    def voice_audio(key: UUID):
        get_item("voices", key)
        return FileResponse(pending.path / "voices" / f"{key.hex}.wav", media_type="audio/wav")

    @app.get("/api/history")
    def history():
        return pending.list("history")

    @app.post("/api/narration/export")
    def export_narration(body: NarrationExport):
        for key in body.clips:
            get_item("history", key)
        target = pending.path / "tmp" / f"{uuid4().hex}.wav"
        try:
            with ExitStack() as stack:
                output = None
                audio_format = None
                for key in body.clips:
                    path = pending.path / "output" / f"{key.hex}.wav"
                    with wave.open(str(path), "rb") as clip:
                        clip_format = (clip.getnchannels(), clip.getsampwidth(), clip.getframerate())
                        if output is None:
                            audio_format = clip_format
                            output = stack.enter_context(wave.open(str(target), "wb"))
                            output.setnchannels(clip_format[0])
                            output.setsampwidth(clip_format[1])
                            output.setframerate(clip_format[2])
                        elif clip_format != audio_format:
                            raise HTTPException(422, "The selected WAV files have different audio formats.")
                        while frames := clip.readframes(65536):
                            output.writeframesraw(frames)
        except Exception as error:
            target.unlink(missing_ok=True)
            if isinstance(error, FileNotFoundError):
                raise HTTPException(404, "A paragraph audio file is missing.") from error
            if isinstance(error, (wave.Error, EOFError)):
                raise HTTPException(422, "A paragraph audio file is not a readable WAV.") from error
            raise
        return FileResponse(target, media_type="audio/wav", filename="vajin-narration.wav",
                            background=BackgroundTask(target.unlink, missing_ok=True))

    @app.get("/api/history/{key}/audio")
    def audio_output(key: UUID, format: str = "wav", download: bool = False):
        get_item("history", key)
        path = pending.path / "output" / f"{key.hex}.wav"
        if not path.is_file():
            raise HTTPException(404, "The generated audio file is missing.")
        if format == "wav":
            return FileResponse(path, media_type="audio/wav", filename=f"vajin-{key.hex[:8]}.wav" if download else None)
        if format != "mp3":
            raise HTTPException(422, "Use WAV or MP3.")
        import soundfile as sf
        target = pending.path / "tmp" / f"{uuid4().hex}.mp3"
        try:
            samples, rate = sf.read(path)
            sf.write(target, samples, rate, format="MP3")
        except (RuntimeError, ValueError) as error:
            target.unlink(missing_ok=True)
            raise HTTPException(503, "This installation of libsndfile does not support MP3 export.") from error
        return FileResponse(target, media_type="audio/mpeg", filename=f"vajin-{key.hex[:8]}.mp3",
                            background=BackgroundTask(target.unlink, missing_ok=True))

    def remove(kind, key, folder):
        get_item(kind, key)
        (pending.path / folder / f"{key.hex}.wav").unlink(missing_ok=True)
        pending.delete(kind, key.hex)
        return {"ok": True}

    @app.delete("/api/voices/{key}")
    def delete_voice(key: UUID):
        if generator.active:
            raise HTTPException(409, "Stop generation before deleting a voice.")
        generator.stop()
        return remove("voices", key, "voices")

    def remove_history(key: UUID):
        result = remove("history", key, "output")
        if generator.job.get("item", {}).get("id") == key.hex:
            generator.job = {"state": "idle"}
        return result

    @app.delete("/api/history/{key}")
    def delete_history(key: UUID):
        with generator.lock:
            return remove_history(key)

    @app.delete("/api/history")
    def delete_all_history():
        with generator.lock:
            if generator.active:
                raise HTTPException(409, "Stop generation before clearing history.")
            deleted = failed = 0
            for item in pending.list("history"):
                try:
                    remove_history(UUID(item["id"]))
                except OSError:
                    failed += 1
                else:
                    deleted += 1
            return {"deleted": deleted, "failed": failed}

    @app.put("/api/preferences")
    def set_preferences(body: Preferences):
        with generator.lock:
            saved = preferences()
            if (body.model_id and body.model_id != saved.get("model_id")
                    and not any(item["usable"] for item in speech_models() if item["id"] == body.model_id)):
                raise HTTPException(409, "Install the speech model before selecting it.")
            return pending.put("settings", {"id": "preferences", **saved, **body.model_dump(exclude_unset=True)})

    @app.post("/api/stop")
    def stop(body: StopOptions | None = None):
        if runtime.job["state"] == "installing":
            raise HTTPException(409, "Wait for dependency installation to finish.")
        if request_shutdown is None:
            raise HTTPException(503, "Start the application through its launcher to enable shutdown.")
        system = platform.system()
        terminal_failed = bool(body and body.open_terminal and not open_restart_terminal(system))
        return JSONResponse({"ok": True, "restart_command": restart_command(system, pending.path),
                             "terminal_failed": terminal_failed}, background=BackgroundTask(request_shutdown))

    dist = ROOT / "frontend" / "dist"
    if dist.is_dir():
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
    return app
