"""Architecture contract tests for the active Broker/Executor runtime.

These source-level guards are intentionally narrower than runtime integration
tests. They prevent a future refactor from accidentally reactivating the legacy
path-based executor while the full socket/FD integration tests are being built.
"""
from __future__ import annotations

import ast
from pathlib import Path
import unittest


AGENT_ROOT = Path(__file__).resolve().parents[1] / "nexbridge_agent"


def _function_body(path: Path, function_name: str) -> list[ast.stmt]:
    module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    matches = [
        node
        for node in module.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == function_name
    ]
    if len(matches) != 1:
        raise AssertionError(f"Expected exactly one top-level {function_name} function.")
    return matches[0].body


def _class_method_body(path: Path, class_name: str, method_name: str) -> list[ast.stmt]:
    module = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    classes = [
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    ]
    if len(classes) != 1:
        raise AssertionError(f"Expected exactly one {class_name} class.")
    methods = [
        node for node in classes[0].body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == method_name
    ]
    if len(methods) != 1:
        raise AssertionError(f"Expected exactly one {class_name}.{method_name} method.")
    return methods[0].body


def _names_and_string_constants(nodes: list[ast.stmt]) -> tuple[set[str], set[str]]:
    names = {
        identifier
        for statement in nodes
        for node in ast.walk(statement)
        for identifier in (
            [node.id] if isinstance(node, ast.Name)
            else [node.attr] if isinstance(node, ast.Attribute)
            else []
        )
    }
    strings = {
        node.value for statement in nodes for node in ast.walk(statement)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    return names, strings


class ActiveRuntimeArchitectureContractTest(unittest.TestCase):
    def test_executor_entrypoint_uses_workspace_runtime_not_legacy_path_sandbox(self):
        body = _function_body(AGENT_ROOT / "service.py", "run_executor")
        names, _ = _names_and_string_constants(body)

        self.assertIn(
            "WorkspaceExecutorRequestHandler",
            names,
            "The active Executor entrypoint must construct the path-free workspace handler.",
        )
        self.assertIn(
            "WorkspacePackageScriptController",
            names,
            "The active Executor entrypoint must use the workspace-bound package controller.",
        )
        legacy = {
            "ExecutorCommandSandbox",
            "ExecutorProcessTable",
            "ExecutorProcessController",
            "ExecutorRequestHandler",
        }
        self.assertFalse(
            legacy.intersection(names),
            "The active Executor entrypoint still wires the legacy path-based execution stack.",
        )

    def test_executor_entrypoint_does_not_receive_source_project_paths_or_allowlists(self):
        body = _function_body(AGENT_ROOT / "service.py", "run_executor")
        _, strings = _names_and_string_constants(body)
        forbidden = {"project_root", "projects", "granted_root", "granted_projects"}
        self.assertFalse(
            forbidden.intersection(strings),
            "Executor runtime configuration must not contain owner source paths or project allowlists.",
        )

    def test_broker_socket_handler_has_no_legacy_path_execution_fallback(self):
        body = _class_method_body(
            AGENT_ROOT / "broker_service.py",
            "OwnerBrokerServer",
            "_handle",
        )
        names, strings = _names_and_string_constants(body)
        forbidden_names = {"_validate_project", "_approve_and_execute", "execute_approved_request"}
        self.assertFalse(
            forbidden_names.intersection(names),
            "Broker socket handling still routes requests into the legacy path-based execution path.",
        )
        self.assertNotIn(
            "project_path",
            strings,
            "Broker-to-Executor request construction must not expose project paths.",
        )


if __name__ == "__main__":
    unittest.main()
