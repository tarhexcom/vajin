import unittest
from pathlib import Path


class HuggingFaceDeploymentTests(unittest.TestCase):
    def test_docker_space_metadata_and_runtime_files_exist(self):
        root = Path(__file__).resolve().parents[1]
        readme = (root / "README.md").read_text(encoding="utf-8")
        dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
        entrypoint = (root / "deploy/huggingface/entrypoint.sh").read_text(encoding="utf-8")
        requirements = (root / "backend/requirements-engine-cpu.txt").read_text(encoding="utf-8")
        self.assertTrue(readme.startswith("---\n"))
        self.assertIn("sdk: docker", readme.split("---", 2)[1])
        self.assertIn("app_port: 7860", readme.split("---", 2)[1])
        self.assertIn("python:3.12-slim", dockerfile)
        self.assertIn("0.0.0.0", dockerfile)
        self.assertIn("PVS_ENGINE_PREINSTALLED=1", dockerfile)
        self.assertIn("PVS_REQUIRE_PERSISTENT_DATA", entrypoint)
        self.assertIn("torch==2.6.0+cpu", dockerfile)
        self.assertIn("chatterbox-tts==0.1.7", requirements)

    def test_deployment_guide_explains_cpu_private_storage_and_free_plan_gate(self):
        root = Path(__file__).resolve().parents[1]
        guide = (root / "docs/huggingface-private-cpu-fa.md").read_text(encoding="utf-8")
        self.assertIn("PRO", guide)
        self.assertIn("Private", guide)
        self.assertIn("Storage Bucket", guide)
        self.assertIn("OmniVoice ONNX", guide)
        self.assertIn("۴۸ ساعت", guide)
