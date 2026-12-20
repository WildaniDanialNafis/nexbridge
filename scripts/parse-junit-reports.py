#!/usr/bin/env python3
"""Parse JUnit XML reports using Python's standards-compliant XML parser."""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


TEST_ID = re.compile(r"[A-Z][A-Z0-9]*-\d{3}")
TITLE_ID = re.compile(r"^([A-Z][A-Z0-9]*-\d{3})(?:\s|$)")


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def explicit_test_ids(element: ET.Element, name: str) -> list[str]:
    """Read an explicit JUnit property or an ID-prefixed test title."""
    ids: list[str] = []
    for child in element:
        if local_name(child.tag) != "properties":
            continue
        for prop in child:
            if local_name(prop.tag) != "property" or prop.attrib.get("name") != "test_id":
                continue
            value = prop.attrib.get("value", "").strip()
            if not TEST_ID.fullmatch(value):
                raise ValueError(f"Invalid explicit JUnit test_id property: {value!r}")
            ids.append(value)
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate explicit JUnit test_id property on one testcase.")
    title_match = TITLE_ID.match(name)
    title_id = title_match.group(1) if title_match else None
    if title_id and ids and title_id not in ids:
        raise ValueError("JUnit title Test ID conflicts with its explicit test_id property.")
    if title_id and not ids:
        ids.append(title_id)
    return ids


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: parse-junit-reports.py REPORTS_DIRECTORY")
    root = Path(sys.argv[1])
    reports: list[str] = []
    cases: list[dict[str, object]] = []
    if root.exists():
        for path in sorted(root.rglob("*.xml")):
            if not path.is_file():
                continue
            try:
                document = ET.parse(path)
            except (ET.ParseError, OSError) as exc:
                raise SystemExit(f"Invalid JUnit XML report {path}: {exc}") from exc
            reports.append(path.as_posix())
            for element in document.iter():
                if local_name(element.tag) != "testcase":
                    continue
                name = element.attrib.get("name", "")
                classname = element.attrib.get("classname", "")
                identity = f"{classname} {name}"
                try:
                    ids = explicit_test_ids(element, name)
                except ValueError as exc:
                    raise SystemExit(f"Invalid Test ID attribution in {path} ({identity}): {exc}") from exc
                descendants = {local_name(child.tag) for child in element.iter() if child is not element}
                cases.append({
                    "file": path.as_posix(),
                    "name": name,
                    "classname": classname,
                    "identity": identity,
                    "taggedIds": ids,
                    "failed": bool({"failure", "error"} & descendants),
                    "skipped": "skipped" in descendants,
                })
    print(json.dumps({"reportFiles": reports, "reportCases": cases}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
