from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from nexbridge_agent.approval_protocol import Ed25519GrantSigner, Ed25519GrantVerifier
from nexbridge_agent.broker_service import OwnerBrokerServer, request_process_rpc
from nexbridge_agent.executor_service import ExecutorUnixServer
from nexbridge_agent.project_store import ProjectStore
from nexbridge_agent.project_store_client import ProjectStoreClient
from nexbridge_agent.project_store_service import ProjectStoreUnixServer
from nexbridge_agent.unix_ipc import PeerCredentials, receive_json, send_json
from nexbridge_agent.workspace_executor_service import WorkspaceExecutorRequestHandler
from nexbridge_agent.workspace_package_controller import WorkspacePackageScriptController
from nexbridge_agent.workspace_process_table import WorkspaceProcessTable


class _AutoApprove:
    async def approve(self, *, project, operation, command, operator=None):
        return True

class _AutoReject:
    async def approve(self, *, project, operation, command, operator=None):
        return False


class _PeerBoundProjectStoreServer(ProjectStoreUnixServer):
    def __init__(self, *, peer_uid: int, **kwargs):
        super().__init__(**kwargs)
        self.test_peer_uid = peer_uid

    def _peer_credentials(self, connection):
        return PeerCredentials(pid=os.getpid(), uid=self.test_peer_uid, gid=os.getgid())


_TEST_WORKSPACE_EXEC = (
    "import os,sys\n"
    "from nexbridge_agent.landlock import apply_workspace_landlock\n"
    "parent_pid=int(sys.argv[1]); workspace_fd=int(sys.argv[2]); index=3; ready=False\n"
    "if sys.argv[index]=='--ready': ready=True; index+=1\n"
    "if sys.argv[index]!='--': raise SystemExit('test workspace launcher separator missing')\n"
    "argv=sys.argv[index+1:]\n"
    "fd=os.open(f'/proc/{parent_pid}/fd/{workspace_fd}',os.O_RDONLY|os.O_DIRECTORY)\n"
    "os.fchdir(fd); apply_workspace_landlock(fd); os.close(fd)\n"
    "if ready: os.write(1,b'NEXBRIDGE_TEST_WORKSPACE_FD_PINNED\\n')\n"
    "os.execvpe(argv[0],argv,os.environ)\n"
)


def _test_workspace_launcher_argv(workspace_fd, argv, *, process_id=None):
    return [
        sys.executable, "-c", _TEST_WORKSPACE_EXEC,
        str(os.getpid()), str(workspace_fd), "--", *argv,
    ]


_TEST_WORKSPACE_PROCESSES: dict[str, subprocess.Popen[bytes]] = {}


def _test_stop_workspace_scope(workspace_fd, *, process_id: str, grace_seconds: float = 3.0) -> None:
    process = _TEST_WORKSPACE_PROCESSES.get(process_id)
    if process is None or process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=max(0.0, grace_seconds))
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait(timeout=5)


_TEST_WORKSPACE_GIT_SCOPE_STOPS: list[tuple[int, int, str, float]] = []


def _test_stop_workspace_git_scope(
    workspace_fd: int, *, process_id: str, grace_seconds: float
) -> None:
    info = os.fstat(workspace_fd)
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", process_id):
        raise AssertionError("One-shot Git cleanup received an invalid scope identity.")
    if grace_seconds != 0:
        raise AssertionError("One-shot Git cleanup must verify an already-finished scope.")
    _TEST_WORKSPACE_GIT_SCOPE_STOPS.append(
        (info.st_dev, info.st_ino, process_id, grace_seconds)
    )


def _test_workspace_process_starter(*, workspace_fd, argv, environment, process_id: str):
    command = [
        sys.executable, "-c", _TEST_WORKSPACE_EXEC,
        str(os.getpid()), str(workspace_fd), "--ready", "--", *argv,
    ]
    process = subprocess.Popen(
        command,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        close_fds=True,
        start_new_session=True,
        bufsize=0,
    )
    if process.stdout is None or process.stdout.readline() != b"NEXBRIDGE_TEST_WORKSPACE_FD_PINNED\n":
        process.kill()
        process.wait()
        raise RuntimeError("Test workspace launcher did not pin its Project Store FD.")
    _TEST_WORKSPACE_PROCESSES[process_id] = process
    return process


class FullServiceGraphE2ETest(unittest.TestCase):
    def setUp(self):
        self.assertNotEqual(os.geteuid(), 0, "Full service graph E2E requires a non-root runner identity.")
        self._sandbox_verify_patch = patch(
            "nexbridge_agent.workspace_package_controller.verify_workspace_sandbox"
        )
        self._sandbox_verify_patch.start()
        self.addCleanup(self._sandbox_verify_patch.stop)
        self._workspace_git_launcher_patch = patch(
            "nexbridge_agent.workspace_package_controller.workspace_launcher_argv",
            side_effect=_test_workspace_launcher_argv,
        )
        self._workspace_git_launcher_patch.start()
        self.addCleanup(self._workspace_git_launcher_patch.stop)
        self._workspace_process_starter_patch = patch(
            "nexbridge_agent.workspace_process_table.start_workspace_process",
            side_effect=_test_workspace_process_starter,
        )
        self._workspace_process_starter_patch.start()
        self.addCleanup(self._workspace_process_starter_patch.stop)
        self._workspace_scope_stop_patch = patch(
            "nexbridge_agent.workspace_process_table.stop_workspace_scope",
            side_effect=_test_stop_workspace_scope,
        )
        self._workspace_scope_stop_patch.start()
        self.addCleanup(self._workspace_scope_stop_patch.stop)
        _TEST_WORKSPACE_GIT_SCOPE_STOPS.clear()
        self._workspace_git_scope_stop_patch = patch(
            "nexbridge_agent.workspace_package_controller.stop_workspace_scope",
            side_effect=_test_stop_workspace_git_scope,
        )
        self._workspace_git_scope_stop_patch.start()
        self.addCleanup(self._workspace_git_scope_stop_patch.stop)
        # The isolated Executor's Landlock policy deliberately permits system
        # runtimes under /usr, not GitHub's mutable /opt/hostedtoolcache. Use
        # the explicitly installed system runtime for this security-boundary
        # integration test; the application jobs continue to use setup-node.
        system_path = "/usr/bin:/bin"
        self.npm_path = shutil.which("npm", path=system_path)
        self.node_path = shutil.which("node", path=system_path)
        self.assertIsNotNone(self.npm_path, "System npm must be installed for the isolated Executor integration test.")
        self.assertIsNotNone(self.node_path, "System Node.js must be installed for the isolated Executor integration test.")
        self._previous_diagnostics = os.environ.get("NEXBRIDGE_E2E_DIAGNOSTICS")
        os.environ["NEXBRIDGE_E2E_DIAGNOSTICS"] = "1"
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.source = self.root / "source"
        self.store_root = self.root / "project-store"
        self.store_socket_root = self.root / "project-store-sockets"
        self.executor_socket_root = self.root / "executor-sockets"
        self.executor_state_dir = self.root / "executor-state"
        for directory in (self.source, self.store_root, self.store_socket_root, self.executor_socket_root):
            directory.mkdir(mode=0o700)
        self.source.chmod(0o2770)
        self.store_socket_root.chmod(0o710)
        self.executor_state_dir.mkdir(mode=0o700)
        project = self.source / "demo"
        project.mkdir(mode=0o700)
        (project / "package.json").write_text(
            json.dumps({"name": "nexbridge-e2e", "version": "1.0.0", "scripts": {
                "e2e": "node -e \"console.log('full-service-graph-e2e-ok')\""
            }}),
            encoding="utf-8",
        )
        subprocess.run(["git", "init", "--quiet", str(project)], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(project), "config", "user.name", "NexBridge E2E"], check=True)
        subprocess.run(["git", "-C", str(project), "config", "user.email", "e2e@example.test"], check=True)
        subprocess.run(["git", "-C", str(project), "add", "package.json"], check=True)
        subprocess.run(["git", "-C", str(project), "commit", "--quiet", "-m", "initial"], check=True)

        self.executor_uid = os.getuid()
        self.broker_uid = self.executor_uid + 10001
        self.agent_uid = self.executor_uid
        self.project_store = ProjectStore(source_root=self.source, store_root=self.store_root)
        self.broker_store_socket = self.store_socket_root / "broker.sock"
        self.executor_store_socket = self.store_socket_root / "executor.sock"
        self.broker_store_server = _PeerBoundProjectStoreServer(
            peer_uid=self.broker_uid,
            socket_path=self.broker_store_socket,
            store=self.project_store,
            allowed_projects={"demo", "other"},
            broker_uid=self.broker_uid,
            executor_uid=self.executor_uid,
            socket_gid=os.getgid(),
        )
        self.executor_store_server = _PeerBoundProjectStoreServer(
            peer_uid=self.executor_uid,
            socket_path=self.executor_store_socket,
            store=self.project_store,
            allowed_projects={"demo", "other"},
            broker_uid=self.broker_uid,
            executor_uid=self.executor_uid,
            socket_gid=os.getgid(),
        )
        self.project_store_client = ProjectStoreClient(
            socket_path=self.broker_store_socket,
            workspace_socket_path=self.executor_store_socket,
            expected_uid=os.getuid(),
        )

        private_key = Ed25519PrivateKey.generate()
        private_bytes = private_key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        public_bytes = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        instance_id = "full-service-graph-e2e-instance-0001"
        self.signer = Ed25519GrantSigner(private_bytes, instance_id)
        self.verifier = Ed25519GrantVerifier(public_bytes, instance_id)
        self.process_table = WorkspaceProcessTable(history_path=self.executor_state_dir / "workspace-processes.sqlite3")
        self.package_controller = WorkspacePackageScriptController(
            project_store_client=self.project_store_client,
            executor_uid=self.executor_uid,
            authority=self.verifier,
            process_table=self.process_table,
        )
        self.executor_socket = self.executor_socket_root / "executor.sock"
        self.executor_handler = WorkspaceExecutorRequestHandler(
            broker_uid=self.executor_uid,
            executor_uid=self.executor_uid,
            authority=self.verifier,
            package_controller=self.package_controller,
        )
        self.executor_server = ExecutorUnixServer(
            socket_path=self.executor_socket,
            handler=self.executor_handler,
        )
        self.broker_socket_name = f"@nexbridge-full-service-e2e-{os.getpid()}"
        self.broker_server = OwnerBrokerServer(
            socket_name=self.broker_socket_name,
            agent_uid=self.agent_uid,
            executor_socket_name=str(self.executor_socket),
            executor_uid=self.executor_uid,
            granted_root=self.source,
            granted_projects={"demo"},
            prompt=_AutoApprove(),
            authority=self.signer,
            project_store_client=self.project_store_client,
            state_dir=self.root / "broker-state",
        )
        self.threads = []
        self.extra_servers = []
        self.broker_thread = None
        self.executor_thread = None

    def tearDown(self):
        for server in (
            self.broker_server,
            self.executor_server,
            self.broker_store_server,
            self.executor_store_server,
            *self.extra_servers,
        ):
            try:
                server.stop()
            except Exception:
                pass
        for thread in self.threads:
            thread.join(timeout=5)
        self.process_table.shutdown()
        self.temporary.cleanup()
        if self._previous_diagnostics is None:
            os.environ.pop("NEXBRIDGE_E2E_DIAGNOSTICS", None)
        else:
            os.environ["NEXBRIDGE_E2E_DIAGNOSTICS"] = self._previous_diagnostics

    def _start(self, server, *, bind=False):
        if bind:
            server.bind()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.threads.append(thread)
        return thread

    def _start_graph(self):
        self._start(self.broker_store_server)
        self.assertTrue(self.broker_store_server.wait_until_ready(3))
        self._start(self.executor_store_server)
        self.assertTrue(self.executor_store_server.wait_until_ready(3))
        self.executor_thread = self._start(self.executor_server, bind=True)
        self.broker_thread = self._start(self.broker_server, bind=True)

    def test_e2e_008_git_status_and_mutation_use_an_approved_workspace_route(self):
        """TEST-ID: E2E-008"""
        project = self.source / "demo"
        (project / "package.json").write_text(
            json.dumps({"name": "nexbridge-e2e", "version": "1.0.0", "scripts": {
                "e2e": "node -e \"console.log('full-service-graph-e2e-ok')\"",
                "long": "node -e \"require('fs').writeFileSync('README.md','approved git mutation\\n'); setTimeout(() => console.log('long-process-finished'), 30000)\"",
            }}),
            encoding="utf-8",
        )
        self._start_graph()
        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="start",
            request_id="full-service-e2e-git-start-0001",
            project="demo",
            argv=[str(self.npm_path), "run", "long"],
            operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        process_id = started["process_id"]
        workspace = self.broker_server._workspace_by_process_id[process_id]
        workspace_path = self.store_root / "workspaces" / workspace.workspace_id
        deadline = time.monotonic() + 5
        while not (workspace_path / "README.md").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue((workspace_path / "README.md").is_file())

        from nexbridge_agent.broker_service import _abstract_address
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(10)
            connection.connect(_abstract_address(self.broker_socket_name))
            send_json(connection, {
                "action": "git_status",
                "request_id": "full-service-e2e-git-status-0001",
                "project": "demo",
                "process_id": process_id,
            })
            status_before = receive_json(connection)
        self.assertFalse(status_before.get("ok"), status_before)
        self.assertEqual(status_before.get("error"), "ValueError")
        self.assertEqual(_TEST_WORKSPACE_GIT_SCOPE_STOPS, [])

        git_path = shutil.which("git")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(10)
            connection.connect(_abstract_address(self.broker_socket_name))
            send_json(connection, {
                "action": "git_mutation",
                "request_id": "full-service-e2e-git-add-0001",
                "project": "demo",
                "process_id": process_id,
                "argv": [str(git_path), "add", "--", "README.md"],
                "operator_email": "e2e@example.test",
            })
            mutation = receive_json(connection)
        self.assertTrue(mutation.get("ok"), mutation)
        self.assertEqual(mutation.get("exit_code"), 0, mutation)

        self.assertEqual(len(_TEST_WORKSPACE_GIT_SCOPE_STOPS), 1)
        self.assertEqual(
            len({entry[2] for entry in _TEST_WORKSPACE_GIT_SCOPE_STOPS}), 1
        )
        expected_workspace_identity = (
            workspace_path.stat().st_dev,
            workspace_path.stat().st_ino,
        )
        self.assertTrue(all(
            entry[:2] == expected_workspace_identity and entry[3] == 0
            for entry in _TEST_WORKSPACE_GIT_SCOPE_STOPS
        ))

        stopped = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="stop",
            request_id="full-service-e2e-git-stop-0001",
            project="demo",
            process_id=process_id,
            operator_email="e2e@example.test",
        ))
        self.assertTrue(stopped.get("ok"), stopped)
        self.assertEqual(stopped.get("publication_status"), "not_published")
        self.assertTrue(workspace_path.is_dir())
        self.assertTrue((workspace_path / "README.md").is_file())
        self.assertFalse((project / "README.md").exists())

    def test_e2e_009_malformed_and_replayed_requests_fail_closed_across_services(self):
        """TEST-ID: E2E-009"""
        self._start_graph()
        request_id = "full-service-e2e-replay-0001"
        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="start",
            request_id=request_id,
            project="demo",
            argv=[str(self.npm_path), "run", "e2e"],
            operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        replay = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="read",
            request_id=request_id,
            project="demo",
            process_id=started["process_id"],
            after_sequence=0,
        ))
        self.assertFalse(replay.get("ok"), replay)
        from nexbridge_agent.broker_service import _abstract_address
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(5)
            connection.connect(_abstract_address(self.broker_socket_name))
            send_json(connection, {
                "action": "read",
                "request_id": "full-service-e2e-malformed-0001",
                "project": "demo",
                "process_id": started["process_id"],
                "after_sequence": 0,
                "project_path": "/tmp/forbidden-source-path",
            })
            malformed = receive_json(connection)
        self.assertFalse(malformed.get("ok"), malformed)

        invalid_requests = [
            {
                "action": "read",
                "request_id": "full-service-e2e-extra-field-0001",
                "project": "demo",
                "process_id": started["process_id"],
                "after_sequence": 0,
                "unexpected": True,
            },
            {
                "action": "read",
                "request_id": "full-service-e2e-mistyped-cursor-0001",
                "project": "demo",
                "process_id": started["process_id"],
                "after_sequence": "zero",
            },
            {
                "action": "read",
                "request_id": "full-service-e2e-missing-project-0001",
                "process_id": started["process_id"],
                "after_sequence": 0,
            },
        ]
        from nexbridge_agent.broker_service import _abstract_address
        for invalid in invalid_requests:
            with self.subTest(invalid=invalid):
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                    connection.settimeout(5)
                    connection.connect(_abstract_address(self.broker_socket_name))
                    send_json(connection, invalid)
                    rejected = receive_json(connection)
                self.assertFalse(rejected.get("ok"), rejected)

    def test_e2e_010_executor_restart_recovers_active_process_history_without_duplicate_execution(self):
        """TEST-ID: E2E-010"""
        (self.source / "demo" / "package.json").write_text(
            json.dumps({"name": "nexbridge-e2e", "version": "1.0.0", "scripts": {
                "long": "node -e \"require('fs').appendFileSync('execution-count','x'); setTimeout(() => console.log('long-process-finished'), 30000)\""
            }}),
            encoding="utf-8",
        )
        self._start_graph()
        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="start",
            request_id="full-service-e2e-crash-start-0001",
            project="demo",
            argv=[str(self.npm_path), "run", "long"],
            operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        process_id = started["process_id"]
        workspace = self.broker_server._workspace_by_process_id[process_id]
        workspace_path = self.store_root / "workspaces" / workspace.workspace_id
        marker_deadline = time.monotonic() + 5
        while time.monotonic() < marker_deadline and not (workspace_path / "execution-count").exists():
            time.sleep(0.02)
        self.assertTrue((workspace_path / "execution-count").is_file(), "Package script did not reach the bound workspace.")
        self.executor_server.stop()
        self.executor_thread.join(timeout=5)
        replacement_table = WorkspaceProcessTable(history_path=self.executor_state_dir / "workspace-processes.sqlite3")
        replacement_controller = WorkspacePackageScriptController(
            project_store_client=self.project_store_client,
            executor_uid=self.executor_uid,
            authority=self.verifier,
            process_table=replacement_table,
        )
        replacement_handler = WorkspaceExecutorRequestHandler(
            broker_uid=self.executor_uid,
            executor_uid=self.executor_uid,
            authority=self.verifier,
            package_controller=replacement_controller,
        )
        replacement_server = ExecutorUnixServer(
            socket_path=self.executor_socket,
            handler=replacement_handler,
        )
        self.executor_server = replacement_server
        self.process_table = replacement_table
        self.executor_thread = self._start(replacement_server, bind=True)
        recovered = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="read",
            request_id="full-service-e2e-crash-read-0001",
            project="demo",
            process_id=process_id,
            after_sequence=0,
        ))
        self.assertTrue(recovered.get("ok"), recovered)
        self.assertEqual(recovered.get("status"), "interrupted")
        self.assertEqual(recovered.get("publication_status"), "pending")
        workspace_id = self.broker_server._workspace_by_process_id[process_id].workspace_id
        workspace_path = self.store_root / "workspaces" / workspace_id
        self.assertTrue(workspace_path.is_dir())
        self.assertEqual((workspace_path / "execution-count").read_text(encoding="utf-8"), "x")
        recovered_processes = replacement_controller.list_processes(
            workspace=self.broker_server._workspace_by_process_id[process_id]
        )
        self.assertEqual([item["process_id"] for item in recovered_processes], [process_id])
    def test_e2e_007_two_device_brokers_isolate_concurrent_requests_and_reconnects(self):
        """TEST-ID: E2E-007"""
        other_project = self.source / "other"
        other_project.mkdir(mode=0o700)
        (other_project / "package.json").write_text(
            json.dumps({"name": "nexbridge-other", "version": "1.0.0", "scripts": {
                "e2e": "node -e \"console.log('other-device-ok')\""
            }}),
            encoding="utf-8",
        )
        self._start_graph()
        other_name = f"@nexbridge-full-service-e2e-other-{os.getpid()}"
        other_state = self.root / "other-broker-state"
        other_broker = OwnerBrokerServer(
            socket_name=other_name,
            agent_uid=self.agent_uid,
            executor_socket_name=str(self.executor_socket),
            executor_uid=self.executor_uid,
            granted_root=self.source,
            granted_projects={"other"},
            prompt=_AutoApprove(),
            authority=self.signer,
            project_store_client=self.project_store_client,
            state_dir=other_state,
        )
        self.extra_servers.append(other_broker)
        other_thread = self._start(other_broker, bind=True)

        async def start_both_devices():
            return await asyncio.gather(
                request_process_rpc(
                    socket_name=self.broker_socket_name,
                    broker_uid=os.getuid(),
                    action="start",
                    request_id="full-service-e2e-device-a-0001",
                    project="demo",
                    argv=[str(self.npm_path), "run", "e2e"],
                    operator_email="device-a@example.test",
                ),
                request_process_rpc(
                    socket_name=other_name,
                    broker_uid=os.getuid(),
                    action="start",
                    request_id="full-service-e2e-device-b-0001",
                    project="other",
                    argv=[str(self.npm_path), "run", "e2e"],
                    operator_email="device-b@example.test",
                ),
            )

        first, second = asyncio.run(start_both_devices())
        self.assertTrue(first.get("ok"), first)
        self.assertTrue(second.get("ok"), second)

        other_broker.stop()
        other_thread.join(timeout=5)
        self.assertFalse(other_thread.is_alive(), "Second-device Broker did not stop for reconnect.")
        replacement = OwnerBrokerServer(
            socket_name=other_name,
            agent_uid=self.agent_uid,
            executor_socket_name=str(self.executor_socket),
            executor_uid=self.executor_uid,
            granted_root=self.source,
            granted_projects={"other"},
            prompt=_AutoApprove(),
            authority=self.signer,
            project_store_client=self.project_store_client,
            state_dir=other_state,
        )
        self.extra_servers.append(replacement)
        self._start(replacement, bind=True)
        restored = asyncio.run(request_process_rpc(
            socket_name=other_name,
            broker_uid=os.getuid(),
            action="read",
            request_id="full-service-e2e-device-b-reconnect-read-0001",
            project="other",
            process_id=second["process_id"],
            after_sequence=0,
        ))
        self.assertTrue(restored.get("ok"), restored)
        self.assertEqual(restored.get("process_id"), second["process_id"])

        denied = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="read",
            request_id="full-service-e2e-cross-device-0001",
            project="demo",
            process_id=second["process_id"],
            after_sequence=0,
        ))
        self.assertFalse(denied.get("ok"), denied)

    def test_e2e_006_broker_reconnect_restores_process_status_without_duplicate_start(self):
        """TEST-ID: E2E-006"""
        self._start_graph()
        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="start",
            request_id="full-service-e2e-reconnect-start-0001",
            project="demo",
            argv=[str(self.npm_path), "run", "e2e"],
            operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        process_id = started["process_id"]
        self.broker_server.stop()
        self.broker_thread.join(timeout=5)
        self.broker_server = OwnerBrokerServer(
            socket_name=self.broker_socket_name,
            agent_uid=self.agent_uid,
            executor_socket_name=str(self.executor_socket),
            executor_uid=self.executor_uid,
            granted_root=self.source,
            granted_projects={"demo"},
            prompt=_AutoApprove(),
            authority=self.signer,
            project_store_client=self.project_store_client,
            state_dir=self.root / "broker-state",
        )
        self.broker_thread = self._start(self.broker_server, bind=True)
        deadline = time.monotonic() + 10
        observed = None
        while time.monotonic() < deadline:
            observed = asyncio.run(request_process_rpc(
                socket_name=self.broker_socket_name,
                broker_uid=os.getuid(),
                action="read",
                request_id=f"full-service-e2e-reconnect-read-{int(time.monotonic() * 1000)}",
                project="demo",
                process_id=process_id,
                after_sequence=0,
            ))
            self.assertTrue(observed.get("ok"), observed)
            if observed.get("status") != "running":
                break
            time.sleep(0.05)
        self.assertIsInstance(observed, dict)
        self.assertEqual(observed.get("process_id"), process_id)
        self.assertEqual(observed.get("status"), "completed", observed)
        restored_list = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="list",
            request_id="full-service-e2e-reconnect-list-0001",
            project="demo",
        ))
        self.assertTrue(restored_list.get("ok"), restored_list)
        self.assertEqual([item["process_id"] for item in restored_list.get("processes", [])], [process_id])

    def test_e2e_005_stop_targets_the_exact_process_and_returns_final_output(self):
        """TEST-ID: E2E-005"""
        (self.source / "demo" / "package.json").write_text(
            json.dumps({"name": "nexbridge-e2e", "version": "1.0.0", "scripts": {
                "long": "node -e \"require('fs').writeFileSync('stopped-marker','retained'); setTimeout(() => console.log('long-process-finished'), 30000)\""
            }}),
            encoding="utf-8",
        )
        self._start_graph()
        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="start",
            request_id="full-service-e2e-stop-start-0001",
            project="demo",
            argv=[str(self.npm_path), "run", "long"],
            operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        process_id = started["process_id"]
        workspace = self.broker_server._workspace_by_process_id[process_id]
        workspace_path = self.store_root / "workspaces" / workspace.workspace_id
        marker_deadline = time.monotonic() + 5
        while time.monotonic() < marker_deadline and not (workspace_path / "stopped-marker").exists():
            time.sleep(0.02)
        self.assertTrue((workspace_path / "stopped-marker").is_file())
        stopped = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="stop",
            request_id="full-service-e2e-stop-0001",
            project="demo",
            process_id=process_id,
            operator_email="e2e@example.test",
        ))
        self.assertTrue(stopped.get("ok"), stopped)
        self.assertEqual(stopped.get("status"), "stopped")
        self.assertEqual(stopped.get("publication_status"), "not_published")
        self.assertTrue(workspace_path.is_dir())
        self.assertFalse((self.source / "demo" / "stopped-marker").exists())
        final = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="read",
            request_id="full-service-e2e-stop-read-0001",
            project="demo",
            process_id=process_id,
            after_sequence=0,
        ))
        self.assertEqual(final.get("status"), "stopped")

    def test_failed_process_read_does_not_publish_and_retains_workspace(self):
        (self.source / "demo" / "package.json").write_text(
            json.dumps({"name": "nexbridge-e2e", "version": "1.0.0", "scripts": {
                "fail": "node -e \"require('fs').writeFileSync('failed-marker','retained'); process.exit(7)\""
            }}), encoding="utf-8",
        )
        self._start_graph()
        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name, broker_uid=os.getuid(), action="start",
            request_id="full-service-e2e-failed-start-001", project="demo",
            argv=[str(self.npm_path), "run", "fail"], operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        process_id = started["process_id"]
        workspace = self.broker_server._workspace_by_process_id[process_id]
        workspace_path = self.store_root / "workspaces" / workspace.workspace_id
        deadline = time.monotonic() + 20
        item = None
        while time.monotonic() < deadline:
            listed = asyncio.run(request_process_rpc(
                socket_name=self.broker_socket_name, broker_uid=os.getuid(), action="list",
                request_id=f"full-service-e2e-failed-list-{int(time.monotonic() * 1000)}", project="demo",
            ))
            item = next((entry for entry in listed.get("processes", []) if entry.get("process_id") == process_id), None)
            if item is not None and item.get("status") == "failed":
                break
            time.sleep(0.05)
        self.assertIsNotNone(item)
        self.assertEqual(item.get("status"), "failed")
        result = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name, broker_uid=os.getuid(), action="read",
            request_id="full-service-e2e-failed-read-001", project="demo",
            process_id=process_id, after_sequence=0,
        ))
        self.assertEqual(result.get("publication_status"), "not_published")
        self.assertTrue(result.get("workspace_retained"))
        self.assertTrue((workspace_path / "failed-marker").is_file())
        self.assertFalse((self.source / "demo" / "failed-marker").exists())
        self.assertEqual(list(self.project_store.transactions_root.glob("*.json")), [])

    def test_source_change_after_snapshot_rejects_read_publication(self):
        (self.source / "demo" / "package.json").write_text(
            json.dumps({"name": "nexbridge-e2e", "version": "1.0.0", "scripts": {
                "write": "node -e \"require('fs').writeFileSync('workspace-marker','workspace')\""
            }}), encoding="utf-8",
        )
        self._start_graph()
        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name, broker_uid=os.getuid(), action="start",
            request_id="full-service-e2e-stale-start-001", project="demo",
            argv=[str(self.npm_path), "run", "write"], operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        process_id = started["process_id"]
        workspace = self.broker_server._workspace_by_process_id[process_id]
        workspace_path = self.store_root / "workspaces" / workspace.workspace_id
        (self.source / "demo" / "README.md").write_text("owner-changed-after-snapshot\\n", encoding="utf-8")
        deadline = time.monotonic() + 20
        item = None
        while time.monotonic() < deadline:
            listed = asyncio.run(request_process_rpc(
                socket_name=self.broker_socket_name, broker_uid=os.getuid(), action="list",
                request_id=f"full-service-e2e-stale-list-{int(time.monotonic() * 1000)}", project="demo",
            ))
            item = next((entry for entry in listed.get("processes", []) if entry.get("process_id") == process_id), None)
            if item is not None and item.get("status") != "running":
                break
            time.sleep(0.05)
        self.assertIsNotNone(item)
        self.assertEqual(item.get("status"), "completed")
        result = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name, broker_uid=os.getuid(), action="read",
            request_id="full-service-e2e-stale-read-001", project="demo",
            process_id=process_id, after_sequence=0,
        ))
        self.assertEqual(result.get("publication_status"), "conflict")
        self.assertEqual((self.source / "demo" / "README.md").read_text(encoding="utf-8"), "owner-changed-after-snapshot\\n")
        self.assertTrue((workspace_path / "workspace-marker").is_file())
        self.assertFalse((self.source / "demo" / "workspace-marker").exists())

    def test_auth_008_agent_never_receives_signing_key_or_raw_grant(self):
        """TEST-ID: AUTH-008"""
        self._start_graph()
        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="start",
            request_id="full-service-e2e-auth-008-0001",
            project="demo",
            argv=[str(self.npm_path), "run", "e2e"],
            operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        self.assertNotIn("grant", started)
        self.assertNotIn("signing_key", started)
        self.assertNotIn("private_key", started)
        self.assertNotIn("authority", started)
        self.assertIsInstance(started.get("process_id"), str)

    def test_e2e_004_approval_denial_prevents_executor_launch_and_aborts_workspace(self):
        """TEST-ID: E2E-004"""
        self.broker_server.broker.prompt = _AutoReject()
        self._start_graph()
        result = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="start",
            request_id="full-service-e2e-denied-0001",
            project="demo",
            argv=[str(self.npm_path), "run", "e2e"],
            operator_email="e2e@example.test",
        ))
        self.assertFalse(result.get("ok"), result)
        self.assertNotIn("process_id", result)
        self.assertEqual(list(self.project_store.workspace_records_root.glob("*.json")), [])

    def test_e2e_003_approved_package_script_runs_through_real_service_graph(self):
        """TEST-ID: E2E-003"""
        self._start_graph()

        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="start",
            request_id="full-service-e2e-start-0001",
            project="demo",
            argv=[str(self.npm_path), "run", "e2e"],
            operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        self.assertNotIn("grant", started)
        process_id = started.get("process_id")
        self.assertIsInstance(process_id, str)

        deadline = time.monotonic() + 20
        listed = None
        item = None
        while time.monotonic() < deadline:
            listed = asyncio.run(request_process_rpc(
                socket_name=self.broker_socket_name, broker_uid=os.getuid(), action="list",
                request_id=f"full-service-e2e-list-{int(time.monotonic() * 1000)}", project="demo",
            ))
            item = next((entry for entry in listed.get("processes", []) if entry.get("process_id") == process_id), None)
            if item is not None and item.get("status") != "running":
                break
            time.sleep(0.05)
        self.assertIsInstance(listed, dict)
        self.assertEqual(item.get("status"), "completed", item)

        def read_completed(index):
            return asyncio.run(request_process_rpc(
                socket_name=self.broker_socket_name, broker_uid=os.getuid(), action="read",
                request_id=f"full-service-e2e-concurrent-read-{index:02d}", project="demo",
                process_id=process_id, after_sequence=0,
            ))
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            observed_results = list(pool.map(read_completed, range(2)))
        for observed in observed_results:
            self.assertEqual(observed.get("status"), "completed", observed)
            self.assertIn(observed.get("publication_status"), {"published", "committed"}, observed)
            output = "\\n".join(entry["line"] for entry in observed.get("lines", []))
            self.assertIn("full-service-graph-e2e-ok", output)
            self.assertEqual(observed.get("exit_code"), 0)
        self.assertEqual(len(list(self.project_store.transactions_root.glob("*.json"))), 1)
        workspace = self.broker_server._workspace_by_process_id[process_id]
        self.assertTrue((self.store_root / "workspaces" / workspace.workspace_id).is_dir())


    def test_run_004_executor_consumes_project_store_descriptor_in_active_runtime(self):
        """TEST-ID: RUN-004"""
        project = self.source / "demo"
        (project / "package.json").write_text(
            json.dumps({"name": "nexbridge-e2e", "version": "1.0.0", "scripts": {
                "fd-check": "node -e 'const fs=require(`fs`); const p=fs.readFileSync(`package.json`,`utf8`); if(!p.includes(`nexbridge-e2e`)) process.exit(31); fs.writeFileSync(`fd-marker`,`executor-consumed-bound-fd`); console.log(`executor-fd-consumed-ok`)' "
            }}),
            encoding="utf-8",
        )
        self._start_graph()
        started = asyncio.run(request_process_rpc(
            socket_name=self.broker_socket_name,
            broker_uid=os.getuid(),
            action="start",
            request_id="full-service-e2e-fd-start-0001",
            project="demo",
            argv=[str(self.npm_path), "run", "fd-check"],
            operator_email="e2e@example.test",
        ))
        self.assertTrue(started.get("ok"), started)
        process_id = started["process_id"]
        deadline = time.monotonic() + 20
        observed = None
        while time.monotonic() < deadline:
            observed = asyncio.run(request_process_rpc(
                socket_name=self.broker_socket_name,
                broker_uid=os.getuid(),
                action="read",
                request_id=f"full-service-e2e-fd-read-{int(time.monotonic() * 1000)}",
                project="demo",
                process_id=process_id,
                after_sequence=0,
            ))
            if observed.get("status") != "running":
                break
            time.sleep(0.05)
        self.assertIsInstance(observed, dict)
        self.assertEqual(observed.get("status"), "completed", observed)
        self.assertEqual(observed.get("exit_code"), 0)
        output = "\\n".join(item["line"] for item in observed.get("lines", []))
        self.assertIn("executor-fd-consumed-ok", output)
        workspace = self.broker_server._workspace_by_process_id[process_id]
        workspace_marker = self.store_root / "workspaces" / workspace.workspace_id / "fd-marker"
        self.assertEqual(workspace_marker.read_text(encoding="utf-8"), "executor-consumed-bound-fd")
        self.assertEqual((project / "fd-marker").read_text(encoding="utf-8"), "executor-consumed-bound-fd")


if __name__ == "__main__":
    unittest.main()
