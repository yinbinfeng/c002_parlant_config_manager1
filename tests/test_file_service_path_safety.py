"""Regression checks for file operations with shell metacharacters in paths."""

import ast
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace


SOURCE = Path(__file__).resolve().parents[1] / "src" / "mining_agents" / "tools" / "file_service.py"


def _load_method(name):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE))
    manager = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "FileServiceManager")
    method = next(node for node in manager.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    module = ast.Module(
        body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), method],
        type_ignores=[],
    )
    ast.fix_missing_locations(module)
    namespace = {"Path": Path}
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace[name]


class NoShellToolkit:
    async def execute_shell(self, command):
        raise AssertionError("File metadata and search must not invoke a shell")


class FileServicePathSafetyTests(unittest.TestCase):
    def test_file_size_uses_file_api_for_metacharacter_path(self):
        with tempfile.TemporaryDirectory() as temporary_root:
            path = Path(temporary_root) / "a'b;literal.txt"
            path.write_bytes(b"safe")
            get_file_size = _load_method("get_file_size")

            size = asyncio.run(get_file_size(SimpleNamespace(toolkit=NoShellToolkit()), str(path)))

            self.assertEqual(size, 4)

    def test_search_uses_glob_without_running_shell(self):
        with tempfile.TemporaryDirectory() as temporary_root:
            root = Path(temporary_root) / "group;literal"
            nested = root / "nested"
            nested.mkdir(parents=True)
            top_file = root / "top.txt"
            nested_file = nested / "a'b;literal.txt"
            top_file.write_text("top", encoding="utf-8")
            nested_file.write_text("nested", encoding="utf-8")
            search_files = _load_method("search_files")
            manager = SimpleNamespace(toolkit=NoShellToolkit())

            recursive = asyncio.run(search_files(manager, str(root), "*.txt", True))
            direct = asyncio.run(search_files(manager, str(root), "*.txt", False))

            self.assertEqual(set(recursive), {str(top_file), str(nested_file)})
            self.assertEqual(direct, [str(top_file)])


if __name__ == "__main__":
    unittest.main()
