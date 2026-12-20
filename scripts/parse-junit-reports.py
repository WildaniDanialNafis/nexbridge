#!/usr/bin/env python3
"""Parse JUnit XML reports using Python's standards-compliant XML parser."""
from __future__ import annotations

import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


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
                import re
                ids = re.findall(r"\\b[A-Z][A-Z0-9]*-\\d{3}\\b", identity)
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
