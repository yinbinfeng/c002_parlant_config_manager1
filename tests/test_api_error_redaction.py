"""Ensure internal exception text does not reach API callers."""

import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace


SOURCE = Path(__file__).resolve().parents[1] / "parlantmanagerapi" / "app.py"
MARKER = "synthetic-internal-secret-marker"


class ResponseError(Exception):
    def __init__(self, status_code, detail):
        self.status_code = status_code
        self.detail = detail


async def _fail_pipeline(**_kwargs):
    raise RuntimeError(MARKER)


def _load_endpoint(name, namespace):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE))
    endpoint = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == name)
    endpoint.decorator_list = []
    module = ast.Module(
        body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), endpoint],
        type_ignores=[],
    )
    ast.fix_missing_locations(module)
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace[name]


def _request(**overrides):
    fields = {
        "taskId": "task-1",
        "agentName": "demo",
        "agentScenario": "inbound",
        "region": "example",
        "industry": "example",
        "industryDesc": "example",
        "useCase": "example",
        "useCaseDesc": "example",
        "supportedLanguages": "zh-CN",
        "sop": "example",
        "sopMarkdown": "",
        "questions": [SimpleNamespace(model_dump=lambda: {"question": "example", "answer": "example"})],
        "confirmedVariables": None,
        "confirmedInputDigest": None,
        "persistArtifacts": False,
        "debugOutputDir": "",
        "sopStructureMode": "auto",
        "model_dump": lambda: {},
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


class ApiErrorRedactionTests(unittest.TestCase):
    def test_create_agent_keeps_actionable_input_error(self):
        endpoint = _load_endpoint(
            "create_agent",
            {"HTTPException": ResponseError, "run_step1_and_get_sop": _fail_pipeline},
        )

        with self.assertRaises(ResponseError) as caught:
            asyncio.run(endpoint(_request(industryDesc="")))

        self.assertEqual(caught.exception.status_code, 422)
        self.assertEqual(caught.exception.detail, "industryDesc must not be empty")

    def test_create_agent_hides_internal_exception_text(self):
        endpoint = _load_endpoint(
            "create_agent",
            {
                "HTTPException": ResponseError,
                "run_step1_and_get_sop": _fail_pipeline,
                "logger": SimpleNamespace(error=lambda *_args: None),
            },
        )

        with self.assertRaises(ResponseError) as caught:
            asyncio.run(endpoint(_request()))

        self.assertEqual(caught.exception.status_code, 500)
        self.assertNotIn(MARKER, str(caught.exception.detail))

    def test_question_confirm_hides_internal_exception_text(self):
        endpoint = _load_endpoint(
            "question_confirm",
            {
                "HTTPException": ResponseError,
                "_log_api_request": lambda *_args: None,
                "run_step3_to_step9_and_get_final_sop": _fail_pipeline,
                "logger": SimpleNamespace(error=lambda *_args: None),
            },
        )

        with self.assertRaises(ResponseError) as caught:
            asyncio.run(endpoint(_request()))

        self.assertEqual(caught.exception.status_code, 500)
        self.assertNotIn(MARKER, str(caught.exception.detail))


if __name__ == "__main__":
    unittest.main()
