import json
import os
import socket
import tempfile
import time
import unittest
from pathlib import Path

from nexbridge_agent.approval_protocol import ApprovalRequest, HMACGrantAuthority
from nexbridge_agent.executor_process_control import ExecutorProcessController
from nexbridge_agent.executor_processes import ExecutorProcessTable
from nexbridge_agent.executor_service import ExecutorRequestHandler
from nexbridge_agent.unix_ipc import send_json


def _test_command_builder(argv, _project, _environment):
    """Explicit unconfined launcher for isolated RPC unit tests only."""
    return argv


class ExecutorProcessRpcTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "demo"
        self.project.mkdir()
        (self.project / "package.json").write_text(
            json.dumps({"scripts": {"dev": "node server.js", "build": "node build.js"}})
        )
        self.bin = self.root / "bin"
        self.bin.mkdir()
        fake_npm = self.bin / "npm"
        fake_npm.write_text(
            "#!/usr/bin/python3\n"
            "import sys, time\n"
            "print('fake npm ready', flush=True)\n"
            "if len(sys.argv) > 2 and sys.argv[2] == 'dev': time.sleep(10)\n"
            "else: print('fake npm complete', flush=True)\n"
        )
        fake_npm.chmod(0o755)
        self.argv = [str(fake_npm), "run", "dev"]
        self.authority = HMACGrantAuthority(b"r" * 32, "process-rpc-test-instance")
        self.table = ExecutorProcessTable(max_active=2, max_runtime_seconds=20, command_builder=_test_command_builder)
        self.controller = ExecutorProcessController(
            granted_root=self.root,
            granted_projects={"demo"},
            authority=self.authority,
            process_table=self.table,
        )
        self.handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid(),
            authority=self.authority,
            process_controller=self.controller,
            command_builder=_test_command_builder,
        )

    def tearDown(self):
        self.handler.shutdown()
        self.temp.cleanup()

    def _approval(self, operation, argv, request_id):
        return ApprovalRequest.create(
            request_id=request_id,
            project_path=self.project,
            granted_root=self.root,
            operation=operation,
            argv=argv,
            working_directory=self.project,
            **({
                "snapshot_id": "rpc-test-snapshot-0001",
                "snapshot_digest": "a" * 64,
                "source_generation": "b" * 64,
            } if operation == "package_script" else {}),
        )

    def _invoke(self, envelope):
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, envelope)
            return self.handler.handle(server)
        finally:
            client.close()
            server.close()

    def _start_rpc(self, request_id="rpc-start-1", argv=None, grant=None):
        command = argv or self.argv
        approval = self._approval("package_script", command, request_id)
        signed = grant or self.authority.issue(approval)
        return self._invoke({
            "rpc": {
                "action": "start",
                "request_id": request_id,
                "project_path": str(self.project),
                "operation": "package_script",
                "argv": command,
                "cwd": str(self.project),
                "project_id": "demo",
                "snapshot_id": approval.snapshot_id,
                "snapshot_digest": approval.snapshot_digest,
                "source_generation": approval.source_generation,
            },
            "grant": signed.token,
        })

    def test_start_requires_and_consumes_exact_signed_grant(self):
        started = self._start_rpc()
        self.assertTrue(started["ok"])
        self.assertEqual(started["action"], "start")
        self.assertEqual(started["status"], "running")
        self.assertNotIn("grant", started)

        approval = self._approval("package_script", self.argv, "rpc-start-2")
        grant = self.authority.issue(approval)
        with self.assertRaises(PermissionError):
            self._invoke({
                "rpc": {
                    "action": "start",
                    "request_id": "rpc-start-2",
                    "project_path": str(self.project),
                    "operation": "package_script",
                    "argv": [*self.argv[:2], "build"],
                    "cwd": str(self.project),
                    "project_id": "demo",
                    "snapshot_id": approval.snapshot_id,
                    "snapshot_digest": approval.snapshot_digest,
                    "source_generation": approval.source_generation,
                },
                "grant": grant.token,
            })

    def test_replayed_start_grant_is_rejected(self):
        request_id = "rpc-replay-start"
        approval = self._approval("package_script", self.argv, request_id)
        grant = self.authority.issue(approval)
        envelope = {
            "rpc": {
                "action": "start",
                "request_id": request_id,
                "project_path": str(self.project),
                "operation": "package_script",
                "argv": self.argv,
                "cwd": str(self.project),
                "project_id": "demo",
                "snapshot_id": approval.snapshot_id,
                "snapshot_digest": approval.snapshot_digest,
                "source_generation": approval.source_generation,
            },
            "grant": grant.token,
        }
        self.assertTrue(self._invoke(envelope)["ok"])
        with self.assertRaises(PermissionError):
            self._invoke(envelope)

    def test_process_rpc_authenticates_broker_uid_before_dispatch(self):
        wrong_handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid() + 1,
            authority=self.authority,
            process_controller=self.controller,
            command_builder=_test_command_builder,
        )
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, {
                "rpc": {
                    "action": "list",
                    "request_id": "rpc-wrong-peer",
                    "project_path": str(self.project),
                }
            })
            with self.assertRaises(PermissionError):
                wrong_handler.handle(server)
        finally:
            client.close()
            server.close()

    def test_lifecycle_rpc_fails_closed_without_configured_controller(self):
        handler = ExecutorRequestHandler(
            granted_root=self.root,
            broker_uid=os.getuid(),
            authority=self.authority,
        )
        client, server = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            send_json(client, {
                "rpc": {
                    "action": "list",
                    "request_id": "rpc-no-controller",
                    "project_path": str(self.project),
                }
            })
            with self.assertRaises(PermissionError):
                handler.handle(server)
        finally:
            client.close()
            server.close()

    def test_start_rejects_missing_grant_and_unapproved_argv(self):
        missing_approval = self._approval("package_script", self.argv, "rpc-no-grant")
        with self.assertRaises((ValueError, PermissionError)):
            self._invoke({
                "rpc": {
                    "action": "start",
                    "request_id": "rpc-no-grant",
                    "project_path": str(self.project),
                    "operation": "package_script",
                    "argv": self.argv,
                    "cwd": str(self.project),
                    "project_id": "demo",
                    "snapshot_id": missing_approval.snapshot_id,
                    "snapshot_digest": missing_approval.snapshot_digest,
                    "source_generation": missing_approval.source_generation,
                }
            })
        approval = self._approval("package_script", self.argv, "rpc-wrong-command")
        grant = self.authority.issue(approval)
        with self.assertRaises(PermissionError):
            self._invoke({
                "rpc": {
                    "action": "start",
                    "request_id": "rpc-wrong-command",
                    "project_path": str(self.project),
                    "operation": "package_script",
                    "argv": ["/usr/bin/python3", "-c", "print('not a package script')"],
                    "cwd": str(self.project),
                    "project_id": "demo",
                    "snapshot_id": approval.snapshot_id,
                    "snapshot_digest": approval.snapshot_digest,
                    "source_generation": approval.source_generation,
                },
                "grant": grant.token,
            })

    def test_read_and_list_are_grant_free_but_project_bound(self):
        started = self._start_rpc()
        process_id = started["process_id"]
        deadline = time.monotonic() + 3
        read = self._invoke({
            "rpc": {
                "action": "read",
                "request_id": "rpc-read-1",
                "project_path": str(self.project),
                "process_id": process_id,
                "after_sequence": 0,
            }
        })
        while not read["lines"] and time.monotonic() < deadline:
            time.sleep(0.02)
            read = self._invoke({
                "rpc": {
                    "action": "read",
                    "request_id": "rpc-read-2",
                    "project_path": str(self.project),
                    "process_id": process_id,
                    "after_sequence": 0,
                }
            })
        self.assertTrue(read["ok"])
        self.assertIn("fake npm ready", [line["line"] for line in read["lines"]])

        listed = self._invoke({
            "rpc": {"action": "list", "request_id": "rpc-list-1", "project_path": str(self.project)}
        })
        self.assertTrue(listed["ok"])
        self.assertEqual([item["process_id"] for item in listed["processes"]], [process_id])

        other = self.root / "other"
        other.mkdir()
        (other / "package.json").write_text("{}")
        with self.assertRaises(PermissionError):
            self._invoke({
                "rpc": {
                    "action": "read",
                    "request_id": "rpc-read-other",
                    "project_path": str(other),
                    "process_id": process_id,
                    "after_sequence": 0,
                }
            })
        with self.assertRaises(PermissionError):
            self._invoke({"rpc": {"action": "list", "request_id": "rpc-list-other", "project_path": str(other)}})

    def test_stop_requires_exact_grant_for_process_and_project(self):
        started = self._start_rpc()
        process_id = started["process_id"]
        argv = ["nexbridge-process-stop", process_id]
        approval = self._approval("stop_process", argv, "rpc-stop-1")
        grant = self.authority.issue(approval)
        stopped = self._invoke({
            "rpc": {
                "action": "stop",
                "request_id": "rpc-stop-1",
                "project_path": str(self.project),
                "operation": "stop_process",
                "process_id": process_id,
                "argv": argv,
                "cwd": str(self.project),
            },
            "grant": grant.token,
        })
        self.assertTrue(stopped["ok"])
        self.assertEqual(stopped["status"], "stopped")

    def test_read_rejects_grant_and_unknown_fields(self):
        started = self._start_rpc()
        read_rpc = {
            "action": "read",
            "request_id": "rpc-read-strict",
            "project_path": str(self.project),
            "process_id": started["process_id"],
            "after_sequence": 0,
        }
        with self.assertRaises(ValueError):
            self._invoke({"rpc": read_rpc, "grant": "unexpected"})
        with self.assertRaises(ValueError):
            self._invoke({"rpc": {**read_rpc, "extra": True}})

    def test_rejects_invalid_cursor_and_process_id(self):
        for process_id, cursor in (("invalid", 0), ("a" * 24, -1), ("a" * 24, True)):
            with self.subTest(process_id=process_id, cursor=cursor), self.assertRaises(ValueError):
                self._invoke({
                    "rpc": {
                        "action": "read",
                        "request_id": "rpc-invalid-read",
                        "project_path": str(self.project),
                        "process_id": process_id,
                        "after_sequence": cursor,
                    }
                })


if __name__ == "__main__":
    unittest.main()
