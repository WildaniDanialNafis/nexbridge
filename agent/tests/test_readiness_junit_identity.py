"""Regression tests for explicit readiness-ID JUnit attribution."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PARSER = Path(__file__).resolve().parents[2] / "scripts" / "parse-junit-reports.py"


class JUnitReadinessIdentityTests(unittest.TestCase):
    def _parse(self, xml: str) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as directory:
            report = Path(directory) / "report.xml"
            report.write_text(xml, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(PARSER), directory],
                check=False,
                capture_output=True,
                text=True,
            )

    def test_reads_only_explicit_test_id_property(self) -> None:
        result = self._parse(
            '<testsuite><testcase classname="suite" name="test_os_002_peer">'
            '<properties><property name="test_id" value="OS-002"/></properties>'
            '</testcase></testsuite>'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        case = json.loads(result.stdout)["reportCases"][0]
        self.assertEqual(case["taggedIds"], ["OS-002"])

    def test_does_not_infer_id_from_test_name(self) -> None:
        result = self._parse(
            '<testsuite><testcase classname="suite" name="test_os_002_peer"/>'
            '</testsuite>'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        case = json.loads(result.stdout)["reportCases"][0]
        self.assertEqual(case["taggedIds"], [])

    def test_rejects_malformed_explicit_test_id(self) -> None:
        result = self._parse(
            '<testsuite><testcase classname="suite" name="test">'
            '<properties><property name="test_id" value="../OS-002"/></properties>'
            '</testcase></testsuite>'
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Invalid Test ID attribution", result.stderr)


if __name__ == "__main__":
    unittest.main()
