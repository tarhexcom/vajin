import json
import unittest
from pathlib import Path


class ColabNotebookTests(unittest.TestCase):
    def test_notebook_is_valid_and_targets_both_engines(self):
        path = Path(__file__).resolve().parents[1] / "notebooks" / "Vajin_Colab_Free_Both_Engines.ipynb"
        notebook = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(notebook["nbformat"], 4)
        self.assertTrue(notebook["cells"])
        source = "\n".join(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell["cell_type"] == "code"
        )
        self.assertIn("tarhexcom/vajin.git", source)
        self.assertIn("colab/free-dual-engine", source)
        self.assertIn("PVS_COLAB_PROXY_ORIGIN", source)
        self.assertIn("PVS_DATA_DIR", source)
        self.assertIn("uv", source)
        self.assertIn("UV_BIN, 'python', 'install', '3.12'", source)
        self.assertIn("3.12", source)
        self.assertIn("COLAB_PYTHON", source)
        markdown = "\n".join(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell["cell_type"] == "markdown"
        )
        self.assertIn("Chatterbox", markdown)
        self.assertIn("OmniVoice", markdown)
        self.assertIn("Drive", markdown)
        self.assertIn("Python 3.12", markdown)

    def test_setup_and_server_cells_use_managed_interpreter_and_guard_prerequisites(self):
        path = Path(__file__).resolve().parents[1] / "notebooks" / "Vajin_Colab_Free_Both_Engines.ipynb"
        notebook = json.loads(path.read_text(encoding="utf-8"))
        cells = [cell for cell in notebook["cells"] if cell["cell_type"] == "code"]
        setup = next("".join(cell["source"]) for cell in cells if "'setup', '--install-only'" in "".join(cell["source"]))
        server = next("".join(cell["source"]) for cell in cells if "proxyPort" in "".join(cell["source"]))
        self.assertIn("str(COLAB_PYTHON)", setup)
        self.assertIn("WEB_PYTHON", setup)
        self.assertIn("WEB_PYTHON", server)
        self.assertIn("not Path(WEB_PYTHON).is_file()", server)


    def test_final_cell_does_not_stop_the_server_during_run_all(self):
        path = Path(__file__).resolve().parents[1] / "notebooks" / "Vajin_Colab_Free_Both_Engines.ipynb"
        notebook = json.loads(path.read_text(encoding="utf-8"))
        final_code = next(
            cell for cell in reversed(notebook["cells"])
            if cell["cell_type"] == "code"
        )
        source = "".join(final_code["source"])
        self.assertIn("server_process.poll()", source)
        self.assertNotIn("server_process.terminate()", source)
        self.assertNotIn("server_process.kill()", source)


    def test_notebook_stops_stale_server_before_replacing_source_and_starting_new_server(self):
        path = Path(__file__).resolve().parents[1] / "notebooks" / "Vajin_Colab_Free_Both_Engines.ipynb"
        notebook = json.loads(path.read_text(encoding="utf-8"))
        code = ["".join(cell["source"]) for cell in notebook["cells"] if cell["cell_type"] == "code"]
        clone = next(cell for cell in code if "git', 'clone'" in cell)
        server = next(cell for cell in code if "proxyPort" in cell)
        self.assertLess(clone.index("'stop'"), clone.index("shutil.rmtree(REPO_DIR)"))
        self.assertLess(server.index("'stop'"), server.index("server_process = subprocess.Popen"))
        self.assertIn("stale proxy environment", clone)
        self.assertIn("just-cloned backend", server)


    def test_notebook_cells_have_real_line_breaks_and_valid_python_syntax(self):
        path = Path(__file__).resolve().parents[1] / "notebooks" / "Vajin_Colab_Free_Both_Engines.ipynb"
        notebook = json.loads(path.read_text(encoding="utf-8"))
        for index, cell in enumerate(notebook["cells"]):
            if cell["cell_type"] != "code":
                continue
            source = "".join(cell.get("source", []))
            self.assertGreater(source.count("\n"), 2, f"Code cell {index} is not split into real lines.")
            compile(source, f"colab-cell-{index}", "exec")


if __name__ == "__main__":
    unittest.main()
