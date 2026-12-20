"""Requirement-ID adapters that execute the existing behavioral unittest cases.

These wrappers give the readiness ledger one unique JUnit identity per requirement
without replacing the underlying assertions or treating source inspection as evidence.
"""
import unittest

from test_project_store_service import ProjectStoreUnixServerTest
from test_unix_ipc import UnixIPCTest
from test_workspace_executor_service import WorkspaceExecutorRequestHandlerTests


class ReadinessRequirementMappingTests(unittest.TestCase):
    def _run_existing_case(self, case: unittest.TestCase) -> None:
        result = unittest.TestResult()
        case.run(result)
        self.assertEqual(result.testsRun, 1)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.failures, [])

    def test_os_002_peer_credentials_are_kernel_derived(self) -> None:
        """TEST-ID: OS-002"""
        self._run_existing_case(UnixIPCTest("test_reads_kernel_peer_credentials"))

    def test_run_004_project_store_delivers_bound_workspace_descriptor(self) -> None:
        """TEST-ID: RUN-004"""
        self._run_existing_case(
            ProjectStoreUnixServerTest("test_executor_receives_only_record_bound_workspace_descriptor")
        )

    def test_run_009_executor_rpc_rejects_legacy_path_fields(self) -> None:
        """TEST-ID: RUN-009"""
        self._run_existing_case(
            WorkspaceExecutorRequestHandlerTests("test_real_unix_socket_fails_closed_on_legacy_path_fields")
        )

    def test_base_004_project_allowlist_rejects_ungranted_projects(self) -> None:
        """TEST-ID: BASE-004"""
        self._run_existing_case(
            ProjectStoreUnixServerTest("test_rejects_project_outside_explicit_allowlist")
        )

    def test_iso_001_workspace_uses_distinct_snapshot_and_source_inodes(self) -> None:
        """TEST-ID: ISO-001"""
        from test_project_store import ProjectStoreSnapshotTest
        self._run_existing_case(
            ProjectStoreSnapshotTest("test_snapshot_and_workspace_files_use_distinct_inodes")
        )

    def test_iso_004_snapshot_rejects_symlink_and_hardlink_inputs(self) -> None:
        """TEST-ID: ISO-004"""
        from test_project_store import ProjectStoreSnapshotTest
        self._run_existing_case(
            ProjectStoreSnapshotTest("test_rejects_symlink_and_hardlink_inputs")
        )

    def test_auth_004_stop_grant_is_bound_to_workspace_and_exact_process(self) -> None:
        """TEST-ID: AUTH-004"""
        from test_workspace_process_stop_approval import WorkspaceProcessStopApprovalTests
        self._run_existing_case(
            WorkspaceProcessStopApprovalTests("test_stop_grant_is_bound_to_workspace_and_exact_process")
        )

    def test_proc_003_process_listing_is_workspace_bound(self) -> None:
        """TEST-ID: PROC-003"""
        from test_workspace_process_table import WorkspaceProcessTableTests
        self._run_existing_case(
            WorkspaceProcessTableTests("test_start_read_and_list_are_bound_to_workspace_identity")
        )
