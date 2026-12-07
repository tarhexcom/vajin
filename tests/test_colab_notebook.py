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
        markdown = "\n".join(
            "".join(cell.get("source", []))
            for cell in notebook["cells"]
            if cell["cell_type"] == "markdown"
        )
        self.assertIn("Chatterbox", markdown)
        self.assertIn("OmniVoice", markdown)
        self.assertIn("Drive", markdown)

    def test_notebook_cells_have_real_line_breaks_and_valid_python_syntax(self):
        path = Path(__file__).resolve().parents[1] / "notebooks" / "Vajin_Colab_Free_Both_Engines.ipynb"
        notebook = json.loads(path.read_text(encoding="utf-8"))
        for index, cell in enumerate(notebook["cells"]):
            if cell["cell_type"] != "code":
                continue
            source = "".join(cell.get("source", []))
            self.assertGreater(source.count("\\n"), 2, f"Code cell {index} is not split into real lines.")
            compile(source, f"colab-cell-{index}", "exec")


if __name__ == "__main__":
    unittest.main()
