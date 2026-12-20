"""Attach explicit TEST-ID docstring annotations to their own JUnit testcase."""
import re

import pytest


_TEST_ID = re.compile(r"^TEST-ID:\s*([A-Z][A-Z0-9]*-\d{3})\s*$", re.MULTILINE)


def pytest_runtest_setup(item):
    """Copy a single explicit adapter annotation into pytest's JUnit properties."""
    doc = getattr(item, "obj", None)
    doc = getattr(doc, "__doc__", None) or ""
    matches = _TEST_ID.findall(doc)
    if len(matches) > 1:
        raise pytest.UsageError(f"{item.nodeid} declares more than one TEST-ID")
    if matches:
        item.user_properties.append(("test_id", matches[0]))
