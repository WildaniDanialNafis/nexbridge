import asyncio
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from nexbridge_agent.agent import (
    build_script_command,
    create_folder,
    detect_framework,
    detect_package_manager,
    list_folders,
    list_projects,
    project_directory,
    ProcessManager,
    parse_terminal_command,
    normalize_pasted_shell_script,
)


class FolderOperationsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()

    def tearDown(self):
        self.temp.cleanup()

    def test_lists_directories_only(self):
        (self.root / "alpha").mkdir()
        (self.root / "notes.txt").write_text("hello")
        self.assertEqual(list_folders(self.root), [{"name": "alpha"}])

    def test_creates_folder(self):
        target = create_folder(self.root, "new-project")
        self.assertTrue(target.is_dir())
        self.assertEqual(target.parent, self.root)

    def test_rejects_traversal(self):
        for name in ("../outside", "/tmp/escape", "..", ""):
            with self.subTest(name=name), self.assertRaises(ValueError):
                create_folder(self.root, name)

    def test_rejects_duplicate(self):
        create_folder(self.root, "already-here")
        with self.assertRaises(FileExistsError):
            create_folder(self.root, "already-here")


class ProjectDiscoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()

    def tearDown(self):
        self.temp.cleanup()

    def make_project(self, name="demo", scripts=None, dependencies=None):
        path = self.root / name
        path.mkdir()
        (path / "package.json").write_text(json.dumps({
            "name": name,
            "scripts": scripts if scripts is not None else {"dev": "next dev", "build": "next build"},
            "dependencies": dependencies if dependencies is not None else {"next": "16.0.0"},
        }))
        return path

    def test_discovers_package_projects_and_scripts(self):
        self.make_project("birthday-card")
        (self.root / "ordinary-folder").mkdir()
        (self.root / "not-project.txt").write_text("x")
        projects = list_projects(self.root)
        self.assertEqual([p["name"] for p in projects], ["birthday-card"])
        self.assertEqual([s["name"] for s in projects[0]["scripts"]], ["dev", "build"])
        self.assertEqual(projects[0]["framework"], "Next.js")
        self.assertEqual(projects[0]["package_manager"], "npm")

    def test_detects_package_manager(self):
        path = self.make_project()
        (path / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'")
        self.assertEqual(detect_package_manager(path), "pnpm")
        (path / "bun.lock").write_text("lock")
        self.assertEqual(detect_package_manager(path), "bun")

    def test_uses_package_manager_field_when_no_lockfile_exists(self):
        path = self.make_project()
        (path / "package.json").write_text(json.dumps({"packageManager": "pnpm@10.0.0", "scripts": {"dev": "vite"}}))
        self.assertEqual(detect_package_manager(path, json.loads((path / "package.json").read_text())), "pnpm")

    def test_project_must_be_immediate_child(self):
        nested = self.root / "outer" / "inner"
        nested.mkdir(parents=True)
        (nested / "package.json").write_text('{"scripts":{"dev":"x"}}')
        with self.assertRaises(ValueError):
            project_directory(self.root, "outer/inner")

    def test_rejects_symlink_project(self):
        real = self.make_project("real")
        (self.root / "alias").symlink_to(real, target_is_directory=True)
        with self.assertRaises(ValueError):
            project_directory(self.root, "alias")

    def test_only_known_script_can_be_commanded(self):
        with self.assertRaises(ValueError):
            build_script_command("npm", "dev; rm -rf ~")
        with patch("nexbridge_agent.agent.shutil.which", return_value="/usr/bin/npm"):
            self.assertEqual(build_script_command("npm", "dev"), ["/usr/bin/npm", "run", "dev"])

    def test_detect_framework_fallback(self):
        self.assertEqual(detect_framework({"dependencies": {"vite": "6"}}), "Vite")
        self.assertEqual(detect_framework({"dependencies": {}}), "Node.js")


class CommandConsoleValidationTest(unittest.TestCase):
    def test_accepts_project_scoped_git_and_package_commands(self):
        argv, command, mutating = parse_terminal_command("git status")
        self.assertEqual(Path(argv[0]).name, "git")
        self.assertEqual(command, "git status")
        self.assertFalse(mutating)
        argv, command, mutating = parse_terminal_command("npm run dev")
        self.assertEqual(Path(argv[0]).name, "npm")
        self.assertTrue(mutating)
        self.assertEqual(command, "npm run dev")
        argv, _, mutating = parse_terminal_command("git pull origin main")
        self.assertEqual(argv[1:3], ["pull", "--ff-only"])
        self.assertTrue(mutating)

    def test_rejects_shell_chaining_and_redirection(self):
        for command in ("git status && cat .env", "git status; rm -rf .", "git status | head", "cat .env > output.txt"):
            with self.subTest(command=command), self.assertRaises(ValueError):
                parse_terminal_command(command)

    def test_rejects_path_traversal_and_dangerous_git_flags(self):
        for command in ("cat ../../.ssh/id_rsa", "git push --force", "git pull -r origin main", "git reset --hard", "git clean -fd"):
            with self.subTest(command=command), self.assertRaises(ValueError):
                parse_terminal_command(command)

    def test_rejects_unknown_shell_command(self):
        with self.assertRaises(ValueError):
            parse_terminal_command("bash -lc whoami")


class PastedShellScriptTest(unittest.TestCase):
    def test_accepts_multiple_lines_chaining_pipe_and_redirect(self):
        script = """printf 'one\\n' &&
printf 'two\\n' | tr a-z A-Z;
printf 'three\\n' > result.txt"""
        normalized = normalize_pasted_shell_script(script)
        self.assertIn("&&", normalized)
        self.assertIn("|", normalized)
        self.assertIn(">", normalized)
        self.assertEqual(len(normalized.splitlines()), 3)

    def test_strips_markdown_fence_and_copied_terminal_prompts(self):
        pasted = """```bash
nafis@nafis:~/Downloads/project$ git pull
nafis@nafis:~/Downloads/project$ npm install
```"""
        normalized = normalize_pasted_shell_script(pasted)
        self.assertEqual(normalized, "git pull\nnpm install")

    def test_rejects_empty_nul_and_oversized_script(self):
        for value in ("", "  \n", "echo ok\x00", "x" * 16001):
            with self.subTest(value=value[:20]), self.assertRaises(ValueError):
                normalize_pasted_shell_script(value)


class ProcessManagerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.project = self.root / "sample-app"
        self.project.mkdir()
        (self.project / "package.json").write_text(json.dumps({
            "name": "sample-app",
            "scripts": {"dev": "long-running", "build": "quick-task"},
        }))
        fake_npm = self.bin / "npm"
        fake_npm.write_text(
            "#!/usr/bin/env python3\n"
            "import sys, time\n"
            "print('fake npm:', ' '.join(sys.argv[1:]), flush=True)\n"
            "if len(sys.argv) > 2 and sys.argv[2] == 'dev': time.sleep(60)\n"
            "else: print('task complete', flush=True)\n"
        )
        fake_npm.chmod(0o755)
        self.old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = f"{self.bin}:{self.old_path}"
        self.manager = ProcessManager(self.root, require_local_approval=False, sandbox_required=False, execution_mode="development")

    async def asyncTearDown(self):
        await self.manager.shutdown()
        os.environ["PATH"] = self.old_path
        self.temp.cleanup()

    async def test_production_mode_blocks_every_direct_subprocess_entrypoint(self):
        manager = ProcessManager(
            self.root,
            require_local_approval=False,
            sandbox_required=False,
            execution_mode="production",
        )
        manager.approval_gate.approve = AsyncMock(return_value=True)
        (self.project / ".git").mkdir()
        with self.assertRaisesRegex(RuntimeError, "isolated Broker/Executor"):
            await manager.start("sample-app", "build", require_local_approval=False)
        with self.assertRaisesRegex(RuntimeError, "isolated Broker/Executor"):
            await manager.git_status("sample-app")
        with self.assertRaisesRegex(RuntimeError, "isolated Broker/Executor"):
            await manager.git_action("sample-app", "branch_list", approved=False)
        with self.assertRaisesRegex(RuntimeError, "isolated Broker/Executor"):
            await manager.start_terminal("sample-app", "npm run build", approved=True)
        with self.assertRaisesRegex(ValueError, "Git Manager"):
            await manager.start_terminal("sample-app", "git push", approved=True)
        with self.assertRaisesRegex(RuntimeError, "isolated Broker/Executor"):
            await manager.start_shell_script("sample-app", "echo blocked", approved=True)
        manager.approval_gate.approve.assert_not_awaited()
        await manager.shutdown()

    async def test_production_direct_launcher_stays_blocked_with_complete_broker_config(self):
        manager = ProcessManager(
            self.root, require_local_approval=True, sandbox_required=False,
            execution_mode="production", broker_socket_name="@nexbridge-owner-broker-test",
            broker_uid=os.getuid(), broker_projects={"sample-app"},
        )
        with patch("nexbridge_agent.agent.asyncio.create_subprocess_exec", new=AsyncMock()) as launch:
            with self.assertRaisesRegex(RuntimeError, "Direct Agent subprocess execution is disabled"):
                await manager._launch(
                    "sample-app", ["/usr/bin/true"], "/usr/bin/true",
                    "terminal", "terminal", "command-console",
                )
            launch.assert_not_awaited()
        await manager.shutdown()

    async def test_production_process_listing_fails_closed_without_project_allowlist(self):
        manager = ProcessManager(
            self.root, require_local_approval=True, sandbox_required=False,
            execution_mode="production", broker_socket_name="@nexbridge-owner-broker-test",
            broker_uid=os.getuid(), broker_projects=set(),
        )
        websocket = RecordingWebSocket()
        manager.set_websocket(websocket)
        with patch("nexbridge_agent.agent.request_process_rpc", new=AsyncMock()) as request:
            await manager.handle(json.dumps({"type": "list_processes", "request_id": "empty-allowlist-list"}))
            request.assert_not_awaited()
        self.assertTrue(any(
            item.get("type") == "error" and "explicit Broker project allowlist" in item.get("message", "")
            for item in websocket.messages
        ))
        await manager.shutdown()

    async def test_production_package_script_uses_broker_rpc_and_streams_executor_output(self):
        manager = ProcessManager(
            self.root, require_local_approval=True, sandbox_required=False,
            execution_mode="production", broker_socket_name="@nexbridge-owner-broker-test",
            broker_uid=os.getuid(),
        )
        websocket = RecordingWebSocket()
        manager.set_websocket(websocket)

        async def broker_rpc(**kwargs):
            if kwargs["action"] == "start":
                return {"ok": True, "process_id": "executor-process-identifier-1234",
                    "status": "running", "pid": 4321}
            if kwargs["action"] == "read":
                return {"ok": True, "status": "completed", "exit_code": 0,
                    "lines": [{"sequence": 1, "line": "isolated output"}]}
            raise AssertionError(kwargs["action"])

        with patch("nexbridge_agent.agent.request_process_rpc", side_effect=broker_rpc) as request:
            record = await manager.start("sample-app", "build", request_id="isolated-start-1")
            await asyncio.wait_for(record.poller, timeout=2)
            self.assertEqual(record.status, "completed")
            self.assertEqual(record.exit_code, 0)
            self.assertEqual(list(record.output), ["isolated output"])
            self.assertEqual([call.kwargs["action"] for call in request.await_args_list], ["start", "read"])
            self.assertTrue(any(item["type"] == "process_started" for item in websocket.messages))
            self.assertTrue(any(item.get("line") == "isolated output" for item in websocket.messages))
            self.assertFalse(any("grant" in item for item in websocket.messages))
        await manager.shutdown()

    async def test_production_process_listing_uses_only_configured_broker_projects(self):
        manager = ProcessManager(
            self.root, require_local_approval=True, sandbox_required=False,
            execution_mode="production", broker_socket_name="@nexbridge-owner-broker-test",
            broker_uid=os.getuid(), broker_projects={"sample-app"},
        )
        extra_project = self.root / "not-granted"
        extra_project.mkdir()
        (extra_project / "package.json").write_text('{"scripts":{"dev":"blocked"}}')
        websocket = RecordingWebSocket()
        read_calls = 0

        async def broker_rpc(**kwargs):
            nonlocal read_calls
            if kwargs["action"] == "list":
                self.assertEqual(kwargs["project"], "sample-app")
                return {"ok": True, "processes": [{
                    "process_id": "executor-process-identifier-5678",
                    "project": "sample-app", "pid": 4321, "status": "running",
                    "script": "dev", "package_manager": "npm", "exit_code": None,
                }]}
            if kwargs["action"] == "read":
                read_calls += 1
                if read_calls == 1:
                    return {"ok": True, "status": "running", "exit_code": None,
                        "lines": [{"sequence": 1, "line": "retained executor output"}],
                        "next_sequence": 1, "truncated": False}
                return {"ok": True, "status": "completed", "exit_code": 0, "lines": []}
            raise AssertionError(kwargs["action"])

        manager.set_websocket(websocket)
        with patch("nexbridge_agent.agent.request_process_rpc", side_effect=broker_rpc) as request:
            await manager.handle(json.dumps({"type": "list_processes", "request_id": "isolated-list-1"}))
            record = manager.remote_processes["executor-process-identifier-5678"]
            self.assertEqual(record.script, "dev")
            self.assertEqual(record.package_manager, "npm")
            await asyncio.wait_for(record.poller, timeout=2)
            self.assertTrue(any(item["type"] == "processes_list" for item in websocket.messages))
            self.assertEqual([call.kwargs["action"] for call in request.await_args_list], ["list", "read", "read"])
            replayed = [item for item in websocket.messages if item.get("type") == "process_log"]
            self.assertEqual(len(replayed), 1)
            self.assertEqual(replayed[0]["line"], "retained executor output")
            self.assertIs(replayed[0].get("replay"), True)
        await manager.shutdown()

    async def test_production_terminal_one_shot_uses_broker_and_can_be_restarted(self):
        manager = ProcessManager(
            self.root, require_local_approval=True, sandbox_required=False,
            execution_mode="production", broker_socket_name="@nexbridge-owner-broker-test",
            broker_uid=os.getuid(), broker_projects={"sample-app"},
        )
        websocket = RecordingWebSocket()
        manager.set_websocket(websocket)
        response = {"ok": True, "exit_code": 0, "output": "terminal-ok\n", "timed_out": False}

        with patch("nexbridge_agent.agent.request_execution", new=AsyncMock(return_value=response)) as request:
            record = await manager.start_terminal("sample-app", "pwd", approved=False, request_id="terminal-one-shot")
            self.assertEqual(record.kind, "terminal")
            self.assertEqual(record.status, "completed")
            self.assertEqual(record.raw_command, "pwd")
            self.assertEqual(request.await_args.kwargs["operation"], "command_console")
            self.assertNotIn("grant", request.await_args.kwargs)
            restarted = await manager.restart(record.process_id, request_id="terminal-restart", approved=True)
            self.assertEqual(request.await_count, 2)
            self.assertNotEqual(record.process_id, restarted.process_id)
            self.assertEqual(request.await_args_list[1].kwargs["request_id"], "terminal-restart:start")
            self.assertTrue(any(item.get("line") == "terminal-ok" for item in websocket.messages))
        await manager.shutdown()

    async def test_production_bash_script_uses_broker_one_shot_approval(self):
        manager = ProcessManager(
            self.root, require_local_approval=True, sandbox_required=False,
            execution_mode="production", broker_socket_name="@nexbridge-owner-broker-test",
            broker_uid=os.getuid(), broker_projects={"sample-app"},
        )
        with patch("nexbridge_agent.agent.request_execution", new=AsyncMock(return_value={
            "ok": True, "exit_code": 0, "output": "broker-bash-ok\n", "timed_out": False,
        })) as request:
            record = await manager.start_shell_script(
                "sample-app", "printf 'broker-bash-ok'", approved=True,
                request_id="bash-one-shot",
            )
            self.assertEqual(record.kind, "shell")
            self.assertEqual(record.status, "completed")
            self.assertEqual(request.await_args.kwargs["operation"], "bash_script")
            self.assertEqual(request.await_args.kwargs["argv"][-1], "printf 'broker-bash-ok'")
        await manager.shutdown()

    async def test_production_git_status_and_mutations_use_broker(self):
        (self.project / ".git").mkdir()
        manager = ProcessManager(
            self.root, require_local_approval=True, sandbox_required=False,
            execution_mode="production", broker_socket_name="@nexbridge-owner-broker-test",
            broker_uid=os.getuid(), broker_projects={"sample-app"},
        )
        websocket = RecordingWebSocket()
        manager.set_websocket(websocket)
        status_output = "## main...origin/main [ahead 2, behind 1]\n M README.md\n?? notes.txt\n"

        async def broker_execution(**kwargs):
            if kwargs["operation"] == "command_console":
                return {"ok": True, "exit_code": 0, "output": status_output, "timed_out": False}
            if kwargs["operation"] == "git_push":
                return {"ok": True, "exit_code": 0, "output": "pushed", "timed_out": False}
            raise AssertionError(kwargs["operation"])

        with patch("nexbridge_agent.agent.request_execution", side_effect=broker_execution) as request:
            await manager.git_status("sample-app", request_id="git-status-1")
            status = next(item for item in websocket.messages if item["type"] == "git_status")
            self.assertEqual(status["branch"], "main")
            self.assertEqual(status["upstream"], "origin/main")
            self.assertEqual(status["ahead"], 2)
            self.assertEqual(status["behind"], 1)
            self.assertEqual(status["modified"], ["README.md"])
            self.assertEqual(status["untracked"], ["notes.txt"])
            await manager.git_action("sample-app", "push", approved=True, branch="main", request_id="git-push-1")
            self.assertEqual([call.kwargs["operation"] for call in request.await_args_list], ["command_console", "git_push"])
            self.assertTrue(any(item.get("action") == "push" and item["type"] == "git_result" for item in websocket.messages))
        await manager.shutdown()

    async def test_production_restart_uses_separate_broker_stop_and_start_approvals(self):
        manager = ProcessManager(
            self.root, require_local_approval=True, sandbox_required=False,
            execution_mode="production", broker_socket_name="@nexbridge-owner-broker-test",
            broker_uid=os.getuid(),
        )
        calls = []
        request_ids = []

        async def broker_rpc(**kwargs):
            calls.append(kwargs["action"])
            request_ids.append(kwargs["request_id"])
            if kwargs["action"] == "start":
                return {"ok": True, "process_id": f"executor-process-identifier-{len(calls)}",
                    "status": "running", "pid": 4321}
            if kwargs["action"] == "stop":
                return {"ok": True, "status": "stopped", "exit_code": -15}
            if kwargs["action"] == "read":
                return {"ok": True, "status": "running", "exit_code": None, "lines": []}
            raise AssertionError(kwargs["action"])

        with patch("nexbridge_agent.agent.request_process_rpc", side_effect=broker_rpc):
            record = await manager.start("sample-app", "dev", request_id="isolated-restart-start")
            if record.poller:
                record.poller.cancel()
                await asyncio.gather(record.poller, return_exceptions=True)
            restarted = await manager.restart(record.process_id, request_id="isolated-restart")
            self.assertEqual(calls, ["start", "stop", "start"])
            self.assertEqual(request_ids[1], "isolated-restart:stop")
            self.assertEqual(request_ids[2], "isolated-restart:start")
            self.assertNotEqual(record.process_id, restarted.process_id)
        await manager.shutdown()

    async def test_runs_package_script_and_captures_output(self):
        record = await self.manager.start("sample-app", "build")
        await asyncio.wait_for(record.watcher, timeout=5)
        self.assertEqual(record.status, "completed")
        self.assertEqual(record.exit_code, 0)
        self.assertTrue(any("fake npm: run build" in line for line in record.output))

    async def test_stops_long_running_process(self):
        record = await self.manager.start("sample-app", "dev")
        self.assertEqual(record.status, "running")
        await self.manager.stop(record.process_id)
        if record.watcher:
            await asyncio.wait_for(record.watcher, timeout=5)
        self.assertEqual(record.status, "stopped")

    async def test_host_approval_result_is_forwarded_to_remote_audit(self):
        manager = ProcessManager(self.root, require_local_approval=True, sandbox_required=False, execution_mode="development")
        websocket = RecordingWebSocket()
        manager.set_websocket(websocket)
        manager.approval_gate.approve = AsyncMock(return_value=True)
        await manager._approve_local(
            "sample-app",
            "Bash script",
            "printf safe",
            request_id="approval-remote-1",
            operator_email="owner@example.com",
        )
        event = websocket.messages[-1]
        self.assertEqual(event["type"], "audit_event")
        self.assertEqual(event["event"], "local_approval_result")
        self.assertTrue(event["approved"])
        self.assertEqual(event["request_id"], "approval-remote-1")
        self.assertEqual(event["operator_email"], "owner@example.com")
        self.assertEqual(len(event["command_sha256"]), 64)

    async def test_host_approval_denial_is_forwarded_to_remote_audit(self):
        manager = ProcessManager(self.root, require_local_approval=True, sandbox_required=False, execution_mode="development")
        websocket = RecordingWebSocket()
        manager.set_websocket(websocket)
        manager.approval_gate.approve = AsyncMock(return_value=False)
        with self.assertRaisesRegex(ValueError, "Persetujuan lokal ditolak"):
            await manager._approve_local(
                "sample-app",
                "Bash script",
                "printf blocked",
                request_id="approval-denied-1",
                operator_email="owner@example.com",
            )
        event = websocket.messages[-1]
        self.assertEqual(event["type"], "audit_event")
        self.assertFalse(event["approved"])
        self.assertEqual(event["request_id"], "approval-denied-1")

    async def test_list_processes_replays_completed_process_output(self):
        record = await self.manager.start("sample-app", "build")
        await asyncio.wait_for(record.watcher, timeout=5)
        self.assertEqual(record.status, "completed")

        websocket = RecordingWebSocket()
        self.manager.set_websocket(websocket)
        await self.manager.handle(json.dumps({"type": "list_processes", "request_id": "history-1"}))

        self.assertEqual(websocket.messages[0]["type"], "processes_list")
        self.assertEqual(websocket.messages[0]["request_id"], "history-1")
        replayed = [
            message for message in websocket.messages
            if message["type"] == "process_log" and message.get("process_id") == record.process_id
        ]
        self.assertTrue(replayed)
        self.assertTrue(all(message.get("replay") is True for message in replayed))
        self.assertTrue(any("fake npm: run build" in message["line"] for message in replayed))


    async def test_command_console_requires_approval_for_package_scripts(self):
        with self.assertRaises(ValueError):
            await self.manager.start_terminal("sample-app", "npm run build", approved=False)
        record = await self.manager.start_terminal("sample-app", "npm run build", approved=True)
        await asyncio.wait_for(record.watcher, timeout=5)
        self.assertEqual(record.kind, "terminal")
        self.assertEqual(record.status, "completed")
        self.assertTrue(any("fake npm: run build" in line for line in record.output))

    async def test_command_console_can_manage_a_long_running_command(self):
        record = await self.manager.start_terminal("sample-app", "npm run dev", approved=True)
        self.assertEqual(record.status, "running")
        await self.manager.stop(record.process_id)
        if record.watcher:
            await asyncio.wait_for(record.watcher, timeout=5)
        self.assertEqual(record.status, "stopped")

    async def test_pasted_bash_script_runs_multiple_commands_and_chaining(self):
        script = "printf 'step-one\\n'\nprintf 'step-two\\n' && printf 'step-three\\n' | tr a-z A-Z"
        record = await self.manager.start_shell_script("sample-app", script, approved=True)
        await asyncio.wait_for(record.watcher, timeout=5)
        self.assertEqual(record.kind, "shell")
        self.assertEqual(record.status, "completed")
        output = "\n".join(record.output)
        self.assertIn("step-one", output)
        self.assertIn("step-two", output)
        self.assertIn("STEP-THREE", output)

    async def test_pasted_bash_script_requires_approval(self):
        with self.assertRaises(ValueError):
            await self.manager.start_shell_script("sample-app", "pwd && ls", approved=False)

    async def test_pasted_bash_script_process_can_be_stopped(self):
        record = await self.manager.start_shell_script("sample-app", "sleep 60", approved=True)
        self.assertEqual(record.kind, "shell")
        self.assertEqual(record.status, "running")
        await self.manager.stop(record.process_id)
        if record.watcher:
            await asyncio.wait_for(record.watcher, timeout=5)
        self.assertEqual(record.status, "stopped")


class RecordingWebSocket:
    def __init__(self):
        self.messages = []

    async def send(self, payload):
        self.messages.append(json.loads(payload))


class GitManagerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "git-app"
        self.project.mkdir()
        (self.project / "package.json").write_text(json.dumps({"name": "git-app", "scripts": {"dev": "next dev"}}))
        subprocess.run(["git", "init", "-q"], cwd=self.project, check=True)
        subprocess.run(["git", "config", "user.name", "NexBridge Test"], cwd=self.project, check=True)
        subprocess.run(["git", "config", "user.email", "nexbridge-test@example.invalid"], cwd=self.project, check=True)
        (self.project / "README.md").write_text("baseline\n")
        subprocess.run(["git", "add", "README.md"], cwd=self.project, check=True)
        subprocess.run(["git", "commit", "-qm", "initial"], cwd=self.project, check=True)
        self.manager = ProcessManager(self.root, require_local_approval=False, sandbox_required=False, execution_mode="development")
        self.ws = RecordingWebSocket()
        self.manager.set_websocket(self.ws)

    async def asyncTearDown(self):
        await self.manager.shutdown()
        self.temp.cleanup()

    async def test_reads_local_repository_status(self):
        await self.manager.git_status("git-app", "status-1")
        result = self.ws.messages[-1]
        self.assertEqual(result["type"], "git_status")
        self.assertTrue(result["is_git"])
        self.assertTrue(result["branch"])
        self.assertTrue(any("initial" in line for line in result["recent_commits"]))

    async def test_git_mutation_requires_approval(self):
        with self.assertRaises(ValueError):
            await self.manager.git_action("git-app", "stage_all", approved=False)
        with self.assertRaises(ValueError):
            await self.manager.git_action("git-app", "pull", approved=True, branch="--force")

    async def test_stage_all_returns_result_and_updated_status(self):
        (self.project / "new-file.txt").write_text("new\n")
        await self.manager.git_action("git-app", "stage_all", approved=True, request_id="stage-1")
        result = next(message for message in self.ws.messages if message.get("type") == "git_result")
        self.assertTrue(result["success"])
        status = self.ws.messages[-1]
        self.assertEqual(status["type"], "git_status")
        self.assertIn("new-file.txt", status["staged"])

    async def test_sanitizes_credentials_in_remote_url(self):
        subprocess.run(["git", "remote", "add", "origin", "https://alice:topsecret@github.com/example/repo.git"], cwd=self.project, check=True)
        subprocess.run(["git", "remote", "add", "upstream", "https://ghp_private-token@github.com/example/upstream.git"], cwd=self.project, check=True)
        await self.manager.git_status("git-app")
        remotes = self.ws.messages[-1]["remotes"]
        urls = [remote["url"] for remote in remotes]
        self.assertTrue(all("topsecret" not in url and "ghp_private-token" not in url for url in urls))
        self.assertTrue(all("***@" in url for url in urls))


if __name__ == "__main__":
    unittest.main()
