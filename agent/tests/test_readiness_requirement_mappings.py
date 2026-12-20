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

    def test_auth_001_grant_binds_operation_and_exact_argv(self) -> None:
        """TEST-ID: AUTH-001"""
        from test_approval_protocol import ApprovalRequestTest
        self._run_existing_case(ApprovalRequestTest("test_binds_request_to_project_operation_and_exact_argv"))

    def test_auth_005_signed_grant_rejects_tampering(self) -> None:
        """TEST-ID: AUTH-005"""
        from test_approval_protocol import Ed25519GrantAuthorityTest
        self._run_existing_case(Ed25519GrantAuthorityTest("test_wrong_public_key_and_tampering_are_rejected"))

    def test_auth_006_one_time_grant_cannot_be_replayed(self) -> None:
        """TEST-ID: AUTH-006"""
        from test_approval_protocol import OneTimeGrantRegistryTest
        self._run_existing_case(OneTimeGrantRegistryTest("test_grant_is_bound_to_exact_request_and_consumed_once"))

    def test_auth_007_expired_grant_is_rejected(self) -> None:
        """TEST-ID: AUTH-007"""
        from test_approval_protocol import OneTimeGrantRegistryTest
        self._run_existing_case(OneTimeGrantRegistryTest("test_expired_grant_is_rejected_and_removed"))

    def test_iso_003_hardlinked_source_inputs_are_rejected(self) -> None:
        """TEST-ID: ISO-003"""
        from test_project_store import ProjectStoreSnapshotTest
        self._run_existing_case(ProjectStoreSnapshotTest("test_rejects_symlink_and_hardlink_inputs"))

    def test_iso_005_special_files_are_rejected(self) -> None:
        """TEST-ID: ISO-005"""
        from test_project_store import ProjectStoreSnapshotTest
        self._run_existing_case(ProjectStoreSnapshotTest("test_rejects_special_files"))

    def test_iso_006_non_normalized_paths_are_rejected(self) -> None:
        """TEST-ID: ISO-006"""
        from test_project_store import ProjectStoreSnapshotTest
        self._run_existing_case(ProjectStoreSnapshotTest("test_rejects_non_normalized_unicode_path_names"))

    def test_iso_008_snapshot_resource_limits_are_enforced(self) -> None:
        """TEST-ID: ISO-008"""
        from test_project_store import ProjectStoreSnapshotTest
        self._run_existing_case(ProjectStoreSnapshotTest("test_rejects_file_and_total_size_limits"))

    def test_iso_009_source_mutation_during_snapshot_is_rejected(self) -> None:
        """TEST-ID: ISO-009"""
        from test_project_store import ProjectStoreSnapshotTest
        self._run_existing_case(ProjectStoreSnapshotTest("test_rejects_source_mutation_during_snapshot"))

    def test_os_003_wrong_peer_uid_is_rejected(self) -> None:
        """TEST-ID: OS-003"""
        self._run_existing_case(UnixIPCTest("test_rejects_wrong_peer_uid"))

    def test_proc_004_stop_requires_workspace_process_bound_grant(self) -> None:
        """TEST-ID: PROC-004"""
        from test_workspace_process_stop_approval import WorkspaceProcessStopApprovalTests
        self._run_existing_case(WorkspaceProcessStopApprovalTests("test_stop_grant_is_bound_to_workspace_and_exact_process"))

    def test_proc_007_process_output_ring_buffer_is_bounded(self) -> None:
        """TEST-ID: PROC-007"""
        from test_workspace_process_table import WorkspaceProcessTableTests
        self._run_existing_case(WorkspaceProcessTableTests("test_output_ring_buffer_is_bounded_and_reports_truncation"))
