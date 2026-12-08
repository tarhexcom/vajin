---
title: Vajin – Persian AI Voice Studio
emoji: 🎙️
colorFrom: green
colorTo: yellow
sdk: docker
app_port: 7860
suggested_hardware: cpu-basic
pinned: false
---

# Vajin – Persian AI Voice Studio

**Give words a voice.**

[راهنمای کامل فارسی](README.fa.md) · [Security](SECURITY.md)

Vajin generates Persian speech locally with Chatterbox Persian Expressive V2.5 and OmniVoice. The browser interface supports reference voices, generation history, and WAV/MP3 exports. In **Paragraph narration**, separate paragraphs with blank lines, generate each section, and download the complete narration as one WAV file. The editor accepts up to 2,000 characters.

> **0.3.0** is the current stable release. CPU speech generation was verified on Apple Silicon and Windows x64 during beta testing. MPS speech generation was also verified on a Mac with Apple Silicon. CUDA is optional for compatible NVIDIA GPUs and requires a CUDA-enabled PyTorch installation. It is not available on Apple Silicon and has not been verified with Vajin.

## Install

1. Download `Vajin-v0.3.0.zip` from the [release notes](https://github.com/mahandevix/vajin/releases/tag/v0.3.0) and extract it. The archive includes the built interface. `SHA256SUMS.txt` is available on the same release page.
2. In the extracted folder, open `start.command` on macOS or `start.bat` on Windows. If Finder cannot open the script, run `bash start.command` in Terminal from that folder.
3. The browser opens at [127.0.0.1:8000](http://127.0.0.1:8000). In **Setup**, choose a speech model, install it, and select **Test model**.

Vajin reuses Python **3.11 or 3.12** when available. Otherwise, the first launch downloads a private copy of Python into the Vajin folder (about 27 MB on macOS, 49 MB on Windows x64).

Check the storage estimate in Setup for the selected speech model. Setup needs internet access. Generation runs on the device. Local data persists when you replace the application folder.

## Stop and restart Vajin

In **Settings → Stop server**, you can stop Vajin and open Terminal on macOS or PowerShell on Windows from the confirmation dialog. After shutdown, select **Copy command**, paste the command into that window, and press Enter. The command includes the full path to Vajin.

When updating Vajin, stop the running copy before launching it from the new folder.

## Development

In `frontend`, run `npm install` and `npm run build` with Node 22.12 or later. Run `python scripts/launcher.py setup --install-only` to prepare the web environment, then `python scripts/launcher.py smoke` to start the server, check the built UI and stop it. Install `backend/requirements.txt` and `httpx2` in a test environment to run `python -m unittest discover -s tests -v`.

Web dependencies live in `.venv-web`. The engine uses `.venv`, which allows existing installations to reuse their engine packages. For release builds, run `python scripts/package.py Vajin-v0.3.0.zip` after building the frontend.

**Setup** offers Chatterbox Persian Expressive V2.5 and OmniVoice. Choose an OmniVoice package based on the displayed download size and recommended memory. Installed models can be selected in **Settings → Speech model**.

[Model integration](docs/model-integration.md) · [OpenAPI documentation](http://127.0.0.1:8000/docs) · [Third-party notices](THIRD_PARTY_NOTICES.md) · [MIT license](LICENSE)


## Google Colab (experimental)

[![Open in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/tarhexcom/vajin/blob/colab/free-dual-engine/notebooks/Vajin_Colab_Free_Both_Engines.ipynb)

See [the Persian Colab guide](docs/colab-fa.md) for experimental Google Colab Free support. This community integration keeps the original Vajin interface and exposes both Chatterbox and OmniVoice through their existing setup screens. GPU availability is not guaranteed. In Colab only, Uvicorn binds to the runtime network interface so the built-in port proxy can reach it; backend Host/Origin checks remain restrictive. The notebook provisions a separate Python 3.12 with uv when Colab's host Python is newer than the application's supported range.
