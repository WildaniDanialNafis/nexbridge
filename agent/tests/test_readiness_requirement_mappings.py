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
