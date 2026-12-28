#!/usr/bin/env python3
"""Root-owned controller for disposable NexBridge host acceptance tests.

Security boundary: this controller never imports or executes repository Python
code as root. It validates the exact trusted checkout, creates disposable
fixtures, and launches the repository worker only as the dedicated unprivileged
service identities. The only root-side candidate operation is read-only Git
identity verification.
"""
from __future__ import annotations

import grp
import hashlib
import json
import os
import platform
import pwd
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


EXPECTED_WORKSPACE = Path("/home/nafis/actions-runner/_work/nexbridge/nexbridge")
EXPECTED_REPOSITORY = "WildaniDanialNafis/nexbridge"
RUNNER_NAME = "nafis"
PYTHON_VENV = Path("/tmp/nexbridge-host-venv/bin/python")
RUNNER_TOOL_CACHE = Path("/home/nafis/actions-runner/_work/_tool")
PYTHON_BIN: Path | None = None
PYTHON_RUNTIME_SOURCE: Path | None = None
PYTHON_RUNTIME_HOME: Path | None = None
PYTHON_SITE_PACKAGES: Path | None = None
INSTALL_PATH = Path("/usr/local/libexec/nexbridge-host-acceptance")
WORKER_RELATIVE = Path("scripts/host-acceptance-worker.py")
REPORT_NAME = "host-acceptance-evidence.json"
_MAX_EXECUTOR_POLICY_BYTES = 16_384
_OPAQUE_WORKSPACE_ID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_WORKSPACE_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_PROJECT_IDENTIFIER = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
SUPPLEMENTARY_GROUPS = {
    "nexbridge-agent": [],
    "nexbridge-executor": ["nexbridge-executor-rpc", "nexbridge-workspace"],
    "nexbridge-project-store": ["nexbridge-approval", "nexbridge-project-read", "nexbridge-project-write", "nexbridge-workspace"],
}


def fail(message: str) -> None:
    raise RuntimeError(message)


def validate_project_identifier(project_id: object) -> None:
    if (
        not isinstance(project_id, str)
        or not _PROJECT_IDENTIFIER.fullmatch(project_id)
        or project_id in {".", ".."}
    ):
        fail("HOST-008 project_id must be a non-path project identifier.")


def validate_workspace_identity(bound: dict) -> None:
    """Apply WorkspaceProcessIdentity's exact path-free field constraints."""
    for value, label in (
        (bound.get("workspace_id"), "workspace_id"),
        (bound.get("snapshot_id"), "snapshot_id"),
    ):
        if not isinstance(value, str) or not _OPAQUE_WORKSPACE_ID.fullmatch(value):
            fail(f"HOST-008 {label} must be a valid opaque identifier.")
    validate_project_identifier(bound.get("project_id"))
    for value, label in (
        (bound.get("digest"), "digest"),
        (bound.get("source_generation"), "source_generation"),
    ):
        if not isinstance(value, str) or not _WORKSPACE_SHA256.fullmatch(value):
            fail(f"HOST-008 {label} must be a lowercase SHA-256 digest.")


def read_executor_policy(policy_path: Path) -> dict:
    """Read the root-owned policy through one no-follow FD and verify that FD."""
    directory_fd = None
    policy_fd = None
    try:
        directory_fd = os.open(
            policy_path.parent,
            os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | os.O_NOFOLLOW,
        )
        directory_info = os.fstat(directory_fd)
        if (
            not stat.S_ISDIR(directory_info.st_mode)
            or directory_info.st_uid != 0
            or stat.S_IMODE(directory_info.st_mode) & 0o022
        ):
            fail("HOST-008 Executor policy directory must be root-owned and not group/world writable.")
        policy_fd = os.open(
            policy_path.name,
            os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW,
            dir_fd=directory_fd,
        )
        policy_info = os.fstat(policy_fd)
        if (
            not stat.S_ISREG(policy_info.st_mode)
            or policy_info.st_uid != 0
            or stat.S_IMODE(policy_info.st_mode) != 0o600
        ):
            fail("HOST-008 Executor policy must be a root-owned, non-group/world-writable regular file.")
        raw = bytearray()
        while len(raw) <= _MAX_EXECUTOR_POLICY_BYTES:
            chunk = os.read(policy_fd, _MAX_EXECUTOR_POLICY_BYTES + 1 - len(raw))
            if not chunk:
                break
            raw.extend(chunk)
        if len(raw) > _MAX_EXECUTOR_POLICY_BYTES:
            fail("HOST-008 Executor policy exceeds the maximum permitted size.")
    except OSError as exc:
        fail(f"HOST-008 could not securely open the installed Executor policy: {exc}")
    finally:
        if policy_fd is not None:
            os.close(policy_fd)
        if directory_fd is not None:
            os.close(directory_fd)
    try:
        policy = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        fail(f"HOST-008 installed Executor policy is invalid: {exc}")
    if not isinstance(policy, dict):
        fail("HOST-008 installed Executor policy must be a JSON object.")
    return policy


def run_checked(argv: list[str], *, timeout: int = 30, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
        env=env,
    )
    if result.returncode != 0:
        fail(f"Command failed ({result.returncode}): {argv[0]}: {(result.stderr or result.stdout)[-2500:]}")
    return result


def safe_git_env() -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": "/root",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_CONFIG_COUNT": "3",
        "GIT_CONFIG_KEY_0": "core.fsmonitor",
        "GIT_CONFIG_VALUE_0": "false",
        "GIT_CONFIG_KEY_1": "core.hooksPath",
        "GIT_CONFIG_VALUE_1": "/dev/null",
        "GIT_CONFIG_KEY_2": "safe.directory",
        "GIT_CONFIG_VALUE_2": str(EXPECTED_WORKSPACE),
    }


def verify_controller_and_checkout(workspace_arg: str, candidate_sha: str, python_arg: str) -> tuple[Path, pwd.struct_passwd, Path]:
    if os.geteuid() != 0:
        fail("Host acceptance controller must be invoked through the narrowly scoped root permission.")
    try:
        installed = INSTALL_PATH.lstat()
    except FileNotFoundError:
        fail("Root-owned host acceptance controller is not installed.")
    if not stat.S_ISREG(installed.st_mode) or installed.st_uid != 0 or stat.S_IMODE(installed.st_mode) & 0o022:
        fail("Installed host acceptance controller must be a root-owned, non-group/world-writable regular file.")

    runner = pwd.getpwnam(RUNNER_NAME)
    workspace = Path(workspace_arg)
    if workspace != EXPECTED_WORKSPACE:
        fail("Unexpected self-hosted runner workspace path.")
    if not workspace.is_absolute() or workspace.is_symlink():
        fail("Runner workspace must be an absolute non-symlink directory.")
    resolved = workspace.resolve(strict=True)
    if resolved != EXPECTED_WORKSPACE:
        fail("Runner workspace resolved outside the approved checkout path.")
    info = workspace.stat(follow_symlinks=False)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != runner.pw_uid:
        fail("Runner workspace must be owned by the dedicated runner login.")
    if not (len(candidate_sha) == 64 and all(ch in "0123456789abcdef" for ch in candidate_sha)):
        fail("Candidate SHA must be a full lowercase SHA-256 Git object ID.")

    git_env = safe_git_env()
    head = run_checked(["/usr/bin/git", "-C", str(workspace), "rev-parse", "HEAD"], env=git_env).stdout.strip()
    object_format = run_checked(["/usr/bin/git", "-C", str(workspace), "rev-parse", "--show-object-format"], env=git_env).stdout.strip()
    remote = run_checked(["/usr/bin/git", "-C", str(workspace), "remote", "get-url", "origin"], env=git_env).stdout.strip()
    if head != candidate_sha or object_format != "sha256":
        fail("Checkout HEAD or Git object format does not match the exact candidate.")
    if EXPECTED_REPOSITORY not in remote:
        fail("Checkout origin does not identify the approved NexBridge repository.")
    for source_directory in (workspace / "scripts", workspace / "agent"):
        directory_info = source_directory.lstat()
        if not stat.S_ISDIR(directory_info.st_mode) or source_directory.is_symlink() or directory_info.st_uid != runner.pw_uid:
            fail("Candidate scripts and Agent source directories must be runner-owned real directories.")
    helper_source = workspace / "scripts" / "nexbridge-host-acceptance-root.py"
    helper_info = helper_source.lstat()
    if not stat.S_ISREG(helper_info.st_mode) or helper_source.is_symlink() or helper_info.st_uid != runner.pw_uid:
        fail("Candidate root-controller source must be a regular runner-owned file.")
    if hashlib.sha256(helper_source.read_bytes()).digest() != hashlib.sha256(Path(__file__).read_bytes()).digest():
        fail("Installed root controller does not match the exact candidate's reviewed source.")
    worker = workspace / WORKER_RELATIVE
    worker_info = worker.lstat()
    if not stat.S_ISREG(worker_info.st_mode) or worker.is_symlink() or worker_info.st_uid != runner.pw_uid:
        fail("Unprivileged host worker must be a regular runner-owned source file.")
    python_path = Path(python_arg)
    if python_path != PYTHON_VENV or not python_path.exists():
        fail("Host-test interpreter must be the exact disposable venv Python path.")
    resolved_python = python_path.resolve(strict=True)
    python_info = resolved_python.stat()
    if not stat.S_ISREG(python_info.st_mode) or python_info.st_uid not in {0, runner.pw_uid} or stat.S_IMODE(python_info.st_mode) & 0o022 or not os.access(resolved_python, os.X_OK):
        fail("Host-test interpreter target must be a root- or runner-owned executable that is not group/world writable.")
    try:
        resolved_python.relative_to(RUNNER_TOOL_CACHE)
    except ValueError:
        fail("Host-test interpreter must resolve inside the approved runner tool cache.")
    return workspace, runner, python_path


def configure_worker_python(root: Path) -> None:
    global PYTHON_BIN, PYTHON_RUNTIME_SOURCE, PYTHON_RUNTIME_HOME, PYTHON_SITE_PACKAGES
    resolved_python = PYTHON_VENV.resolve(strict=True)
    runtime_source = resolved_python.parent.parent
    try:
        runtime_source.relative_to(RUNNER_TOOL_CACHE)
    except ValueError:
        fail("Python runtime source escaped the approved runner tool cache.")
    relative_executable = resolved_python.relative_to(runtime_source)
    runtime_home = root / "python-runtime"
    runtime_home.mkdir(mode=0o755)
    os.chown(runtime_home, 0, 0)
    site_package_candidates = sorted((PYTHON_VENV.parent.parent / "lib").glob("python*/site-packages"))
    if len(site_package_candidates) != 1 or not site_package_candidates[0].is_dir() or site_package_candidates[0].is_symlink():
        fail("Host-test venv must contain exactly one real Python site-packages directory.")
    PYTHON_RUNTIME_SOURCE = runtime_source
    PYTHON_RUNTIME_HOME = runtime_home
    PYTHON_BIN = runtime_home / relative_executable
    PYTHON_SITE_PACKAGES = site_package_candidates[0]


def group_id(name: str) -> int:
    return grp.getgrnam(name).gr_gid


def account(name: str) -> pwd.struct_passwd:
    return pwd.getpwnam(name)


def groups_for(user: pwd.struct_passwd) -> set[int]:
    return set(os.getgrouplist(user.pw_name, user.pw_gid))


def create_dir(path: Path, uid: int, gid: int, mode: int) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chown(path, uid, gid)
    os.chmod(path, mode)


def write_file(path: Path, content: str, uid: int, gid: int, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), mode)
    try:
        os.fchown(descriptor, uid, gid)
        os.fchmod(descriptor, mode)
        os.write(descriptor, content.encode("utf-8"))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def verify_identities() -> dict:
    agent = account("nexbridge-agent")
    executor = account("nexbridge-executor")
    store = account("nexbridge-project-store")
    owner = account(RUNNER_NAME)
    identities = [agent, executor, store, owner]
    if len({item.pw_uid for item in identities}) != len(identities) or any(item.pw_uid == 0 for item in identities):
        fail("Agent, Executor, Project Store and Broker owner must have distinct non-root UIDs.")
    if len({item.pw_gid for item in identities}) != len(identities):
        fail("Agent, Executor, Project Store and Broker owner must have distinct primary GIDs.")
    expected_primary_groups = {
        "nexbridge-agent": group_id("nexbridge-agent"),
        "nexbridge-executor": group_id("nexbridge-executor"),
        "nexbridge-project-store": group_id("nexbridge-project-store"),
    }
    for service in (agent, executor, store):
        if service.pw_shell not in {"/usr/sbin/nologin", "/sbin/nologin", "/bin/false"}:
            fail(f"{service.pw_name} must not have an interactive login shell.")
        if service.pw_gid != expected_primary_groups[service.pw_name]:
            fail(f"{service.pw_name} primary GID does not match its dedicated service group.")

    approval = group_id("nexbridge-approval")
    project_read = group_id("nexbridge-project-read")
    project_write = group_id("nexbridge-project-write")
    workspace = group_id("nexbridge-workspace")
    executor_rpc = group_id("nexbridge-executor-rpc")
    memberships = {
        "agent": groups_for(agent),
        "executor": groups_for(executor),
        "project_store": groups_for(store),
        "broker_owner": groups_for(owner),
    }
    expected_service_groups = {
        "agent": {agent.pw_gid},
        "executor": {executor.pw_gid, executor_rpc, workspace},
        "project_store": {store.pw_gid, approval, project_read, project_write, workspace},
    }
    for service_name, expected_groups in expected_service_groups.items():
        if memberships[service_name] != expected_groups:
            fail(f"{service_name} supplementary group set is not exact: expected {sorted(expected_groups)}, got {sorted(memberships[service_name])}.")
    if approval in memberships["agent"] or project_read in memberships["agent"] or project_write in memberships["agent"] or executor_rpc in memberships["agent"] or workspace in memberships["agent"]:
        fail("Agent has an unauthorized approval, project, Executor RPC, or workspace group membership.")
    if approval in memberships["executor"] or project_read in memberships["executor"] or project_write in memberships["executor"]:
        fail("Executor has unauthorized approval or source-project group membership.")
    if executor_rpc not in memberships["executor"] or workspace not in memberships["executor"]:
        fail("Executor is missing its dedicated IPC/workspace groups.")
    if executor_rpc in memberships["project_store"] or approval not in memberships["project_store"] or project_read not in memberships["project_store"] or workspace not in memberships["project_store"] or project_write not in memberships["project_store"]:
        fail("Project Store group membership does not match the source/workspace boundary.")
    if approval not in memberships["broker_owner"] or executor_rpc not in memberships["broker_owner"]:
        fail("Owner Broker login is missing its approval or Executor RPC group.")

    return {
        "agent_uid": agent.pw_uid,
        "agent_gid": agent.pw_gid,
        "executor_uid": executor.pw_uid,
        "executor_gid": executor.pw_gid,
        "project_store_uid": store.pw_uid,
        "project_store_gid": store.pw_gid,
        "broker_uid": owner.pw_uid,
        "broker_gid": owner.pw_gid,
        "service_shells": {
            "agent": agent.pw_shell,
            "executor": executor.pw_shell,
            "project_store": store.pw_shell,
        },
        "workspace_gid": workspace,
        "project_read_gid": project_read,
        "project_write_gid": project_write,
        "executor_rpc_gid": executor_rpc,
        "approval_gid": approval,
        "supplementary_group_ids": {
            "agent": sorted(memberships["agent"] - {agent.pw_gid}),
            "executor": sorted(memberships["executor"] - {executor.pw_gid}),
            "project_store": sorted(memberships["project_store"] - {store.pw_gid}),
            "broker_runtime": sorted({approval, executor_rpc}),
        },
    }


def copy_candidate_code(workspace: Path, root: Path) -> None:
    package_source = workspace / "agent" / "nexbridge_agent"
    worker_source = workspace / WORKER_RELATIVE
    for source in (package_source, worker_source):
        if source.is_symlink() or not source.exists():
            fail("Candidate host worker source is missing or a symlink.")
    for item in package_source.rglob("*"):
        if item.is_symlink():
            fail("Candidate Python package contains a symlink; refusing root-side fixture copy.")
    package_target = root / "agent" / "nexbridge_agent"
    package_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(package_source, package_target, symlinks=False)
    worker_target = root / "scripts" / "host-acceptance-worker.py"
    worker_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(worker_source, worker_target)
    for directory, _subdirs, files in os.walk(root / "agent"):
        os.chown(directory, 0, 0)
        os.chmod(directory, 0o555)
        for filename in files:
            target = Path(directory) / filename
            if target.is_symlink() or not target.is_file():
                fail("Copied candidate module is not a regular file.")
            os.chown(target, 0, 0)
            os.chmod(target, 0o444)
    os.chown(worker_target, 0, 0)
    os.chmod(worker_target, 0o444)


def setup_fixture(root: Path, ids: dict, workspace: Path) -> tuple[socket.socket, socket.socket]:
    copy_candidate_code(workspace, root)
    agent = account("nexbridge-agent")
    executor = account("nexbridge-executor")
    store = account("nexbridge-project-store")
    owner = account(RUNNER_NAME)
    root.chmod(0o711)

    # Source and private service data are readable only by Project Store.
    create_dir(root / "source", store.pw_uid, ids["project_write_gid"], 0o700)
    write_file(root / "source" / "secret.txt", "mutable-source-secret", store.pw_uid, ids["project_write_gid"], 0o600)
    create_dir(root / "store-private", store.pw_uid, store.pw_gid, 0o700)
    write_file(root / "store-private" / "metadata.db", "private-store-data", store.pw_uid, store.pw_gid, 0o600)
    write_file(root / "approval-key", "synthetic-test-signing-key-only", 0, ids["approval_gid"], 0o640)

    # Executor IPC is reachable by the Executor RPC group, never by Agent.
    create_dir(root / "executor-socket-dir", 0, ids["executor_rpc_gid"], 0o750)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(root / "executor.sock"))
    listener.listen(8)
    os.chown(root / "executor.sock", 0, ids["executor_rpc_gid"])
    os.chmod(root / "executor.sock", 0o660)

    unapproved_listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    unapproved_listener.bind(str(root / "unapproved.sock"))
    unapproved_listener.listen(4)
    os.chown(root / "unapproved.sock", 0, 0)
    os.chmod(root / "unapproved.sock", 0o660)

    create_dir(root / "executor-workspace", executor.pw_uid, executor.pw_gid, 0o700)
    create_dir(root / "sibling-workspace", store.pw_uid, ids["project_read_gid"], 0o700)
    write_file(root / "sibling-workspace" / "private.txt", "sibling-workspace-private", store.pw_uid, ids["project_read_gid"], 0o600)
    create_dir(root / "executor-state", executor.pw_uid, executor.pw_gid, 0o700)
    create_dir(root / "executor-run", executor.pw_uid, executor.pw_gid, 0o700)
    create_dir(root / "executor-restart-state", executor.pw_uid, executor.pw_gid, 0o700)
    create_dir(root / "executor-restart-run", executor.pw_uid, executor.pw_gid, 0o700)
    create_dir(root / "home-executor", executor.pw_uid, executor.pw_gid, 0o700)

    # A separate Landlock fixture is readable before policy application.
    create_dir(root / "landlock-source", executor.pw_uid, executor.pw_gid, 0o700)
    write_file(root / "landlock-source" / "secret.txt", "landlock-source-secret", executor.pw_uid, executor.pw_gid, 0o600)
    create_dir(root / "landlock-workspace", executor.pw_uid, executor.pw_gid, 0o700)
    write_file(root / "landlock-workspace" / "allowed.txt", "before", executor.pw_uid, executor.pw_gid, 0o600)

    # Descriptor inheritance fixture: root keeps source-root and source-file
    # descriptors open while Executor and its real request-handler child run.
    create_dir(root / "descriptor-grants", executor.pw_uid, executor.pw_gid, 0o700)
    create_dir(root / "descriptor-grants" / "workspace", executor.pw_uid, executor.pw_gid, 0o700)
    write_file(root / "descriptor-grants" / "workspace" / "package.json", '{"name":"host-fd-boundary"}', executor.pw_uid, executor.pw_gid, 0o600)

    # Project Store snapshot fixture and the workspace-FD transfer fixture.
    create_dir(root / "project-store-source", store.pw_uid, ids["project_write_gid"], 0o700)
    create_dir(root / "project-store-source" / "fixture", store.pw_uid, ids["project_write_gid"], 0o700)
    write_file(root / "project-store-source" / "fixture" / "package.json", '{"name":"host-fixture"}', store.pw_uid, ids["project_write_gid"], 0o600)
    create_dir(root / "project-store-store", store.pw_uid, store.pw_gid, 0o700)
    write_file(root / "project-store-external.txt", "external-file", store.pw_uid, store.pw_gid, 0o600)
    create_dir(root / "project-store-source" / "fixture" / "mounted", store.pw_uid, ids["project_write_gid"], 0o700)
    create_dir(root / "mount-source", store.pw_uid, ids["project_write_gid"], 0o700)
    write_file(root / "mount-source" / "crossing.txt", "bind-mount-crossing", store.pw_uid, ids["project_write_gid"], 0o600)

    create_dir(root / "fd-transfer-dir", store.pw_uid, ids["executor_rpc_gid"], 0o710)
    create_dir(root / "fd-transfer-workspace", store.pw_uid, ids["workspace_gid"], 0o770)
    write_file(root / "fd-transfer-workspace" / "workspace-marker.txt", "workspace-fd-transfer-ok", store.pw_uid, ids["workspace_gid"], 0o640)

    # Broker systemd restart fixture. It uses an ephemeral HMAC key in worker
    # memory and a disposable durable state database under the fixture root.
    create_dir(root / "home-nafis", owner.pw_uid, owner.pw_gid, 0o700)
    create_dir(root / "broker-restart-state", owner.pw_uid, owner.pw_gid, 0o700)
    create_dir(root / "broker-restart-grants", owner.pw_uid, owner.pw_gid, 0o700)
    create_dir(root / "broker-restart-run", owner.pw_uid, owner.pw_gid, 0o700)

    # HOST-010 uses disposable root-owned executable metadata fixtures. The
    # worker mocks the sudo-policy and systemd rejection responses, so it does
    # not require or alter host sudo alternatives or production helper policy.
    create_dir(root / "fail-closed-project", executor.pw_uid, executor.pw_gid, 0o700)
    create_dir(root / "fail-closed-tools", 0, 0, 0o755)
    write_file(root / "fail-closed-tools" / "sudo", "#!/bin/sh\nexit 0\n", 0, 0, 0o4755)
    write_file(root / "fail-closed-tools" / "systemd-run", "#!/bin/sh\nexit 0\n", 0, 0, 0o755)
    write_file(root / "fail-closed-tools" / "nexbridge-executor-sandbox", "#!/bin/sh\nexit 0\n", 0, 0, 0o755)

    return listener, unapproved_listener


def base_environment(workspace: Path, root: Path, ids: dict) -> dict[str, str]:
    worker = workspace / WORKER_RELATIVE
    return {
        "PATH": "/usr/bin:/bin",
        "PYTHONPATH": os.pathsep.join((str(root / "agent"), str(PYTHON_SITE_PACKAGES))),
        "PYTHONHOME": str(PYTHON_RUNTIME_HOME),
        # setup-python's shared libpython is outside the system loader cache.
        # The runtime is bind-mounted read-only at PYTHON_RUNTIME_HOME.
        "LD_LIBRARY_PATH": str(PYTHON_RUNTIME_HOME / "lib"),
        "PYTHONDONTWRITEBYTECODE": "1",
        "NEXBRIDGE_EXPECTED_AGENT_UID": str(ids["agent_uid"]),
        "NEXBRIDGE_EXPECTED_EXECUTOR_UID": str(ids["executor_uid"]),
        "NEXBRIDGE_EXPECTED_PROJECT_STORE_UID": str(ids["project_store_uid"]),
        "NEXBRIDGE_EXPECTED_BROKER_UID": str(ids["broker_uid"]),
        "NEXBRIDGE_EXPECTED_BROKER_GID": str(ids["broker_gid"]),
        "NEXBRIDGE_APPROVAL_GID": str(ids["approval_gid"]),
        "NEXBRIDGE_EXECUTOR_RPC_GID": str(ids["executor_rpc_gid"]),
        "NEXBRIDGE_PROJECT_READ_GID": str(ids["project_read_gid"]),
        "NEXBRIDGE_WORKSPACE_GID": str(ids["workspace_gid"]),
        "NEXBRIDGE_PROJECT_WRITE_GID": str(ids["project_write_gid"]),
        "NEXBRIDGE_WORKER": str(root / "scripts" / "host-acceptance-worker.py"),
        "NEXBRIDGE_FIXTURE_ROOT": str(root),
    }


def systemd_properties(user: pwd.struct_passwd, root: Path, workspace: Path, env: dict[str, str], *, private_mounts: bool = False, home_override: Path | None = None, no_new_privileges: bool = True) -> list[str]:
    primary_group = grp.getgrgid(user.pw_gid).gr_name
    properties = [
        "--property=Type=exec",
        f"--property=User={user.pw_name}",
        f"--property=Group={primary_group}",
        *([f"--property=SupplementaryGroups={' '.join(SUPPLEMENTARY_GROUPS[user.pw_name])}"] if SUPPLEMENTARY_GROUPS.get(user.pw_name) else []),
        "--property=KillMode=control-group",
        "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes",
        "--property=PrivateTmp=yes",
        "--property=BindReadOnlyPaths=/tmp/nexbridge-host-venv",
        f"--property=BindReadOnlyPaths={PYTHON_RUNTIME_SOURCE}:{PYTHON_RUNTIME_HOME}",
        "--property=InaccessiblePaths=-/run/user/1000 -/run/dbus/system_bus_socket -/run/systemd/private",
        "--property=RestrictAddressFamilies=AF_UNIX",
        f"--property=ReadWritePaths={root}",
        "--property=PrivateDevices=yes",
        "--property=ProtectKernelTunables=yes",
        "--property=ProtectKernelModules=yes",
        "--property=ProtectControlGroups=yes",
        "--property=RestrictSUIDSGID=yes",
        "--property=LockPersonality=yes",
        "--property=RestrictRealtime=yes",
        "--property=UMask=0077",
        f"--property=WorkingDirectory={root}",
    ]
    if no_new_privileges:
        properties.append("--property=NoNewPrivileges=yes")
    for key, value in env.items():
        if key in {"PATH", "PYTHONPATH", "PYTHONHOME", "LD_LIBRARY_PATH", "PYTHONDONTWRITEBYTECODE", "NEXBRIDGE_EXPECTED_AGENT_UID", "NEXBRIDGE_EXPECTED_EXECUTOR_UID", "NEXBRIDGE_EXPECTED_PROJECT_STORE_UID", "NEXBRIDGE_EXPECTED_BROKER_UID", "NEXBRIDGE_EXPECTED_BROKER_GID", "NEXBRIDGE_APPROVAL_GID", "NEXBRIDGE_EXECUTOR_RPC_GID", "NEXBRIDGE_PROJECT_READ_GID", "NEXBRIDGE_WORKSPACE_GID", "NEXBRIDGE_PROJECT_WRITE_GID", "NEXBRIDGE_WORKER", "NEXBRIDGE_FIXTURE_ROOT"}:
            properties.append(f"--property=Environment={key}={value}")
    home = home_override or (root / ("home-executor" if user.pw_name == "nexbridge-executor" else f"home-{user.pw_name}"))
    if not home.exists():
        create_dir(home, user.pw_uid, user.pw_gid, 0o700)
    properties.append(f"--property=Environment=HOME={home}")
    if private_mounts:
        properties.append("--property=PrivateMounts=yes")
    return properties


def run_worker(
    workspace: Path,
    root: Path,
    ids: dict,
    user_name: str,
    case: str,
    *,
    timeout: int = 45,
    extra_env: dict[str, str] | None = None,
    path_override: str | None = None,
    no_new_privileges: bool = True,
    allow_sandbox_helper: bool = False,
) -> str:
    user = account(user_name)
    env = base_environment(workspace, root, ids)
    if extra_env:
        env.update(extra_env)
    if path_override:
        env["PATH"] = path_override
    properties = systemd_properties(user, root, workspace, env, no_new_privileges=no_new_privileges)
    if allow_sandbox_helper:
        if user_name != "nexbridge-executor" or case != "process-tree" or no_new_privileges:
            fail("The production sandbox helper is available only to the Executor process-tree acceptance worker without NoNewPrivileges.")
        # systemd-run submits StartTransientUnit over the public system bus,
        # while systemctl can use the private manager socket. Expose both only
        # inside this narrowly scoped, trusted Executor acceptance worker.
        # The production helper masks both endpoints again in every workspace
        # scope before any project command is started.
        properties = [
            (
                "--property=InaccessiblePaths=-/run/user/1000"
                if item.startswith("--property=InaccessiblePaths=")
                else item
            )
            for item in properties
            if item != "--property=RestrictSUIDSGID=yes"
        ]
        # Match the real Executor's narrowly permitted sudo-to-root-helper path.
        properties = [
            item for item in properties
            if not item.startswith("--property=ReadWritePaths=")
        ]
        properties.append(
            f"--property=ReadWritePaths={root} /var/lib/nexbridge/executor-sandbox-scopes"
        )
    if user_name == RUNNER_NAME and case == "process-tree-prepare":
        properties.append("--property=SupplementaryGroups=nexbridge-approval nexbridge-executor-rpc")
    for key, value in env.items():
        if key not in {"PATH", "PYTHONPATH", "PYTHONHOME", "LD_LIBRARY_PATH", "PYTHONDONTWRITEBYTECODE", "NEXBRIDGE_EXPECTED_AGENT_UID", "NEXBRIDGE_EXPECTED_EXECUTOR_UID", "NEXBRIDGE_EXPECTED_PROJECT_STORE_UID", "NEXBRIDGE_WORKSPACE_GID", "NEXBRIDGE_PROJECT_WRITE_GID", "NEXBRIDGE_WORKER", "NEXBRIDGE_FIXTURE_ROOT"}:
            properties.append(f"--property=Environment={key}={value}")
    unit = "nexbridge-host-" + secrets.token_hex(6)
    command = [
        "/usr/bin/systemd-run", "--system", "--wait", "--pipe", "--collect",
        f"--unit={unit}", *properties, "--",
        # systemd resolves ExecStart before entering the service mount namespace.
        # /usr/bin/env is host-visible; it execs the mapped interpreter after
        # ProtectHome and BindReadOnlyPaths have established the sandbox.
        "/usr/bin/env", str(PYTHON_BIN), str(root / "scripts" / "host-acceptance-worker.py"), case, str(root),
    ]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        stop_unit(unit)
        fail(f"{case} as {user_name} exceeded its bounded execution timeout.")
    if result.returncode != 0:
        fail(f"{case} as {user_name} failed ({result.returncode}): {(result.stderr or result.stdout)[-3500:]}")
    return result.stdout.strip()


def start_worker_unit(workspace: Path, root: Path, ids: dict, user_name: str, case: str) -> str:
    user = account(user_name)
    env = base_environment(workspace, root, ids)
    unit = "nexbridge-host-" + secrets.token_hex(6) + ".service"
    if user_name == RUNNER_NAME:
        # Broker restart fixture uses the real owner UID but deliberately
        # excludes the owner's unrelated sudo/ollama and other host groups.
        root_user = account("root")
        # This unit starts as root: the runner-controlled library path is applied
        # only after setpriv has dropped to the unprivileged identity.
        root_env = {key: value for key, value in env.items() if key != "LD_LIBRARY_PATH"}
        properties = systemd_properties(root_user, root, workspace, root_env, home_override=root / "home-nafis")
        properties.append("--property=CapabilityBoundingSet=CAP_SETUID CAP_SETGID")
        properties.append("--property=AmbientCapabilities=CAP_SETUID CAP_SETGID")
        command = [
            "/usr/bin/systemd-run", "--system", "--no-block", f"--unit={unit}",
            *properties, "--", "/usr/bin/setpriv",
            f"--reuid={user.pw_uid}", f"--regid={user.pw_gid}",
            f"--groups={ids['approval_gid']},{ids['executor_rpc_gid']}", "--",
            "/usr/bin/env", f"LD_LIBRARY_PATH={env['LD_LIBRARY_PATH']}", str(PYTHON_BIN), str(root / "scripts" / "host-acceptance-worker.py"), case, str(root),
        ]
    else:
        properties = systemd_properties(user, root, workspace, env)
        command = [
            "/usr/bin/systemd-run", "--system", "--no-block", f"--unit={unit}",
            *properties, "--", "/usr/bin/env", str(PYTHON_BIN), str(root / "scripts" / "host-acceptance-worker.py"), case, str(root),
        ]
    run_checked(command, timeout=20)
    return unit


def wait_for_file(path: Path, timeout: float = 20.0, *, unit: str | None = None) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) or stat.S_ISSOCK(info.st_mode):
                return
        except FileNotFoundError:
            pass
        time.sleep(0.1)
    detail = ""
    if unit:
        status = subprocess.run(
            ["/usr/bin/systemctl", "show", unit, "--property=ActiveState", "--property=SubState", "--property=Result", "--property=ExecMainCode", "--property=ExecMainStatus", "--no-pager"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10, check=False,
        )
        journal = subprocess.run(
            ["/usr/bin/journalctl", "--no-pager", "-u", unit, "-n", "30", "--output=short-precise"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=10, check=False,
        )
        detail = " | unit=" + " ".join((status.stdout or status.stderr).split())
        detail += " | journal=" + " ".join((journal.stdout or journal.stderr).split())[-2400:]
    fail(f"Timed out waiting for host fixture marker: {path.name}{detail}")


def stop_unit(unit: str) -> None:
    subprocess.run(["/usr/bin/systemctl", "stop", unit], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)


HOST_ASSERTIONS = {
    "HOST-001": ["distinct-service-uids", "distinct-primary-gids", "non-login-service-shells", "least-privilege-primary-and-supplementary-groups", "broker-runtime-groups-restricted"],
    "HOST-002": ["agent-denied-source-store-key-and-executor-socket", "executor-allowed-only-designated-ipc"],
    "HOST-003": ["project-store-peer-uid-verified", "executor-peer-uid-verified", "exactly-one-authorized-workspace-directory-fd-accepted", "scm-rights-workspace-directory-fd-transfer"],
    "HOST-004": ["source-root-and-file-fds-absent-from-executor", "actual-executor-request-handler-child", "source-root-and-file-fds-absent-from-child"],
    "HOST-005": ["landlock-abi-recorded", "landlock-ruleset-applied-before-child-launch", "child-inherited-landlock-restrictions", "child-source-read-denied-by-kernel", "child-authorized-workspace-write-allowed"],
    "HOST-006": ["source-read-denied", "source-write-denied", "sibling-workspace-access-denied", "broker-signing-key-denied", "authorized-executor-ipc-connect", "workspace-read-write"],
    "HOST-007": ["project-store-rejected-symlink", "project-store-rejected-hardlink", "project-store-statx-rejected-bind-mount"],
    "HOST-008": ["workspace-opened-through-authenticated-project-store-fd", "workspace-process-table-started-sandboxed-child-tree", "systemd-scope-stop-terminated-parent-and-grandchild", "parent-and-descendant-pids-reaped", "process-table-recorded-stopped", "scope-cgroup-verified-empty", "workspace-released-after-scope-stop"],
    "HOST-009": ["executor-systemd-restart-recovered-durable-process-history", "broker-systemd-restart-rejected-replayed-request-id"],
    "HOST-010": ["actual-sandbox-preflight-executed", "mandatory-private-users-unavailable", "fail-closed-execution-disabled"],
}


def case_result(test_id: str, fn, environment: dict) -> dict:
    started = datetime.now(timezone.utc).isoformat()
    try:
        output = fn()
        encoded = output.encode("utf-8")
        case_environment = dict(environment)
        evidence = {
            "assertions": HOST_ASSERTIONS[test_id],
            "stdout_sha256": hashlib.sha256(encoded).hexdigest(),
            "stdout_bytes": len(encoded),
            "exit_code": 0,
        }
        if test_id in {"HOST-001", "HOST-005", "HOST-008", "HOST-009"}:
            payload_lines = [line for line in output.splitlines() if line.strip()]
            if not payload_lines:
                fail(f"{test_id} worker emitted no structured evidence.")
            payload = json.loads(payload_lines[-1])
        if test_id == "HOST-001":
            evidence["identity"] = payload
        if test_id == "HOST-008":
            actual_assertions = payload.get("assertions")
            if actual_assertions != HOST_ASSERTIONS[test_id]:
                fail("HOST-008 worker assertions do not match the declared acceptance contract.")
            if payload.get("uid") != environment["service_uids"]["executor"]:
                fail("HOST-008 worker did not execute under the configured Executor UID.")
            evidence["assertions"] = actual_assertions
            evidence["executor_uid"] = payload["uid"]
        if test_id == "HOST-005":
            abi_assertion = next((item for item in payload.get("assertions", []) if item.startswith("landlock-abi=")), None)
            if abi_assertion is None:
                fail("Landlock worker did not emit its kernel ABI evidence.")
            landlock_abi = int(abi_assertion.split("=", 1)[1])
            if landlock_abi < 8:
                fail("Landlock worker reported an ABI below the required version 8.")
            evidence["landlock_abi"] = landlock_abi
            case_environment["landlock_abi"] = landlock_abi
        return {
            "test_id": test_id,
            "status": "PASS",
            "timestamp": started,
            "environment": case_environment,
            "evidence": evidence,
            "reason": "Every declared host acceptance assertion executed successfully in the disposable target-host fixture.",
        }
    except Exception as exc:
        # Preserve actionable diagnostics for the reviewed host acceptance
        # run. The worker operates only on synthetic fixtures; redact host
        # checkout and ephemeral fixture paths before publishing the report.
        detail = str(exc).replace(str(environment.get("fixture", "")), "<fixture>")
        detail = detail.replace(str(EXPECTED_WORKSPACE), "<checkout>")
        detail = " ".join(detail.split())[:1600]
        error_text = f"{type(exc).__name__}:{detail}".encode("utf-8", errors="replace")
        return {
            "test_id": test_id,
            "status": "FAIL",
            "timestamp": started,
            "environment": environment,
            "evidence": {
                "error_type": type(exc).__name__,
                "error_sha256": hashlib.sha256(error_text).hexdigest(),
                "failure_detail": detail or "No exception detail was provided.",
                "exit_code": 1,
            },
            "reason": f"{type(exc).__name__} in the controlled host acceptance assertion; sanitized diagnostic detail is included.",
        }


def run_host_cases(workspace: Path, root: Path, ids: dict, candidate_sha: str) -> list[dict]:
    env_details = {
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "landlock_abi": None,
        "fixture": str(root),
        "runner_uid": pwd.getpwnam(RUNNER_NAME).pw_uid,
        "service_uids": {
            "agent": ids["agent_uid"],
            "executor": ids["executor_uid"],
            "project_store": ids["project_store_uid"],
            "broker": ids["broker_uid"],
        },
        "service_gids": {
            "agent": ids["agent_gid"],
            "executor": ids["executor_gid"],
            "project_store": ids["project_store_gid"],
            "broker": ids["broker_gid"],
        },
        "service_shells": ids["service_shells"],
        "supplementary_group_ids": ids["supplementary_group_ids"],
        "systemd_manager": "system",
        "candidate_sha": candidate_sha,
    }
    cases: list[dict] = []

    def identity():
        return json.dumps({
            "assertions": ["distinct-service-uids", "distinct-primary-gids", "non-login-service-shells", "least-privilege-primary-and-supplementary-groups", "broker-runtime-groups-restricted"],
            "uids": env_details["service_uids"],
            "gids": env_details["service_gids"],
            "service_shells": env_details["service_shells"],
            "supplementary_group_ids": env_details["supplementary_group_ids"],
        }, sort_keys=True)
    cases.append(case_result("HOST-001", identity, env_details))

    def boundaries():
        outputs = [
            run_worker(workspace, root, ids, "nexbridge-agent", "access-agent"),
            run_worker(workspace, root, ids, "nexbridge-executor", "approved-ipc"),
            run_worker(workspace, root, ids, "nexbridge-executor", "access-executor"),
        ]
        return "\n".join(outputs)
    cases.append(case_result("HOST-002", boundaries, env_details))

    def fd_transfer():
        server_user = account("nexbridge-project-store")
        socket_path = root / "fd-transfer-dir" / "fd-transfer.sock"
        unit = start_worker_unit(workspace, root, ids, server_user.pw_name, "fd-server")
        try:
            wait_for_file(socket_path)
            os.chown(socket_path, -1, ids["executor_rpc_gid"])
            os.chmod(socket_path, 0o660)
            client_output = run_worker(workspace, root, ids, "nexbridge-executor", "fd-client")
            return client_output + "\nSCM_RIGHTS server ran under Project Store UID and validated Executor SO_PEERCRED."
        finally:
            stop_unit(unit)
    cases.append(case_result("HOST-003", fd_transfer, env_details))

    def descriptor_boundary():
        source_root_fd = os.open(root / "source", os.O_RDONLY | os.O_DIRECTORY)
        source_file_fd = os.open(root / "source" / "secret.txt", os.O_RDONLY)
        try:
            if not stat.S_ISDIR(os.fstat(source_root_fd).st_mode):
                fail("Root controller did not retain the source-root directory descriptor.")
            if not stat.S_ISREG(os.fstat(source_file_fd).st_mode):
                fail("Root controller did not retain the source-file descriptor.")
            return run_worker(workspace, root, ids, "nexbridge-executor", "source-fd", timeout=45)
        finally:
            os.close(source_file_fd)
            os.close(source_root_fd)
    cases.append(case_result("HOST-004", descriptor_boundary, env_details))

    cases.append(case_result("HOST-005", lambda: run_worker(workspace, root, ids, "nexbridge-executor", "landlock"), env_details))
    cases.append(case_result("HOST-006", lambda: run_worker(workspace, root, ids, "nexbridge-executor", "access-executor"), env_details))

    def mount_crossing():
        store = account("nexbridge-project-store")
        worker = root / "scripts" / "host-acceptance-worker.py"
        shell = (
            "set -e; mount --bind \"$1\" \"$2\"; "
            "set +e; setpriv --reuid=\"$3\" --regid=\"$4\" --init-groups -- "
            "/usr/bin/env LD_LIBRARY_PATH=\"$8\" \"$5\" \"$6\" project-store-mount \"$7\"; status=$?; "
            "umount \"$2\"; exit \"$status\""
        )
        unit = "nexbridge-host-mount-" + secrets.token_hex(5) + ".service"
        command = [
            "/usr/bin/systemd-run", "--system", "--wait", "--pipe", "--collect",
            f"--unit={unit}", "--property=Type=exec", "--property=PrivateMounts=yes",
            "--property=NoNewPrivileges=yes",
            "--property=CapabilityBoundingSet=CAP_SYS_ADMIN CAP_SETUID CAP_SETGID CAP_DAC_OVERRIDE",
            "--property=ProtectSystem=strict", "--property=ProtectHome=yes",
            "--property=PrivateTmp=yes",
            "--property=BindReadOnlyPaths=/tmp/nexbridge-host-venv",
            f"--property=BindReadOnlyPaths={PYTHON_RUNTIME_SOURCE}:{PYTHON_RUNTIME_HOME}",
            "--property=InaccessiblePaths=-/run/user/1000 -/run/dbus/system_bus_socket -/run/systemd/private",
            "--property=RestrictAddressFamilies=AF_UNIX", "--property=PrivateDevices=yes",
            "--property=ProtectKernelTunables=yes", "--property=ProtectKernelModules=yes",
            "--property=ProtectControlGroups=yes", "--property=RestrictSUIDSGID=yes",
            "--property=LockPersonality=yes", "--property=RestrictRealtime=yes",
            "--property=KillMode=control-group", "--property=UMask=0077",
            f"--property=ReadWritePaths={root}", f"--property=WorkingDirectory={root}",
            f"--property=Environment=PYTHONPATH={os.pathsep.join((str(root / 'agent'), str(PYTHON_SITE_PACKAGES)))}",
            f"--property=Environment=PYTHONHOME={PYTHON_RUNTIME_HOME}",
            "--property=Environment=PYTHONDONTWRITEBYTECODE=1",
            f"--property=Environment=HOME={root / 'home-nexbridge-project-store'}",
            f"--property=Environment=NEXBRIDGE_WORKSPACE_GID={ids['workspace_gid']}",
            f"--property=Environment=NEXBRIDGE_PROJECT_WRITE_GID={ids['project_write_gid']}",
            "--", "/usr/bin/bash", "-c", shell, "nexbridge-host-mount",
            str(root / "mount-source"),
            str(root / "project-store-source" / "fixture" / "mounted"),
            str(store.pw_uid),
            str(store.pw_gid),
            str(PYTHON_BIN),
            str(worker),
            str(root),
            str(PYTHON_RUNTIME_HOME / "lib"),
        ]
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=45, check=False)
        except subprocess.TimeoutExpired:
            stop_unit(unit)
            fail("Bind-mount crossing acceptance exceeded its bounded execution timeout.")
        if result.returncode != 0:
            fail(f"Bind-mount crossing acceptance failed ({result.returncode}): {(result.stderr or result.stdout)[-3000:]}")
        return result.stdout

    def unsafe_links():
        return run_worker(workspace, root, ids, "nexbridge-project-store", "project-store-links") + "\n" + mount_crossing()
    cases.append(case_result("HOST-007", unsafe_links, env_details))

    def process_tree_acceptance():
        policy_path = Path("/etc/nexbridge/executor-sandbox.json")
        policy = read_executor_policy(policy_path)
        projects = policy.get("projects") if isinstance(policy, dict) else None
        if not isinstance(projects, list) or not projects or not isinstance(projects[0], str):
            fail("HOST-008 requires at least one project in the installed Executor policy allowlist.")
        project_id = projects[0]
        validate_project_identifier(project_id)

        prepared_output = run_worker(
            workspace,
            root,
            ids,
            RUNNER_NAME,
            "process-tree-prepare",
            extra_env={"NEXBRIDGE_HOST008_PROJECT_ID": project_id},
            timeout=45,
        )
        prepared_lines = [line for line in prepared_output.splitlines() if line.strip()]
        if not prepared_lines:
            fail("HOST-008 Broker worker emitted no workspace identity.")
        prepared = json.loads(prepared_lines[-1])
        if prepared.get("uid") != ids["broker_uid"]:
            fail("HOST-008 workspace creation did not run under the configured Broker UID.")
        bound = prepared.get("workspace")
        expected_workspace_fields = {
            "workspace_id", "project_id", "snapshot_id", "digest",
            "source_generation", "executor_uid",
        }
        if not isinstance(bound, dict) or set(bound) != expected_workspace_fields:
            fail("HOST-008 Broker worker returned invalid Project Store workspace metadata.")
        validate_workspace_identity(bound)
        if bound["project_id"] != project_id or bound["executor_uid"] != ids["executor_uid"]:
            fail("HOST-008 Project Store workspace is not bound to the allowlisted project and Executor UID.")

        executor_environment = {
            "NEXBRIDGE_HOST008_WORKSPACE_ID": bound["workspace_id"],
            "NEXBRIDGE_HOST008_PROJECT_ID": bound["project_id"],
            "NEXBRIDGE_HOST008_SNAPSHOT_ID": bound["snapshot_id"],
            "NEXBRIDGE_HOST008_DIGEST": bound["digest"],
            "NEXBRIDGE_HOST008_SOURCE_GENERATION": bound["source_generation"],
            "NEXBRIDGE_HOST008_EXECUTOR_UID": str(bound["executor_uid"]),
        }
        return run_worker(
            workspace,
            root,
            ids,
            "nexbridge-executor",
            "process-tree",
            extra_env=executor_environment,
            timeout=90,
            no_new_privileges=False,
            allow_sandbox_helper=True,
        )

    cases.append(case_result("HOST-008", process_tree_acceptance, env_details))

    def systemd_recovery():
        executor_unit = start_worker_unit(workspace, root, ids, "nexbridge-executor", "executor-restart")
        executor_started = root / "executor-restart-run" / "started.json"
        executor_recovered = root / "executor-restart-run" / "recovered.json"
        try:
            wait_for_file(executor_started, unit=executor_unit)
            run_checked(["/usr/bin/systemctl", "restart", executor_unit], timeout=30)
            wait_for_file(executor_recovered, unit=executor_unit)
            executor_result = json.loads(executor_recovered.read_text(encoding="utf-8"))
        finally:
            stop_unit(executor_unit)

        broker_unit = start_worker_unit(workspace, root, ids, RUNNER_NAME, "broker-restart")
        broker_started = root / "broker-restart-run" / "first-started"
        broker_recovered = root / "broker-restart-run" / "replay-blocked"
        try:
            wait_for_file(broker_started, unit=broker_unit)
            run_checked(["/usr/bin/systemctl", "restart", broker_unit], timeout=30)
            wait_for_file(broker_recovered, unit=broker_unit)
        finally:
            stop_unit(broker_unit)

        if executor_result.get("status") != "failed" or executor_result.get("exit_code") != 255:
            fail("Executor did not recover the interrupted process as failed after systemd restart.")
        return json.dumps({
            "assertions": [
                "Executor systemd service restart recovered durable process history",
                "Broker systemd service restart rejected a previously claimed request ID",
                "Broker runtime effective UID/GID verified",
                "Broker runtime supplementary groups restricted to approval and Executor IPC",
            ],
            "executor_recovery": executor_result,
            "broker_replay": "blocked",
            "broker_runtime_identity_verified": True,
        }, sort_keys=True)
    cases.append(case_result("HOST-009", systemd_recovery, env_details))

    def fail_closed():
        return run_worker(
            workspace,
            root,
            ids,
            "nexbridge-executor",
            "fail-closed",
            extra_env={"PATH": str(root / "fakebin") + ":/usr/bin:/bin"},
            # Executor must retain its reviewed sudo-to-helper path. The helper
            # applies NoNewPrivileges to the child execution scope.
            no_new_privileges=False,
        )
    cases.append(case_result("HOST-010", fail_closed, env_details))

    return cases


def main() -> int:
    global PYTHON_BIN
    if len(sys.argv) != 4:
        fail("Usage: nexbridge-host-acceptance <exact-workspace> <candidate-sha> <runner-venv-python>")
    workspace, runner, PYTHON_BIN = verify_controller_and_checkout(sys.argv[1], sys.argv[2], sys.argv[3])
    ids = verify_identities()
    root = Path(tempfile.mkdtemp(prefix="nexbridge-host-acceptance.", dir="/run"))
    os.chmod(root, 0o711)
    configure_worker_python(root)
    listeners = []
    try:
        listeners = setup_fixture(root, ids, workspace)
        cases = run_host_cases(workspace, root, ids, sys.argv[2])
        landlock_case = next((item for item in cases if item["test_id"] == "HOST-005"), None)
        landlock_abi = landlock_case.get("evidence", {}).get("landlock_abi") if landlock_case and landlock_case["status"] == "PASS" else None
        report = {
            "schema_version": 1,
            "repository": EXPECTED_REPOSITORY,
            "candidate_sha": sys.argv[2],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "host": {
                "kernel": platform.release(),
                "architecture": platform.machine(),
                "landlock_abi": landlock_abi,
                "root_helper_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            },
            "cases": cases,
        }
        report_path = workspace / REPORT_NAME
        try:
            existing = report_path.lstat()
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if not stat.S_ISREG(existing.st_mode):
                fail("Existing host evidence output is not a regular file.")
            report_path.unlink()
        temporary = workspace / (REPORT_NAME + ".tmp")
        try:
            temporary_info = temporary.lstat()
        except FileNotFoundError:
            temporary_info = None
        if temporary_info is not None:
            if not stat.S_ISREG(temporary_info.st_mode):
                fail("Temporary host evidence output is not a regular file.")
            temporary.unlink()
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o444)
        try:
            os.write(fd, (json.dumps(report, indent=2, sort_keys=True) + "\n").encode("utf-8"))
            os.fsync(fd)
            os.fchown(fd, 0, 0)
            os.fchmod(fd, 0o444)
        finally:
            os.close(fd)
        os.replace(temporary, report_path)
        failures = [item for item in cases if item["status"] != "PASS"]
        print(json.dumps({
            "candidate_sha": sys.argv[2],
            "host_cases": {item["test_id"]: item["status"] for item in cases},
            "report": str(report_path),
            "failures": [item["test_id"] for item in failures],
        }, indent=2, sort_keys=True))
        return 1 if failures else 0
    finally:
        for listener in listeners:
            listener.close()
        # Fixture contents are synthetic and confined to this unique /run path.
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"nexbridge host acceptance controller: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
