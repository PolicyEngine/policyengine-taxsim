"""TaxsimRunner sends no record after LAST_TAXSIM_YEAR to the executable.

PolicyEngine covers years after 2025 (PolicyEngine/taxsim#46). TAXSIM applies
2025 law to them, and the December 2026 builds stop the whole run on a 2026
record with a dependent ("More CCC elegible than CTC elegible"), so the runner
leaves later records out of its results.
"""

import pandas as pd

from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

# Columns: taxsimid, year, state (CA), mstat, page, pwages, depx, age1.
_COLUMNS = ["taxsimid", "year", "state", "mstat", "page", "pwages", "depx", "age1"]


def _ids(result):
    return sorted(result["taxsimid"].astype(float).astype(int))


def test_later_records_are_left_out():
    df = pd.DataFrame(
        [
            (1, 2025, 5, 1, 40, 30000, 1, 5),
            (2, 2026, 5, 1, 40, 30000, 1, 5),  # stopped the whole run before
            (3, 2024, 5, 1, 40, 30000, 0, 0),
        ],
        columns=_COLUMNS,
    )
    result = TaxsimRunner(df).run(show_progress=False)
    assert _ids(result) == [1, 3]


def test_only_later_records_gives_an_empty_result():
    df = pd.DataFrame([(1, 2026, 5, 1, 40, 30000, 1, 5)], columns=_COLUMNS)
    result = TaxsimRunner(df).run(show_progress=False)
    assert result.empty and "taxsimid" in result.columns
