"""List the license of every Python package installed in this environment, and fail on GPL ones.

Run it with the Python of the environment to check, after a default install (`pip install .`,
no extras):

    <venv>/python -I scripts/license_check.py

Exits 1 when a package is under the GPL or AGPL (the LGPL is reported, not failed). Packages
whose metadata names no license are listed as UNKNOWN to check by hand. The result is summarized
in THIRD_PARTY_NOTICES.md.
"""

from __future__ import annotations

import re
import sys
from importlib.metadata import distributions

GPL = re.compile(r"\bA?GPL|General Public License|Affero", re.IGNORECASE)
LESSER = re.compile(r"\bLGPL|Lesser General Public", re.IGNORECASE)
OWN_PACKAGES = {"pdf-evidence"}


def license_of(metadata) -> str:
    expression = metadata.get("License-Expression")
    if expression:
        return expression
    classifiers = [c.split("::")[-1].strip() for c in metadata.get_all("Classifier") or []
                   if c.startswith("License ::")]
    if classifiers:
        return "; ".join(classifiers)
    text = (metadata.get("License") or "").strip()
    return text.splitlines()[0][:80] if text else "UNKNOWN"


def main() -> int:
    failed = []
    rows = sorted(((d.metadata["Name"], d.version, license_of(d.metadata)) for d in distributions()),
                  key=lambda row: row[0].lower())
    for name, version, license_text in rows:
        mark = ""
        if name in OWN_PACKAGES:
            mark = "  (this project)"
        elif GPL.search(license_text) and not LESSER.search(license_text):
            mark = "  <-- GPL family"
            failed.append(name)
        print(f"{name:28} {version:12} {license_text}{mark}")
    print(f"\n{len(rows)} packages; GPL or AGPL: {', '.join(failed) or 'none'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
