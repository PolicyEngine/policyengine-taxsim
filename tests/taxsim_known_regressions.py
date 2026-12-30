"""Upstream TAXSIM regressions in the bundled build that tests tolerate by name.

Tests that pin the bundled binary's own output list the exact values a known
regression changes. Any other difference still fails; the listed ones xfail
while they last, and the test fails once they are gone so the list is cleaned
up (the same contract as a strict xfail).
"""

import re

import pytest

from policyengine_taxsim.core.taxsim_binaries import read_build_stamp
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner, _build_stamp_date
from scripts import update_taxsim_binaries as update

# The build that had the regressions below. Every platform now bundles
# cd2026120313 from PolicyEngine/taxsim v2026.12.08 (resources/taxsimtest/
# BUILD.json), which has none of them, so on_current_build() is empty.
CURRENT_BUILD = "cd2026110817"

# The first build with the correction reported on taxsim #1225: AddMed is
# out of fiitax in 2013-2023 too.
ADDMED_CORRECTION_BUILD = "cd2026100817"


def _bundled_build():
    """The build stamp of this platform's bundled taxsimtest, read from the file."""
    path = TaxsimRunner._detect_taxsim_executable(None)
    match = re.search(rb"cd20\d{8}", path.read_bytes()) if path.exists() else None
    return match.group().decode() if match else "unknown"


BUNDLED_BUILD = _bundled_build()


def assert_prints_its_build(runner, output):
    """The last output column names the build stamp the executable holds, or the
    release its version report gives."""
    path, printed = runner.taxsim_path, runner.binary_build_date
    assert _build_stamp_date(output.columns[-1]) == printed
    stamp = read_build_stamp(path)
    if printed.startswith("taxsim_"):
        update._check_release(path, printed, stamp)
    else:
        assert printed == stamp


def bundled_build_is_at_least(build):
    """Whether the bundled build is `build` or a later one. Stamps are
    cdYYYYMMDDHH, so they sort by date."""
    return BUNDLED_BUILD.startswith("cd") and BUNDLED_BUILD >= build


def on_current_build(values):
    """`values` where this platform bundles CURRENT_BUILD, else nothing."""
    return set(values) if BUNDLED_BUILD == CURRENT_BUILD else set()


TAXSIM_1481 = (
    "taxsim #1481: bundled build cd2026110817 gives 2021 Maryland single "
    "filers with no earned income credit a credit equal to their whole tax "
    "(v40 = staxbc), so siitax is 0."
)

TAXSIM_1482 = (
    "taxsim #1482: bundled build cd2026110817 counts nonprop twice in federal "
    "AGI (v10) in every year before 2024, and in the state AGI that starts "
    "from it, so v10, fiitax and the taxes built on them differ from earlier "
    "builds."
)

TAXSIM_1483 = (
    "taxsim #1483: bundled build cd2026110817 leaves the child care credit "
    "out of Schedule 8812 Credit Limit Worksheet A when it computes the "
    "2024-2025 additional child tax credit, so actc is lower and fiitax "
    "higher by the child care credit (v24)."
)


def check_known_mismatches(mismatches, known, reason):
    """Fail on a mismatch outside `known`; xfail while `known` ones remain."""
    unexpected = sorted(set(mismatches) - set(known))
    assert not unexpected, f"Differences from the pinned values: {unexpected}"
    fixed = sorted(set(known) - set(mismatches))
    assert not fixed, (
        f"{fixed} match the pinned values again; remove them from the known "
        f"list ({reason})"
    )
    if known:
        pytest.xfail(reason)
