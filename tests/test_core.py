import io
import json
import os
import shlex
import tempfile
import unittest
import wave
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.models import ARTIFACTS, Provisioner
from backend.storage import Storage


class StorageTests(unittest.TestCase):
    def test_persistence_and_deletion_by_kind(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Storage(Path(folder))
            store.put("voices", {"id": "test", "name": "آزمایش"})
            store.put("history", {"id": "test", "text": "سلام"})
            reopened = Storage(Path(folder))
            self.assertEqual(reopened.get("history", "test")["text"], "سلام")
            reopened.delete("history", "test")
            self.assertIsNone(reopened.get("history", "test"))
            self.assertEqual(reopened.get("voices", "test")["name"], "آزمایش")

    def test_model_rejects_partial_and_missing_weights(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            model = Provisioner(path)
            name = next(iter(ARTIFACTS))
            (path / name).write_bytes(b"unfinished")
            model.validate()
            self.assertFalse(model.status()["ready"])
            self.assertIn(name, model.status()["missing"])


class RuntimeDetailsTests(unittest.TestCase):
    def test_estimates_follow_operating_system(self):
        from backend.runtime import installation_details
        for system, machine, expected in (
            ("Darwin", "arm64", [250, 400]),
            ("Windows", "AMD64", [400, 600]),
            ("Linux", "x86_64", None),
        ):
            with self.subTest(system=system), patch("platform.system", return_value=system), \
                    patch("platform.machine", return_value=machine):
                details = installation_details()
                estimate = details["estimate"]
                self.assertEqual(estimate and estimate["download_mb"], expected)
                self.assertIn("torch==2.6.0", details["packages"])


class OmniVoiceRuntimePathTests(unittest.TestCase):
    def test_runtime_environment_can_be_kept_outside_drive_data(self):
        from backend.app import create_app

        with tempfile.TemporaryDirectory() as folder:
            data_path = Path(folder) / "drive-data"
            runtime_path = Path(folder) / "local-runtime"
            with patch.dict(os.environ, {
                "PVS_DATA_DIR": str(data_path),
                "PVS_OMNIVOICE_RUNTIME_DIR": str(runtime_path),
            }):
                with patch("backend.app.OmniProvisioner") as provisioner:
                    create_app()
            self.assertTrue(runtime_path.is_dir())
            self.assertEqual(provisioner.call_args_list[0].args[2], runtime_path)
            self.assertNotEqual(provisioner.call_args_list[0].args[2], data_path / "omnivoice-runtimes")


class LauncherHostTests(unittest.TestCase):
    def test_bind_host_defaults_to_loopback_and_can_be_overridden_for_colab(self):
        from scripts.launcher import bind_host

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('PVS_HOST', None)
            self.assertEqual(bind_host(), '127.0.0.1')
        with patch.dict(os.environ, {'PVS_HOST': '0.0.0.0'}):
            self.assertEqual(bind_host(), '0.0.0.0')


class LauncherTests(unittest.TestCase):
    def test_start_does_not_open_an_older_studio(self):
        from scripts.launcher import serve

        old = {"app": "persian-voice-studio", "version": "0.1.1-beta.1"}
        with patch("scripts.launcher.request", return_value=old), patch("scripts.launcher.webbrowser.open") as open_browser:
            with self.assertRaisesRegex(SystemExit, "0.1.1-beta.1 is still running"):
                serve()
            open_browser.assert_not_called()


class ApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from backend.app import create_app
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        with patch.dict(os.environ, {"PVS_DATA_DIR": self.temp.name}):
            self.client = TestClient(create_app(), base_url="http://127.0.0.1:8000")
        self.addCleanup(self.client.close)
        status = self.client.get("/api/status")
        self.assertEqual(status.status_code, 200)
        self.headers = {"x-studio-token": status.json()["token"]}

    def test_settings_version_matches_package(self):
        manifest = Path(__file__).resolve().parents[1] / "frontend" / "package.json"
        version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
        self.assertEqual(self.client.get("/api/status").json()["version"], version)

    def test_health_and_origin_guard(self):
        self.assertEqual(self.client.get("/api/health").json()["app"], "persian-voice-studio")
        self.assertEqual(self.client.get("/api/status", headers={"Origin": "https://example.com"}).status_code, 403)
        self.assertEqual(self.client.get("/api/status", headers={"Host": "example.com"}).status_code, 400)
        self.assertEqual(self.client.post("/api/model/cancel").status_code, 403)

    def test_hugging_face_space_host_and_origin_are_trusted_exactly(self):
        from fastapi.testclient import TestClient
        from backend.app import create_app

        space_host = "private-vajin.hf.space"
        with patch.dict(os.environ, {"PVS_PUBLIC_HOST": space_host}):
            client = TestClient(create_app(), base_url="http://127.0.0.1:8000")
        self.addCleanup(client.close)

        response = client.get("/api/health", headers={
            "Host": space_host,
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        })
        self.assertEqual(response.status_code, 200)

        response = client.get("/api/status", headers={
            "Host": space_host,
            "Origin": f"https://{space_host}",
            "Sec-Fetch-Site": "same-origin",
        })
        self.assertEqual(response.status_code, 200)

        response = client.get("/api/health", headers={
            "Host": space_host,
            "Origin": "https://attacker.example",
            "Sec-Fetch-Site": "cross-site",
        })
        self.assertEqual(response.status_code, 403)

        response = client.get("/api/health", headers={
            "Host": "attacker.example",
            "Origin": f"https://{space_host}",
        })
        self.assertEqual(response.status_code, 400)

        response = client.post("/api/model/cancel", headers={
            "Host": space_host,
            "Origin": f"https://{space_host}",
            "Sec-Fetch-Site": "same-origin",
        })
        self.assertEqual(response.status_code, 403)

    def test_hugging_face_space_host_uses_platform_builtin_variable(self):
        from fastapi.testclient import TestClient
        from backend.app import create_app

        with patch.dict(os.environ, {"PVS_PUBLIC_HOST": "", "HF_SPACE_HOST": "private-vajin.hf.space"}):
            client = TestClient(create_app(), base_url="http://127.0.0.1:8000")
        self.addCleanup(client.close)
        response = client.get("/api/health", headers={"Host": "private-vajin.hf.space"})
        self.assertEqual(response.status_code, 200)

    def test_colab_proxy_origin_is_opt_in_and_exact(self):
        from fastapi.testclient import TestClient
        from backend.app import create_app

        trusted_origin = "https://colab-proxy.example.googleusercontent.com"
        with patch.dict(os.environ, {"PVS_COLAB_PROXY_ORIGIN": trusted_origin}):
            client = TestClient(create_app(), base_url="http://127.0.0.1:8000")
        self.addCleanup(client.close)

        response = client.get("/api/health", headers={
            "Origin": trusted_origin, "Sec-Fetch-Site": "cross-site",
        })
        self.assertEqual(response.status_code, 200)

        # Colab's top-level link navigation can omit Origin; only a read-only
        # document GET is accepted in that case.
        # Colab can rewrite the Host header on requests through its port proxy.
        # The exact configured Origin must still be required for proxied API fetches.
        response = client.get("/api/health", headers={
            "Host": "internal-colab-upstream",
            "Origin": trusted_origin,
            "Sec-Fetch-Site": "same-origin",
        })
        self.assertEqual(response.status_code, 200)

        # Some same-origin GET fetches and top-level navigations omit Origin.
        response = client.get("/api/health", headers={
            "Host": "internal-colab-upstream",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        })
        self.assertEqual(response.status_code, 200)
        response = client.get("/api/health", headers={
            "Host": "localhost:8080",
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Dest": "empty",
        })
        self.assertEqual(response.status_code, 200)

        # A write request with a rewritten loopback Host reaches token
        # validation; the Host allowance does not bypass the session token.
        response = client.post("/api/model/cancel", headers={
            "Host": "127.0.0.1:8080",
            "Sec-Fetch-Site": "same-origin",
        })
        self.assertEqual(response.status_code, 403)
        response = client.get("/api/health", headers={
            "Host": "internal-colab-upstream",
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        })
        self.assertEqual(response.status_code, 200)

        # A host mismatch from a cross-site or unknown origin is still rejected.
        response = client.get("/api/health", headers={
            "Host": "internal-colab-upstream",
            "Origin": "https://attacker.example",
            "Sec-Fetch-Site": "cross-site",
        })
        self.assertEqual(response.status_code, 400)

        response = client.post("/api/model/cancel", headers={
            "Host": "colab-proxy.example.googleusercontent.com",
            "Sec-Fetch-Site": "cross-site",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Dest": "document",
        })
        self.assertEqual(response.status_code, 403)

        response = client.get("/api/health", headers={
            "Origin": "https://attacker.example", "Sec-Fetch-Site": "cross-site",
        })
        self.assertEqual(response.status_code, 403)

        response = client.get("/api/health", headers={
            "Host": "internal-colab-upstream", "Origin": trusted_origin,
            "Sec-Fetch-Site": "same-origin",
        })
        self.assertEqual(response.status_code, 200)

        with patch.dict(os.environ, {"PVS_COLAB_PROXY_ORIGIN": ""}):
            local_only = TestClient(create_app(), base_url="http://127.0.0.1:8000")
        self.addCleanup(local_only.close)
        response = local_only.get("/api/health", headers={
            "Origin": trusted_origin, "Sec-Fetch-Site": "cross-site",
        })
        self.assertEqual(response.status_code, 403)

    def test_shutdown_returns_restart_command_and_opens_terminal_only_on_request(self):
        from fastapi.testclient import TestClient
        from backend.app import ROOT, create_app

        shutdowns = []
        with patch.dict(os.environ, {"PVS_DATA_DIR": self.temp.name}):
            client = TestClient(create_app(lambda: shutdowns.append(True)), base_url="http://127.0.0.1:8000")
            self.addCleanup(client.close)
            with patch("backend.app.platform.system", return_value="Darwin"), \
                    patch("backend.app.open_restart_terminal", return_value=False) as open_terminal:
                denied = client.post("/api/stop", json={"open_terminal": True})
                self.assertEqual(denied.status_code, 403)
                open_terminal.assert_not_called()
                response = client.post("/api/stop", headers=self.headers)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["terminal_failed"])
                command = shlex.split(response.json()["restart_command"])
                self.assertEqual(command[-2:], ["/bin/bash", str(ROOT / "start.command")])
                open_terminal.assert_not_called()
                response = client.post("/api/stop", headers=self.headers, json={"open_terminal": True})
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()["terminal_failed"])
                open_terminal.assert_called_once_with("Darwin")
        self.assertEqual(shutdowns, [True, True])

    def test_powershell_restart_command_quotes_literal_paths(self):
        from backend.app import restart_command

        with patch("backend.app.ROOT", Path("Vajin’s Project [1]")), patch("backend.app.PORT", 8001), \
                patch.dict(os.environ, {"PVS_DATA_DIR": "enabled"}):
            command = restart_command("Windows", Path("Vajin's Data"))
        self.assertIn("Set-Location -LiteralPath 'Vajin’’s Project [1]'", command)
        self.assertIn("$env:PVS_PORT = '8001'", command)
        self.assertIn("$env:PVS_DATA_DIR = 'Vajin''s Data'", command)
        self.assertTrue(command.endswith(r"; .\start.bat }"))

    def test_request_limits_apply_before_audio_parsing(self):
        response = self.client.post("/api/voices", headers={**self.headers, "Content-Length": str(27 * 1024 * 1024)})
        self.assertEqual(response.status_code, 413)
        response = self.client.post("/api/generate", headers={**self.headers, "Transfer-Encoding": "chunked"})
        self.assertEqual(response.status_code, 411)

    def test_generation_requires_setup(self):
        self.assertEqual(self.client.post("/api/generate", headers=self.headers, json={"text": "سلام"}).status_code, 409)
        self.assertEqual(self.client.post("/api/generate", headers=self.headers, json={"text": " "}).status_code, 422)
        self.assertEqual(self.client.get("/api/history").json(), [])

    def test_clear_history_removes_only_generated_audio_and_can_be_retried(self):
        store = Storage(Path(self.temp.name))
        outputs = [store.path / "output" / f"{uuid4().hex}.wav" for _ in range(3)]
        for output in outputs:
            store.put("history", {"id": output.stem, "text": "آزمایش"})
        for output in outputs[:2]:
            output.write_bytes(b"audio")
        # A path that cannot be unlinked simulates a file the OS will not remove.
        outputs[1].unlink()
        outputs[1].mkdir()
        reference = store.path / "voices" / f"{uuid4().hex}.wav"
        reference.write_bytes(b"reference")
        store.put("voices", {"id": reference.stem, "name": "Sample"})

        self.assertEqual(self.client.delete("/api/history").status_code, 403)
        response = self.client.delete("/api/history", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"deleted": 2, "failed": 1})
        self.assertFalse(outputs[0].exists())
        self.assertEqual([entry["id"] for entry in store.list("history")], [outputs[1].stem])
        self.assertTrue(reference.exists())
        self.assertEqual(store.list("voices")[0]["id"], reference.stem)

        outputs[1].rmdir()
        response = self.client.delete("/api/history", headers=self.headers)
        self.assertEqual(response.json(), {"deleted": 1, "failed": 0})
        self.assertEqual(self.client.get("/api/history").json(), [])

    def test_pronunciations_persist_and_change_only_the_text_sent_to_the_engine(self):
        source = "«Narration»، narrationی، narration‌های بعدی، narrations، prenarration، نریشن، نَریشن، كسری و Audio."
        expected = "«نِرِیشِن»، نِرِیشِنی، نِرِیشِن‌های بعدی، narrations، prenarration، نِرِیشِن، نَریشن، کَسْرا و awdio."
        with patch.object(Provisioner, "status", return_value={
            "ready": True, "job": {"state": "done"}, "download_bytes": 1, "required_bytes": 1,
        }), \
                patch("backend.app.Runtime", return_value=SimpleNamespace(job={"state": "ready", "devices": ["cpu"]})), \
                patch("backend.app.Generator.start", return_value={"state": "running"}) as start:
            from backend.app import create_app
            from fastapi.testclient import TestClient

            path = "/api/pronunciations"
            for word, pronunciation in [
                ("narration", "نَرِیشِن"), ("Narration", "نِرِیشِن"),
                ("نریشن", "نِرِیشِن"), ("کسری", "کَسْرا"), ("audio", "awdio"),
            ]:
                response = self.client.post(path, headers=self.headers, json={"word": word, "pronunciation": pronunciation})
                self.assertEqual(response.status_code, 200)
            invalid = self.client.post(path, headers=self.headers, json={"word": "two words", "pronunciation": "تِست"})
            self.assertEqual(invalid.status_code, 422)

            with patch.dict(os.environ, {"PVS_DATA_DIR": self.temp.name}):
                reopened = TestClient(create_app(), base_url="http://127.0.0.1:8000")
            self.addCleanup(reopened.close)
            self.assertCountEqual([entry["id"] for entry in reopened.get(path).json()],
                                  ["narration", "نریشن", "کسری", "audio"])
            response = reopened.post("/api/generate", json={"text": source}, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            sent = start.call_args.args[0]
            self.assertEqual(sent["text"], source)
            self.assertEqual(sent["spoken_text"], expected)

            self.assertEqual(reopened.delete(f"{path}/narration", headers=self.headers).status_code, 200)
            reopened.post("/api/generate", json={"text": "narrationی"}, headers=self.headers)
            self.assertEqual(start.call_args.args[0]["spoken_text"], "narrationی")

    def test_narration_export_uses_selected_versions_in_order(self):
        store = Storage(Path(self.temp.name))
        clips = []
        for value in (1, 2, 3, 4):
            key = uuid4().hex
            store.put("history", {"id": key, "text": "آزمایش", "created": "2026-01-01"})
            with wave.open(str(store.path / "output" / f"{key}.wav"), "wb") as clip:
                clip.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                clip.writeframes(bytes([value, 0]) * 2)
            clips.append(key)

        payload = {"clips": [clips[0], clips[3], clips[2]]}
        self.assertEqual(self.client.post("/api/narration/export", json=payload).status_code, 403)
        response = self.client.post("/api/narration/export", headers=self.headers, json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "audio/wav")
        with wave.open(io.BytesIO(response.content), "rb") as audio:
            self.assertEqual(audio.getframerate(), 24000)
            self.assertEqual(audio.readframes(6), b"\x01\x00" * 2 + b"\x04\x00" * 2 + b"\x03\x00" * 2)
        self.assertEqual(list((store.path / "tmp").iterdir()), [])
        self.assertEqual(len(store.list("history")), 4)

        (store.path / "output" / f"{clips[0]}.wav").unlink()
        missing = self.client.post("/api/narration/export", headers=self.headers, json=payload)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(list((store.path / "tmp").iterdir()), [])

    def test_startup_waits_for_both_checks(self):
        from fastapi.testclient import TestClient
        from backend.app import create_app
        runtime = SimpleNamespace(job={"state": "checking"})
        model = {"ready": False, "job": {"state": "validate"}, "required_bytes": 1, "free_bytes": 2,
                 "download_progress": {"saved": 0}, "download_bytes": 1}
        with patch.dict(os.environ, {"PVS_DATA_DIR": self.temp.name}), \
                patch("backend.app.Runtime", return_value=runtime), \
                patch.object(Provisioner, "status", return_value=model):
            client = TestClient(create_app(), base_url="http://127.0.0.1:8000")
            self.addCleanup(client.close)
            self.assertIsNone(client.get("/api/status").json()["startup_page"])
            runtime.job = {"state": "ready"}
            self.assertIsNone(client.get("/api/status").json()["startup_page"])
            model["job"]["state"] = "done"
            self.assertEqual(client.get("/api/status").json()["startup_page"], "setup")
            model["ready"] = True
            self.assertEqual(client.get("/api/status").json()["startup_page"], "studio")
            runtime.job = {"state": "missing"}
            self.assertEqual(client.get("/api/status").json()["startup_page"], "setup")

    def test_settings_round_trip(self):
        payload = {"language": "en", "theme": "light", "device": "cpu"}
        self.assertEqual(self.client.put("/api/preferences", headers=self.headers, json=payload).status_code, 200)
        self.assertEqual(self.client.get("/api/status").json()["preferences"]["language"], "en")

    def test_production_frontend(self):
        if not Path("frontend/dist/index.html").exists():
            self.skipTest("Production assets are not present")
        response = self.client.get("/")
        self.assertIn("<title>واجین – استودیوی هوشمند گفتار فارسی</title>", response.text)
        self.assertIn('name="application-name" content="Vajin"', response.text)
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
        self.assertIn("media-src 'self' blob:", response.headers["Content-Security-Policy"])
        self.assertEqual(self.client.get("/openapi.json").json()["info"]["title"], "Vajin – Persian AI Voice Studio")
