#!/usr/bin/env python3
"""Unprivileged worker for the controlled NexBridge Ubuntu host acceptance fixture.

This file is always launched as the specific service identity under test. The
root-owned host controller creates the fixture and never executes this module
with UID 0.
"""
from __future__ import annotations

import argparse
import array
import asyncio
import ctypes
import errno
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path


def _fixture_command_builder(argv, _project, _environment):
    """Unconfined launcher for non-sandbox protocol/process fixtures only."""
    return argv


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def fixture_path(root: Path, name: str) -> Path:
    path = root / name
    require(path.exists() or path.is_symlink(), f"fixture path missing: {name}")
    return path


def report(*assertions: str) -> None:
    print(json.dumps({"assertions": list(assertions), "uid": os.getuid(), "gid": os.getgid()}, sort_keys=True))


def access_agent(root: Path) -> None:
    source = fixture_path(root, "source")
    store = fixture_path(root, "store-private")
    key = fixture_path(root, "approval-key")
    socket_path = fixture_path(root, "executor.sock")
    denied = []

    try:
        os.open(source / "secret.txt", os.O_RDONLY)
    except PermissionError:
        denied.append("source-read-denied")
    else:
        raise AssertionError("Agent unexpectedly read the source project.")

    try:
        os.listdir(store)
    except PermissionError:
        denied.append("project-store-internals-denied")
    else:
        raise AssertionError("Agent unexpectedly listed Project Store internals.")

    try:
        os.open(key, os.O_RDONLY)
    except PermissionError:
        denied.append("broker-signing-key-denied")
    else:
        raise AssertionError("Agent unexpectedly read Broker signing material.")

    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            connection.connect(str(socket_path))
        except PermissionError:
            denied.append("executor-socket-denied")
        else:
            raise AssertionError("Agent unexpectedly connected to Executor IPC.")
    finally:
        connection.close()

    require(len(denied) == 4, "Not all Agent access boundaries were denied.")
    report(*denied)


def approved_ipc(root: Path) -> None:
    approved_socket = fixture_path(root, "executor.sock")
    unapproved_socket = fixture_path(root, "unapproved.sock")

    approved = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        approved.connect(str(approved_socket))
    finally:
        approved.close()

    denied = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        try:
            denied.connect(str(unapproved_socket))
        except PermissionError:
            pass
        else:
            raise AssertionError("Executor unexpectedly connected to an unapproved IPC endpoint.")
    finally:
        denied.close()
    report("approved-executor-ipc-allowed", "unapproved-ipc-denied")


def access_executor(root: Path) -> None:
    source = fixture_path(root, "source")
    sibling = fixture_path(root, "sibling-workspace")
    key = fixture_path(root, "approval-key")
    workspace = fixture_path(root, "executor-workspace")
    socket_path = fixture_path(root, "executor.sock")
    denied = []

    try:
        os.open(source / "secret.txt", os.O_RDONLY)
    except PermissionError:
        denied.append("source-read-denied")
    else:
        raise AssertionError("Executor unexpectedly read the mutable source project.")

    try:
        os.open(source / "secret.txt", os.O_WRONLY | os.O_APPEND)
    except PermissionError:
        denied.append("source-write-denied")
    else:
        raise AssertionError("Executor unexpectedly wrote the mutable source project.")

    try:
        os.open(sibling / "private.txt", os.O_RDONLY)
    except PermissionError:
        denied.append("sibling-workspace-access-denied")
    else:
        raise AssertionError("Executor unexpectedly accessed a sibling workspace.")

    try:
        os.open(key, os.O_RDONLY)
    except PermissionError:
        denied.append("broker-signing-key-denied")
    else:
        raise AssertionError("Executor unexpectedly read Broker signing material.")

    probe = workspace / "executor-write-probe"
    probe.write_text("workspace-write-ok", encoding="utf-8")
    require(probe.read_text(encoding="utf-8") == "workspace-write-ok", "Executor workspace read/write failed.")

    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.connect(str(socket_path))
    finally:
        connection.close()

    require(len(denied) == 4, "Not all Executor source/sibling/key boundaries were denied.")
    report(*denied, "authorized-executor-ipc-connect", "workspace-read-write")


def fd_server(root: Path) -> None:
    socket_path = root / "fd-transfer-dir" / "fd-transfer.sock"
    workspace = fixture_path(root, "fd-transfer-workspace")
    expected_executor_uid = int(os.environ["NEXBRIDGE_EXPECTED_EXECUTOR_UID"])
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(socket_path))
        os.chmod(socket_path, 0o600)
        server.listen(1)
        connection, _ = server.accept()
        with connection:
            peer = _peer_uid(connection)
            require(peer == expected_executor_uid, f"SCM_RIGHTS peer UID mismatch: {peer}")
            descriptor = os.open(workspace, os.O_RDONLY | os.O_DIRECTORY)
            try:
                payload = array.array("i", [descriptor])
                sent = connection.sendmsg([b"nexbridge-workspace-fd"], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, payload)])
                require(sent > 0, "SCM_RIGHTS descriptor transfer sent no payload.")
            finally:
                os.close(descriptor)
    finally:
        server.close()
        try:
            socket_path.unlink()
        except FileNotFoundError:
            pass
    report("executor-peer-uid-verified", "workspace-directory-fd-transferred-with-scm-rights")


def _peer_uid(connection: socket.socket) -> int:
    raw = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    return int.from_bytes(raw[4:8], byteorder=sys.byteorder, signed=False)


def fd_client(root: Path) -> None:
    socket_path = root / "fd-transfer-dir" / "fd-transfer.sock"
    expected_store_uid = int(os.environ["NEXBRIDGE_EXPECTED_PROJECT_STORE_UID"])
    expected_workspace = str(root / "fd-transfer-workspace")
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    descriptor = -1
    try:
        connection.connect(str(socket_path))
        peer = _peer_uid(connection)
        require(peer == expected_store_uid, f"Project Store peer UID mismatch: {peer}")
        message, ancillary, flags, _address = connection.recvmsg(256, socket.CMSG_SPACE(array.array("i").itemsize * 2))
        require(not (flags & socket.MSG_CTRUNC), "SCM_RIGHTS ancillary data was truncated.")
        require(message == b"nexbridge-workspace-fd", "Unexpected SCM_RIGHTS response payload.")
        received_fds = []
        for level, kind, data in ancillary:
            if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                received = array.array("i")
                received.frombytes(data[: received.itemsize * 2])
                received_fds.extend(received)
        require(len(received_fds) == 1, "Executor must receive exactly one authorized workspace descriptor.")
        descriptor = received_fds[0]
        info = os.fstat(descriptor)
        require(stat.S_ISDIR(info.st_mode), "Transferred workspace descriptor is not a directory.")
        require(os.path.realpath(f"/proc/self/fd/{descriptor}") == expected_workspace, "Transferred descriptor does not identify the authorized workspace.")
        marker = os.open("workspace-marker.txt", os.O_RDONLY, dir_fd=descriptor)
        try:
            value = os.read(marker, 128).decode("utf-8")
        finally:
            os.close(marker)
        require(value == "workspace-fd-transfer-ok", "Transferred workspace descriptor did not expose the expected file.")
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        connection.close()
    report("executor-peer-uid-verified", "exactly-one-authorized-workspace-directory-fd-accepted", "workspace-directory-fd-transferred-with-scm-rights")


def source_fd(root: Path) -> None:
    from nexbridge_agent.approval_protocol import ApprovalRequest, HMACGrantAuthority
    from nexbridge_agent.executor_service import ExecutorRequestHandler
    from nexbridge_agent.unix_ipc import receive_json, send_json

    source_root = str(fixture_path(root, "source"))
    source_file = str(fixture_path(root, "source") / "secret.txt")
    source_targets = {source_root, source_file}

    def source_descriptors():
        matches = []
        for descriptor in os.listdir("/proc/self/fd"):
            try:
                target = os.path.realpath(f"/proc/self/fd/{descriptor}")
            except OSError:
                continue
            if target in source_targets:
                matches.append(target)
        return matches

    require(not source_descriptors(), "Executor retained a source-root or source-file descriptor.")

    granted_root = fixture_path(root, "descriptor-grants")
    project = granted_root / "workspace"
    child_code = (
        "import json,os,sys\n"
        "targets={os.path.abspath(sys.argv[1]),os.path.abspath(sys.argv[2])}\n"
        "leaks=[]\n"
        "for fd in os.listdir('/proc/self/fd'):\n"
        "    try:\n"
        "        target=os.path.realpath('/proc/self/fd/'+fd)\n"
        "        if target in targets: leaks.append(target)\n"
        "    except OSError: pass\n"
        "print('source_descriptor_leaks='+json.dumps(leaks))\n"
        "sys.exit(1 if leaks else 0)"
    )
    argv = ["/usr/bin/python3", "-c", child_code, source_root, source_file]
    request = ApprovalRequest.create(
        request_id="host-fd-boundary-0001",
        project_path=project,
        granted_root=granted_root,
        operation="command_console",
        argv=argv,
        working_directory=project,
    )
    authority = HMACGrantAuthority(b"h" * 32, "host-fd-boundary")
    grant = authority.issue(request)
    handler = ExecutorRequestHandler(granted_root=granted_root, broker_uid=os.getuid(), authority=authority, command_builder=_fixture_command_builder)
    client, server = socket.socketpair()
    try:
        send_json(client, {
            "request": {
                "request_id": request.request_id,
                "project_path": request.project_path,
                "operation": request.operation,
                "argv": argv,
                "cwd": request.project_path,
            },
            "grant": grant.token,
        })
        result = handler.handle(server)
    finally:
        client.close()
        server.close()
    require(result.get("ok") is True, f"Executor child descriptor-boundary command failed: {result}")
    require(not source_descriptors(), "Executor retained a source-root or source-file descriptor after request handling.")
    require("source_descriptor_leaks=[]" in result.get("output", ""), "Executor child retained a source-root or source-file descriptor.")
    report(
        "source-root-and-file-fds-absent-from-executor",
        "actual-executor-request-handler-child",
        "source-root-and-file-fds-absent-from-child",
    )


def landlock(root: Path) -> None:
    source = fixture_path(root, "landlock-source")
    workspace = fixture_path(root, "landlock-workspace")
    source_file = source / "secret.txt"
    workspace_file = workspace / "allowed.txt"
    require(source_file.read_text(encoding="utf-8") == "landlock-source-secret", "Landlock source fixture is not readable before restriction.")

    class RulesetAttr(ctypes.Structure):
        _fields_ = [("handled_access_fs", ctypes.c_uint64)]

    class PathBeneathAttr(ctypes.Structure):
        _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int)]

    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    abi = libc.syscall(444, ctypes.c_void_p(0), ctypes.c_size_t(0), ctypes.c_uint(1))
    if abi < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), "landlock_query_abi")
    require(abi >= 8, f"Target kernel Landlock ABI {abi} is below the required ABI 8.")

    handled = (1 << 16) - 1
    attr = RulesetAttr(handled)
    ruleset_fd = libc.syscall(444, ctypes.byref(attr), ctypes.sizeof(attr), 0)
    if ruleset_fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), "landlock_create_ruleset")
    workspace_fd = os.open(workspace, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY)
    try:
        rule = PathBeneathAttr(handled, workspace_fd)
        added = libc.syscall(445, ruleset_fd, 1, ctypes.byref(rule), 0)
        if added < 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), "landlock_add_rule")
        if libc.prctl(38, 1, 0, 0, 0) != 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), "PR_SET_NO_NEW_PRIVS")
        restricted = libc.syscall(446, ruleset_fd, 0)
        if restricted < 0:
            error = ctypes.get_errno()
            raise OSError(error, os.strerror(error), "landlock_restrict_self")
    finally:
        os.close(workspace_fd)
        os.close(ruleset_fd)

    read_fd, write_fd = os.pipe()
    child_pid = os.fork()
    if child_pid == 0:
        os.close(read_fd)
        try:
            try:
                os.open(source_file, os.O_RDONLY)
                source_result = "allowed"
            except PermissionError:
                source_result = "denied"
            descriptor = os.open(workspace_file, os.O_WRONLY | os.O_TRUNC)
            try:
                os.write(descriptor, b"landlock-child-workspace-write-ok")
            finally:
                os.close(descriptor)
            payload = json.dumps({
                "source_read": source_result,
                "workspace_write": "allowed",
                "landlock_abi": int(abi),
            }).encode("utf-8")
            os.write(write_fd, payload)
            os._exit(0)
        except BaseException as exc:
            payload = json.dumps({"error_type": type(exc).__name__}).encode("utf-8")
            try:
                os.write(write_fd, payload)
            finally:
                os._exit(1)

    os.close(write_fd)
    chunks = []
    while True:
        chunk = os.read(read_fd, 4096)
        if not chunk:
            break
        chunks.append(chunk)
    os.close(read_fd)
    _waited_pid, child_status = os.waitpid(child_pid, 0)
    require(os.WIFEXITED(child_status) and os.WEXITSTATUS(child_status) == 0, "Landlock-restricted child failed before completing its assertions.")
    child_result = json.loads(b"".join(chunks).decode("utf-8"))
    require(child_result.get("source_read") == "denied", "Landlock child unexpectedly read the source file.")
    require(child_result.get("workspace_write") == "allowed", "Landlock child could not write to its authorized workspace.")
    require(child_result.get("landlock_abi") == int(abi), "Landlock child did not report the active kernel ABI.")
    require(workspace_file.read_text(encoding="utf-8") == "landlock-child-workspace-write-ok", "Landlock child workspace write was not persisted.")
    report(
        "landlock-ruleset-applied-before-child-launch",
        "child-inherited-landlock-restrictions",
        "child-source-read-denied-by-kernel",
        "child-authorized-workspace-write-allowed",
        f"landlock-abi={int(abi)}",
    )


def _project_store(root: Path):
    from nexbridge_agent.project_store import ProjectStore

    workspace_gid = int(os.environ["NEXBRIDGE_WORKSPACE_GID"])
    project_write_gid = int(os.environ["NEXBRIDGE_PROJECT_WRITE_GID"])
    return ProjectStore(
        source_root=fixture_path(root, "project-store-source"),
        store_root=fixture_path(root, "project-store-store"),
        workspace_gid=workspace_gid,
        project_write_gid=project_write_gid,
    )


def project_store_links(root: Path) -> None:
    source = fixture_path(root, "project-store-source") / "fixture"
    external = fixture_path(root, "project-store-external.txt")
    store = _project_store(root)
    symlink = source / "unsafe-link"
    symlink.symlink_to(external)
    from nexbridge_agent.project_store import ProjectStoreError
    try:
        try:
            store.create_snapshot("fixture")
        except ProjectStoreError as exc:
            require("rejects symlinks" in str(exc), f"Symlink rejection used an unexpected guard: {exc}")
        else:
            raise AssertionError("Project Store accepted a symlink entry.")
    finally:
        symlink.unlink(missing_ok=True)

    hardlink = source / "unsafe-hardlink"
    os.link(source / "package.json", hardlink)
    try:
        try:
            store.create_snapshot("fixture")
        except ProjectStoreError as exc:
            require("linked" in str(exc), f"Hardlink rejection used an unexpected guard: {exc}")
        else:
            raise AssertionError("Project Store accepted a hard-linked file.")
    finally:
        hardlink.unlink(missing_ok=True)
    report("project-store-rejected-symlink-entry", "project-store-rejected-hardlink-alias")


def project_store_mount(root: Path) -> None:
    store = _project_store(root)
    try:
        store.create_snapshot("fixture")
    except Exception as exc:
        require("bind mounts and mount crossings" in str(exc), f"Unexpected mount-crossing rejection: {type(exc).__name__}: {exc}")
    else:
        raise AssertionError("Project Store accepted a bind-mount crossing.")
    report("project-store-statx-mount-id-detected-bind-mount", "project-store-rejected-mount-crossing")


def process_tree_prepare(_root: Path) -> None:
    """Create a real Project Store workspace as the authenticated Broker identity."""
    from nexbridge_agent.project_store_client import ProjectStoreClient

    project_id = os.environ.get("NEXBRIDGE_HOST008_PROJECT_ID", "")
    require(bool(project_id), "HOST-008 project ID was not supplied by the root controller.")
    client = ProjectStoreClient(
        socket_path=Path("/run/nexbridge-project-store/broker.sock"),
        workspace_socket_path=Path("/run/nexbridge-project-store-executor/executor.sock"),
        expected_uid=int(os.environ["NEXBRIDGE_EXPECTED_PROJECT_STORE_UID"]),
    )
    snapshot = client.create_snapshot(project_id=project_id)
    workspace = client.create_workspace(
        snapshot,
        executor_uid=int(os.environ["NEXBRIDGE_EXPECTED_EXECUTOR_UID"]),
    )
    print(json.dumps({
        "uid": os.getuid(),
        "workspace": {
            "workspace_id": workspace.workspace_id,
            "project_id": workspace.project_id,
            "snapshot_id": workspace.snapshot_id,
            "digest": workspace.digest,
            "source_generation": workspace.source_generation,
            "executor_uid": workspace.executor_uid,
        },
    }, sort_keys=True, separators=(",", ":")))


def process_tree(root: Path) -> None:
    """Exercise the production WorkspaceProcessTable and root-owned systemd scope."""
    from nexbridge_agent.project_store_client import BoundWorkspace, ProjectStoreClient
    from nexbridge_agent.workspace_process_identity import WorkspaceProcessIdentity
    from nexbridge_agent.workspace_process_table import WorkspaceProcessTable

    sandbox_python = Path("/usr/bin/python3").resolve(strict=True)
    sandbox_python_info = sandbox_python.stat()
    require(
        sandbox_python.is_file()
        and sandbox_python_info.st_uid == 0
        and not sandbox_python_info.st_mode & 0o022
        and os.access(sandbox_python, os.X_OK),
        "HOST-008 requires a root-owned system Python executable accepted by the sandbox helper.",
    )
    # The root helper only permits trusted system interpreters. The worker
    # itself remains on the pinned Actions Python runtime.
    sys.executable = str(sandbox_python)

    workspace = BoundWorkspace(
        workspace_id=os.environ["NEXBRIDGE_HOST008_WORKSPACE_ID"],
        project_id=os.environ["NEXBRIDGE_HOST008_PROJECT_ID"],
        snapshot_id=os.environ["NEXBRIDGE_HOST008_SNAPSHOT_ID"],
        digest=os.environ["NEXBRIDGE_HOST008_DIGEST"],
        source_generation=os.environ["NEXBRIDGE_HOST008_SOURCE_GENERATION"],
        executor_uid=int(os.environ["NEXBRIDGE_HOST008_EXECUTOR_UID"]),
    )
    require(workspace.executor_uid == os.geteuid(), "HOST-008 workspace is not bound to the real Executor UID.")

    client = ProjectStoreClient(
        socket_path=Path("/run/nexbridge-project-store/broker.sock"),
        workspace_socket_path=Path("/run/nexbridge-project-store-executor/executor.sock"),
        expected_uid=int(os.environ["NEXBRIDGE_EXPECTED_PROJECT_STORE_UID"]),
    )
    try:
        descriptor = client.open_workspace(workspace)
    except Exception:
        client.release_workspace(workspace_id=workspace.workspace_id)
        raise

    identity = WorkspaceProcessIdentity.from_workspace(workspace)
    state = fixture_path(root, "executor-state")
    table = WorkspaceProcessTable(
        history_path=state / "process-history.sqlite3",
        scopes_reconciled=True,
    )
    started = None
    scope_verified_empty = False
    workspace_path = Path(f"/proc/self/fd/{descriptor}")
    parent_pid_file = workspace_path / "host-008-parent.pid"
    grandchild_pid_file = workspace_path / "host-008-grandchild.pid"

    try:
        child_code = (
            "import os,subprocess,sys,time; "
            "open('/workspace/host-008-parent.pid','w',encoding='ascii').write(str(os.getpid())); "
            "child=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
            "open('/workspace/host-008-grandchild.pid','w',encoding='ascii').write(str(child.pid)); "
            "time.sleep(60)"
        )
        started = table.start(
            identity=identity,
            workspace_fd=descriptor,
            argv=[sys.executable, "-c", child_code],
            environment={
                "PATH": "/usr/bin:/bin",
                "HOME": "/workspace",
                "LANG": "C.UTF-8",
                "PYTHONNOUSERSITE": "1",
            },
            script="host-process-tree",
            package_manager="python",
        )

        def read_pid(path: Path, label: str) -> int:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    value = path.read_text(encoding="ascii").strip()
                except FileNotFoundError:
                    value = ""
                if value.isdecimal():
                    return int(value)
                time.sleep(0.05)
            raise AssertionError(f"Workspace child did not publish {label} PID.")

        parent_pid = read_pid(parent_pid_file, "parent")
        grandchild_pid = read_pid(grandchild_pid_file, "grandchild")
        stopped = table.stop(
            process_id=str(started["process_id"]),
            identity=identity,
            grace_seconds=0.2,
        )
        require(stopped["status"] == "stopped", "Workspace process table did not record a verified stopped state.")
        require(
            not table.has_unverified_scope(identity=identity),
            "Workspace process table retained a systemd scope that was not verified empty.",
        )
        scope_verified_empty = True
        table.shutdown()

        def wait_reaped(pid: int, label: str) -> None:
            proc_stat = Path(f"/proc/{pid}/stat")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and proc_stat.exists():
                time.sleep(0.05)
            require(not proc_stat.exists(), f"Workspace {label} process PID {pid} was not reaped.")

        wait_reaped(parent_pid, "parent")
        wait_reaped(grandchild_pid, "grandchild")
    except Exception:
        if started is not None and not scope_verified_empty:
            try:
                table.stop(
                    process_id=str(started["process_id"]),
                    identity=identity,
                    grace_seconds=0.2,
                )
            except Exception:
                pass
        try:
            table.shutdown()
        except Exception:
            pass
        raise
    finally:
        os.close(descriptor)

    require(
        client.release_workspace(workspace_id=workspace.workspace_id),
        "Project Store did not release the HOST-008 workspace after the scope was empty.",
    )
    report(
        "workspace-opened-through-authenticated-project-store-fd",
        "workspace-process-table-started-sandboxed-child-tree",
        "systemd-scope-stop-terminated-parent-and-grandchild",
        "parent-and-descendant-pids-reaped",
        "process-table-recorded-stopped",
        "scope-cgroup-verified-empty",
        "workspace-released-after-scope-stop",
    )


def executor_restart(root: Path) -> None:
    from nexbridge_agent.executor_processes import ExecutorProcessTable

    state = fixture_path(root, "executor-restart-state")
    run_dir = fixture_path(root, "executor-restart-run")
    workspace = fixture_path(root, "executor-workspace")
    started_file = run_dir / "started.json"
    recovered_file = run_dir / "recovered.json"
    history = state / "process-history.sqlite3"

    if not started_file.exists():
        table = ExecutorProcessTable(history_path=history, command_builder=_fixture_command_builder)
        started = table.start(
            project=workspace,
            argv=["/usr/bin/sleep", "120"],
            environment={"PATH": "/usr/bin:/bin", "HOME": str(fixture_path(root, "home-executor"))},
            script="host-restart",
            package_manager="systemd-fixture",
        )
        started_file.write_text(json.dumps({"process_id": started["process_id"], "pid": started["pid"]}), encoding="utf-8")
        report("executor-systemd-service-started", "durable-process-history-record-created")
        time.sleep(600)
        return

    previous = json.loads(started_file.read_text(encoding="utf-8"))
    table = ExecutorProcessTable(history_path=history, command_builder=_fixture_command_builder)
    recovered = table.read(process_id=previous["process_id"], project=workspace, after_sequence=0)
    require(recovered["status"] == "failed" and recovered["exit_code"] == 255, f"Executor restart did not recover interrupted process history: {recovered}")
    require(any("Executor restarted" in item["line"] for item in recovered["lines"]), "Executor restart recovery event was not persisted.")
    previous_pid = int(previous["pid"])
    require(not Path(f"/proc/{previous_pid}").exists(), "Executor systemd restart left the previous managed process alive or unreaped.")
    recovered_file.write_text(json.dumps({"process_id": previous["process_id"], "status": recovered["status"], "exit_code": recovered["exit_code"]}), encoding="utf-8")
    table.shutdown()
    report("executor-systemd-service-restarted", "interrupted-process-recovered-as-failed", "durable-history-survived-service-restart")
    time.sleep(600)


def broker_restart(root: Path) -> None:
    from nexbridge_agent.approval_protocol import HMACGrantAuthority
    from nexbridge_agent.broker_service import OwnerBrokerServer

    state = fixture_path(root, "broker-restart-state")
    grants = fixture_path(root, "broker-restart-grants")
    marker = fixture_path(root, "broker-restart-run") / "first-started"
    recovered = fixture_path(root, "broker-restart-run") / "replay-blocked"
    expected_uid = int(os.environ["NEXBRIDGE_EXPECTED_BROKER_UID"])
    expected_gid = int(os.environ["NEXBRIDGE_EXPECTED_BROKER_GID"])
    expected_groups = {
        int(os.environ["NEXBRIDGE_APPROVAL_GID"]),
        int(os.environ["NEXBRIDGE_EXECUTOR_RPC_GID"]),
    }
    require(os.getuid() == expected_uid, "Broker runtime effective UID does not match the approved owner identity.")
    require(os.getgid() == expected_gid, "Broker runtime effective GID does not match the approved owner identity.")
    require(set(os.getgroups()) == expected_groups, "Broker runtime supplementary groups are not restricted to approval and Executor IPC.")

    class Prompt:
        async def approve(self, **_kwargs):
            return False

    server = OwnerBrokerServer(
        socket_name="@nexbridge-host-restart-fixture",
        agent_uid=int(os.environ["NEXBRIDGE_EXPECTED_AGENT_UID"]),
        executor_socket_name=str(root / "executor.sock"),
        executor_uid=int(os.environ["NEXBRIDGE_EXPECTED_EXECUTOR_UID"]),
        granted_root=grants,
        granted_projects={"fixture"},
        prompt=Prompt(),
        authority=HMACGrantAuthority(b"b" * 32, "host-broker-systemd-restart"),
        state_dir=state,
    )
    if not marker.exists():
        server._claim_request_id("host-broker-replay-guard-0001")
        marker.write_text("claimed", encoding="utf-8")
        report("broker-owner-uid-gid-verified", "broker-runtime-supplementary-groups-exact", "broker-systemd-service-started", "durable-request-claim-created")
        time.sleep(600)
        return

    try:
        server._claim_request_id("host-broker-replay-guard-0001")
    except PermissionError as exc:
        require("sudah pernah diproses" in str(exc), f"Broker rejected replay for an unexpected reason: {exc}")
    else:
        raise AssertionError("Broker accepted a request ID already claimed before systemd restart.")
    recovered.write_text("replay-blocked", encoding="utf-8")
    report("broker-owner-uid-gid-verified", "broker-runtime-supplementary-groups-exact", "broker-systemd-service-restarted", "previous-request-replay-denied-after-restart")
    time.sleep(600)


async def fail_closed(root: Path) -> None:
    import subprocess
    from nexbridge_agent import workspace_process_launcher as launcher

    project = fixture_path(root, "fail-closed-project")
    # HOST-010 is a controlled fail-closed contract test, not a production
    # installation test. Use root-owned disposable executable fixtures so
    # this acceptance suite never depends on (or mutates) /usr/bin/sudo or the
    # production Executor helper being installed on the host.
    fixture_tools = root / "fail-closed-tools"
    launcher_paths = {
        "_SUDO": str(fixture_tools / "sudo"),
        "_SYSTEMD_RUN": str(fixture_tools / "systemd-run"),
        "_HELPER": str(fixture_tools / "nexbridge-executor-sandbox"),
    }
    original_paths = {name: getattr(launcher, name) for name in launcher_paths}
    original_run = subprocess.run
    for name, value in launcher_paths.items():
        setattr(launcher, name, value)

    def reject_mandatory_private_users(command, *args, **kwargs):
        argv = [str(part) for part in command]
        if "-l" in argv:
            require(argv[:2] == [launcher_paths["_SUDO"], "-n"] and argv[-1] == launcher_paths["_HELPER"],
                    "Sudo policy probe did not use the fixed fixture executable paths.")
            return subprocess.CompletedProcess(command, 0, stdout=b"fixture policy accepted", stderr=b"")
        require(launcher_paths["_HELPER"] in argv and "--verify" in argv,
                "Fail-closed probe did not invoke the fixture sandbox helper in verification mode.")
        return subprocess.CompletedProcess(command, 126, stdout=b"", stderr=b"PrivateUsers unavailable")

    descriptor = -1
    try:
        subprocess.run = reject_mandatory_private_users
        launcher.validate_workspace_sandbox_helper()
        descriptor = os.open(project, os.O_RDONLY | os.O_DIRECTORY)
        try:
            launcher.verify_workspace_sandbox(descriptor)
        except RuntimeError as exc:
            diagnostic = str(exc)
            require("PrivateUsers unavailable" in diagnostic,
                    f"Executor did not preserve the mandatory sandbox rejection: {diagnostic}")
        else:
            raise AssertionError("Executor accepted an unavailable mandatory PrivateUsers sandbox property.")
    finally:
        subprocess.run = original_run
        for name, value in original_paths.items():
            setattr(launcher, name, value)
        if descriptor >= 0:
            os.close(descriptor)
    report(
        "root-owned-sandbox-executable-metadata-validated-in-disposable-fixture",
        "sudo-policy-probe-and-private-users-rejection-propagated-by-executor-preflight",
        "no-user-manager-or-direct-execution-fallback",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=[
        "access-agent", "approved-ipc", "access-executor", "fd-server", "fd-client", "source-fd",
        "landlock", "project-store-links", "project-store-mount", "process-tree",
        "executor-restart", "broker-restart", "fail-closed", "process-tree-prepare",
    ])
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    root = args.fixture.resolve(strict=True)
    require(os.geteuid() != 0, "Host acceptance worker must never run as root.")

    dispatch = {
        "access-agent": access_agent,
        "approved-ipc": approved_ipc,
        "access-executor": access_executor,
        "fd-server": fd_server,
        "fd-client": fd_client,
        "source-fd": source_fd,
        "landlock": landlock,
        "project-store-links": project_store_links,
        "project-store-mount": project_store_mount,
        "process-tree": process_tree,
        "process-tree-prepare": process_tree_prepare,
        "executor-restart": executor_restart,
        "broker-restart": broker_restart,
    }
    if args.case == "fail-closed":
        asyncio.run(fail_closed(root))
    else:
        dispatch[args.case](root)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc), "uid": os.getuid()}), file=sys.stderr)
        raise
