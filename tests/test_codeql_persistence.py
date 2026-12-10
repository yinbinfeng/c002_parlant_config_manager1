"""Path safety regressions for the committed API code.

Extract the target functions so these tests run even when unrelated application
imports require local files absent from the committed tree.
"""

import ast
import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]


def _load_function(relative_path, name, namespace):
    path = ROOT / relative_path
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    function = next(
        node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )
    function.decorator_list = []
    module = ast.Module(
        body=[
            ast.ImportFrom(
                module="__future__", names=[ast.alias(name="annotations")], level=0
            ),
            function,
        ],
        type_ignores=[],
    )
    ast.fix_missing_locations(module)
    exec(compile(module, str(path), "exec"), namespace)
    return namespace[name]


class RejectedOutputDirectory(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code
        self.detail = detail


class CodeQLPersistenceTests(unittest.TestCase):
    def test_api_rejects_client_selected_output_directory(self):
        namespace = {
            "HTTPException": RejectedOutputDirectory,
            "_log_api_request": lambda *_: None,
        }
        question_confirm = _load_function(
            "parlantmanagerapi/app.py", "question_confirm", namespace
        )
        request = SimpleNamespace(
            debugOutputDir="C:/untrusted-location", model_dump=lambda: {}
        )

        with self.assertRaises(RejectedOutputDirectory) as caught:
            asyncio.run(question_confirm(request))

        self.assertEqual(caught.exception.status_code, 422)
        self.assertIn("debugOutputDir is no longer accepted", caught.exception.detail)

    def test_persistence_creates_server_directory_without_replacing_prior_run(self):
        with tempfile.TemporaryDirectory() as temporary_root:
            project_root = Path(temporary_root)
            source = project_root / "generated"
            source.mkdir()
            (source / "result.json").write_text('{"status":"ok"}', encoding="utf-8")
            base = project_root / "output" / "parlantmanager_api_runs"
            old_run = base / "question_confirm_existing"
            old_run.mkdir(parents=True)
            (old_run / "keep.txt").write_text("keep", encoding="utf-8")

            namespace = {
                "__file__": str(project_root / "parlantmanagerapi" / "step3_service.py"),
                "Path": Path,
                "os": os,
                "shutil": shutil,
                "uuid4": uuid4,
            }
            _load_function("parlantmanagerapi/step3_service.py", "_win_long_path", namespace)
            persist = _load_function(
                "parlantmanagerapi/step3_service.py", "_persist_pipeline_output", namespace
            )
            persist(source)

            self.assertEqual((old_run / "keep.txt").read_text(encoding="utf-8"), "keep")
            new_runs = [path for path in base.iterdir() if path != old_run]
            self.assertEqual(len(new_runs), 1)
            self.assertTrue(new_runs[0].name.startswith("question_confirm_"))
            self.assertEqual(
                (new_runs[0] / "pipeline_output" / "result.json").read_text(
                    encoding="utf-8"
                ),
                '{"status":"ok"}',
            )


if __name__ == "__main__":
    unittest.main()
