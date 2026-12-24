"""Requirement-ID adapters that execute the existing behavioral unittest cases.

These wrappers give the readiness ledger one unique JUnit identity per requirement
without replacing the underlying assertions or treating source inspection as evidence.
"""
import unittest

from test_project_store_service import ProjectStoreUnixServerTest
from test_unix_ipc import UnixIPCTest
from test_workspace_executor_service import WorkspaceExecutorRequestHandlerTests
from test_project_store_publication import ProjectStorePublicationTests


class ReadinessRequirementMappingTests(unittest.TestCase):
    def _run_existing_case(self, case: unittest.TestCase) -> None:
        result = unittest.TestResult()
        case.run(result)
        self.assertEqual(result.testsRun, 1)
        self.assertEqual(result.errors, [])
        self.assertEqual(result.failures, [])
        self.assertEqual(result.skipped, [])
        self.assertEqual(result.expectedFailures, [])
        self.assertEqual(result.unexpectedSuccesses, [])

    def _run_case(self, module: str, class_name: str, method: str) -> None:
        import importlib
        case_class = getattr(importlib.import_module(module), class_name)
        self._run_existing_case(case_class(method))
    def test_readiness_adapter_rejects_skipped_underlying_test(self) -> None:
        class SkippedCase(unittest.TestCase):
            @unittest.skip("regression fixture")
            def test_skipped(self) -> None:
                self.fail("A skipped test must never be treated as passing")

        with self.assertRaises(AssertionError):
            self._run_existing_case(SkippedCase("test_skipped"))

    def test_os_002_peer_credentials_are_kernel_derived(self) -> None:
        """TEST-ID: OS-002"""
        self._run_existing_case(UnixIPCTest("test_reads_kernel_peer_credentials"))
        self._run_existing_case(
            WorkspaceExecutorRequestHandlerTests("test_real_unix_socket_rejects_kernel_peer_with_unconfigured_uid")
        )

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

    def test_run_009_executor_rpc_rejects_invalid_schema_matrix(self) -> None:
        """TEST-ID: RUN-009"""
        self._run_existing_case(
            WorkspaceExecutorRequestHandlerTests("test_rejects_unknown_missing_and_mistyped_workspace_rpc_fields")
        )
        self._run_existing_case(
            UnixIPCTest("test_rejects_oversized_frame_before_reading_payload")
        )

    def test_e2e_010_publication_crash_recovery_boundaries(self) -> None:
        """TEST-ID: E2E-010"""
        self._run_existing_case(
            ProjectStorePublicationTests("test_rec_006_execution_crash_preserves_workspace_and_recovery_identity")
        )
        self._run_existing_case(
            ProjectStorePublicationTests("test_rec_007_crash_during_publication_recovers_atomic_directory_state")
        )
        self._run_existing_case(
            ProjectStorePublicationTests("test_rec_008_lost_publication_ack_does_not_publish_twice")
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
        self._run_existing_case(
            ProjectStoreSnapshotTest("test_rejects_symlinked_directory_without_scanning_its_target")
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
        self._run_existing_case(ProjectStoreSnapshotTest("test_rejects_socket_files_as_special_entries"))

    def test_iso_006_non_normalized_paths_are_rejected(self) -> None:
        """TEST-ID: ISO-006"""
        from test_project_store import ProjectStoreSnapshotTest
        self._run_existing_case(ProjectStoreSnapshotTest("test_rejects_invalid_project_and_snapshot_identifiers"))
        self._run_existing_case(ProjectStoreSnapshotTest("test_rejects_non_normalized_unicode_path_names"))

    def test_iso_007_mount_crossings_are_rejected(self) -> None:
        """TEST-ID: ISO-007"""
        from test_project_store import ProjectStoreSnapshotTest
        self._run_existing_case(
            ProjectStoreSnapshotTest("test_rejects_bind_mount_crossing_inside_source_project")
        )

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

    def test_production_entrypoint_starts_isolated_services(self) -> None:
        """TEST-ID: RUN-001"""
        self._run_case("test_production_entrypoint_guard", "ProductionEntryPointGuardTest", "test_execution_guard_runs_after_complete_broker_validation_and_before_startup")


    def test_broker_start_creates_project_store_workspace(self) -> None:
        """TEST-ID: RUN-002"""
        self._run_case("test_broker_workspace_runtime", "BrokerWorkspaceRuntimeTests", "test_start_creates_workspace_and_sends_only_opaque_identity")


    def test_project_store_opens_exact_workspace_descriptor(self) -> None:
        """TEST-ID: RUN-003"""
        self._run_case("test_project_store_service", "ProjectStoreUnixServerTest", "test_executor_receives_only_record_bound_workspace_descriptor")


    def test_active_executor_uses_workspace_rpc_dispatch(self) -> None:
        """TEST-ID: RUN-005"""
        self._run_case("test_active_runtime_architecture_contract", "ActiveRuntimeArchitectureContractTest", "test_executor_entrypoint_uses_workspace_runtime_not_legacy_path_sandbox")


    def test_workspace_lifecycle_is_bound_to_workspace_identity(self) -> None:
        """TEST-ID: RUN-006"""
        self._run_case("test_broker_workspace_runtime", "BrokerWorkspaceRuntimeTests", "test_stop_uses_workspace_bound_one_time_grant_and_retains_history_mapping")


    def test_broker_executor_rpc_has_no_path_fields(self) -> None:
        """TEST-ID: RUN-007"""
        self._run_case("test_active_runtime_architecture_contract", "ActiveRuntimeArchitectureContractTest", "test_executor_entrypoint_does_not_receive_source_project_paths_or_allowlists")


    def test_legacy_path_execution_fallback_is_absent(self) -> None:
        """TEST-ID: RUN-008"""
        self._run_case("test_active_runtime_architecture_contract", "ActiveRuntimeArchitectureContractTest", "test_broker_socket_handler_has_no_legacy_path_execution_fallback")


    def test_workspace_files_are_distinct_and_writable(self) -> None:
        """TEST-ID: ISO-002"""
        self._run_case("test_project_store", "ProjectStoreSnapshotTest", "test_snapshot_and_workspace_files_use_distinct_inodes")
        self._run_case("test_project_store", "ProjectStoreSnapshotTest", "test_workspace_is_distinct_and_writable")


    def test_snapshot_script_inspection_is_digest_bound(self) -> None:
        """TEST-ID: AUTH-002"""
        self._run_case("test_project_store", "ProjectStoreSnapshotTest", "test_snapshot_script_inspection_rejects_wrong_binding")


    def test_workspace_requires_exact_snapshot_identity(self) -> None:
        """TEST-ID: AUTH-003"""
        self._run_case("test_project_store", "ProjectStoreSnapshotTest", "test_bound_workspace_requires_exact_snapshot_identity")


    def test_agent_legacy_execution_is_rejected_without_exposing_grant(self) -> None:
        self._run_case("test_broker_service", "BrokerExecutorFlowTest", "test_agent_legacy_execution_is_rejected_without_exposing_grant")


    def test_process_start_returns_workspace_bound_identity(self) -> None:
        """TEST-ID: PROC-001"""
        self._run_case("test_workspace_process_table", "WorkspaceProcessTableTests", "test_start_read_and_list_are_bound_to_workspace_identity")


    def test_process_read_is_project_bound(self) -> None:
        """TEST-ID: PROC-002"""
        self._run_case("test_executor_processes", "ExecutorProcessTableTest", "test_process_is_bound_to_its_project")


    def test_stop_terminates_process_group(self) -> None:
        """TEST-ID: PROC-005"""
        self._run_case("test_executor_processes", "ExecutorProcessTableTest", "test_stop_terminates_process_group")


    def test_process_history_survives_table_restart(self) -> None:
        """TEST-ID: PROC-006"""
        self._run_case("test_executor_processes", "ExecutorProcessTableTest", "test_completed_process_history_and_output_survive_table_restart")


    def test_base_003_dashboard_cannot_bypass_local_approval(self) -> None:
        """TEST-ID: BASE-003"""
        self._run_case("test_agent_audit", "AgentAuditIntegrationTest", "test_dashboard_approval_flag_cannot_bypass_local_agent_approval")


    def test_base_005_package_script_requires_bound_manifest_approval(self) -> None:
        """TEST-ID: BASE-005"""
        self._run_case("test_broker_service", "BrokerExecutorFlowTest", "test_package_script_approval_uses_authenticated_snapshot_content")


    def test_base_006_git_operations_require_exact_argv_approval(self) -> None:
        """TEST-ID: BASE-006"""
        self._run_case("test_approval_protocol", "ApprovalRequestTest", "test_git_operation_labels_require_exact_git_argument_shapes")


    def test_auth_009_local_approval_rejects_stale_challenge(self) -> None:
        """TEST-ID: AUTH-009"""
        self._run_case("test_approval", "LocalApprovalGateTest", "test_rejects_a_stale_or_incorrect_challenge")


    def test_auth_010_audit_write_failure_closes_descriptor(self) -> None:
        """TEST-ID: AUTH-010"""
        self._run_case("test_audit", "AuditLogTest", "test_closes_descriptor_when_write_fails")


    def test_auth_011_audit_records_are_private_jsonl(self) -> None:
        """TEST-ID: AUTH-011"""
        self._run_case("test_audit", "AuditLogTest", "test_appends_jsonl_records_with_private_permissions")


    def test_proc_008_one_shot_client_cannot_use_managed_process_lifecycle(self) -> None:
        """TEST-ID: PROC-008"""
        self._run_case("test_broker_service", "BrokerExecutorFlowTest", "test_one_shot_client_rejects_process_lifecycle_operations")


    def test_proc_009_invalid_process_runtime_limits_fail_closed(self) -> None:
        """TEST-ID: PROC-009"""
        self._run_case("test_workspace_process_table", "WorkspaceProcessTableTests", "test_rejects_invalid_runtime_limits")


    def test_proc_010_concurrent_audit_records_remain_complete(self) -> None:
        """TEST-ID: PROC-010"""
        self._run_case("test_audit", "AuditLogTest", "test_concurrent_records_remain_complete_json_lines")


    def test_proc_012_stop_grant_cannot_be_reused(self) -> None:
        """TEST-ID: PROC-012"""
        self._run_case("test_workspace_process_lifecycle_controller", "WorkspaceProcessLifecycleControllerTests", "test_stop_grant_cannot_be_reused_for_another_process")



    def test_os_001_service_identities_are_distinct(self) -> None:
        """TEST-ID: OS-001"""
        self._run_case("test_service_runtime", "ServiceRuntimeConfigTest", "test_service_uids_must_be_distinct_and_non_root")
        self._run_case("test_service_runtime", "ServiceRuntimeConfigTest", "test_project_store_identity_is_distinct_and_non_root")

    def test_os_005_landlock_is_applied_before_untrusted_exec(self) -> None:
        """TEST-ID: OS-005"""
        self._run_case("test_landlock", "LandlockTest", "test_confined_exec_launcher_applies_policy_before_untrusted_command")

    def test_os_006_landlock_limits_access_to_workspace(self) -> None:
        """TEST-ID: OS-006"""
        self._run_case("test_landlock", "LandlockTest", "test_workspace_policy_allows_workspace_and_denies_source_and_sibling")

    def test_os_008_landlock_kernel_abi_is_detected(self) -> None:
        """TEST-ID: OS-008"""
        self._run_case("test_landlock", "LandlockTest", "test_kernel_exposes_landlock_abi")

    def test_iso_014_workspace_descriptor_is_close_on_exec_and_rejected_when_ambiguous(self) -> None:
        """TEST-ID: ISO-014"""
        self._run_case("test_unix_ipc", "UnixIPCTest", "test_round_trips_one_close_on_exec_descriptor")
        self._run_case(
            "test_unix_ipc_adversarial",
            "UnixIPCAdversarialDescriptorTests",
            "test_rejects_multiple_descriptors_and_closes_every_received_copy",
        )


    def test_proc_011_list_request_is_correlated_across_multiple_workspaces(self) -> None:
        """TEST-ID: PROC-011"""
        self._run_case(
            "test_broker_workspace_runtime",
            "BrokerWorkspaceRuntimeTests",
            "test_list_correlates_multiple_workspaces_by_workspace_identity",
        )

    def test_run_010_request_ids_are_replay_protected_across_actions(self) -> None:
        """TEST-ID: RUN-010"""
        self._run_case(
            "test_broker_workspace_runtime",
            "BrokerWorkspaceRuntimeTests",
            "test_list_request_id_replay_is_rejected_after_a_prior_action",
        )

    def test_auth_012_request_id_replay_survives_broker_restart(self) -> None:
        """TEST-ID: AUTH-012"""
        self._run_case(
            "test_broker_workspace_runtime",
            "BrokerWorkspaceRuntimeTests",
            "test_request_id_replay_survives_broker_restart",
        )


    def test_base_009_python_compileall_is_warning_free(self) -> None:
        """TEST-ID: BASE-009"""
        import subprocess
        import sys
        from pathlib import Path
        repository_root = Path(__file__).resolve().parents[2]
        result = subprocess.run(
            [
                sys.executable,
                "-W",
                "error",
                "-m",
                "compileall",
                "-q",
                "agent/nexbridge_agent",
                "agent/tests",
            ],
            cwd=repository_root,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


    def test_os_007_landlock_restrictions_survive_untrusted_exec(self) -> None:
        """TEST-ID: OS-007"""
        self._run_case(
            "test_landlock",
            "LandlockTest",
            "test_landlock_policy_survives_exec_with_system_runtime_read_only",
        )


    def test_rec_001_broker_restart_restores_process_workspace_mapping(self) -> None:
        """TEST-ID: REC-001"""
        self._run_case(
            "test_broker_workspace_runtime",
            "BrokerWorkspaceRuntimeTests",
            "test_process_workspace_mapping_is_restored_after_broker_restart",
        )

    def test_rec_003_executor_start_crash_releases_workspace(self) -> None:
        """TEST-ID: REC-003"""
        self._run_case(
            "test_broker_workspace_runtime",
            "BrokerWorkspaceRuntimeTests",
            "test_executor_start_failure_releases_unstarted_workspace",
        )

    def test_rec_004_approval_timeout_releases_created_workspace(self) -> None:
        """TEST-ID: REC-004"""
        self._run_case(
            "test_broker_workspace_runtime",
            "BrokerWorkspaceRuntimeTests",
            "test_approval_timeout_releases_workspace_created_before_approval",
        )

    def test_rec_005_consumed_grant_is_not_reusable_after_restart(self) -> None:
        """TEST-ID: REC-005"""
        self._run_case(
            "test_approval_protocol",
            "ApprovalProtocolTest",
            "test_consumed_grant_remains_rejected_after_authority_restart",
        )

    def test_rec_009_approval_rejection_releases_unstarted_workspace(self) -> None:
        """TEST-ID: REC-009"""
        self._run_case(
            "test_broker_workspace_runtime",
            "BrokerWorkspaceRuntimeTests",
            "test_approval_rejection_releases_only_the_unstarted_workspace",
        )


    def test_rec_002_executor_restart_marks_active_process_recovery_required(self) -> None:
        """TEST-ID: REC-002"""
        self._run_case(
            "test_executor_processes",
            "ExecutorProcessTableTest",
            "test_interrupted_process_restart_is_marked_failed_with_output",
        )


    def test_iso_012_executor_cannot_open_project_store_internals(self) -> None:
        """TEST-ID: ISO-012"""
        self._run_case(
            "test_project_store_service",
            "ProjectStoreUnixServerTest",
            "test_broker_cannot_open_executor_workspace_descriptor",
        )

    def test_os_009_systemd_properties_are_applied_from_supported_contract(self) -> None:
        """TEST-ID: OS-009"""
        self._run_case(
            "test_workspace_process_launcher",
            "WorkspaceLauncherCommandTests",
            "test_privileged_helper_compiles_and_uses_system_manager_policy",
        )

    def test_os_010_systemd_sandbox_fails_closed_when_host_denies_capability(self) -> None:
        """TEST-ID: OS-010"""
        self._run_case(
            "test_workspace_process_launcher",
            "WorkspaceLauncherCommandTests",
            "test_fixed_preflight_uses_authenticated_workspace_fd_and_fails_closed",
        )
