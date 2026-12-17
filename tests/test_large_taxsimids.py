"""Household IDs must survive comparison and CSV export alongside float values."""

import pandas as pd
import pytest

from policyengine_taxsim.comparison import ComparisonStatistics, TaxComparator

EVEN = 2**53
ODD = EVEN + 1


@pytest.mark.parametrize("with_missing", [True, False])
def test_mismatch_and_exports_keep_the_household_id(tmp_path, with_missing):
    if with_missing:
        ids = [EVEN, ODD]
        taxsim = pd.DataFrame(
            {
                "taxsimid": pd.array([EVEN, ODD, None], dtype="Int64"),
                "fiitax": [0.0, 25.5, 0.0],
                "siitax": 0,
            }
        )
    else:
        ids = [ODD]
        taxsim = pd.DataFrame({"taxsimid": ids, "fiitax": 25.5, "siitax": 0})

    pe = pd.DataFrame({"taxsimid": ids, "fiitax": 0.0, "siitax": 0.0})
    inputs = pd.DataFrame({"taxsimid": ids, "pwages": 1.5})
    results = TaxComparator(taxsim, pe).compare()
    assert [int(m.taxsimid) for m in results.federal_mismatches] == [ODD]

    results.save_consolidated_results(tmp_path, inputs)
    rows = pd.read_csv(tmp_path / "comparison_results.csv")
    assert rows.taxsimid.tolist() == [i for i in ids for _ in range(2)]
    assert rows.federal_match.tolist() == [i == EVEN for i in ids for _ in range(2)]

    results.save_mismatches(tmp_path, inputs)
    mismatches = pd.read_csv(tmp_path / "federal_mismatches.csv")
    assert mismatches.taxsimid.tolist() == [ODD]
    assert mismatches.federal_difference.tolist() == [25.5]


def test_missing_state_is_unassigned_in_reports():
    taxsim = pd.DataFrame(
        {
            "taxsimid": pd.array([2, None], dtype="Int64"),
            "state": [None, 0],
            "fiitax": [45.5, 0],
            "siitax": [4, 0],
        }
    )
    pe = pd.DataFrame({"taxsimid": [2], "state": 1, "fiitax": 0.0, "siitax": 0.0})
    results = TaxComparator(taxsim, pe).compare()
    assert len(results.federal_mismatches) == 1
    stats = ComparisonStatistics(results, pe)
    (state,) = stats.state_breakdown().values()
    assert state["federal_mismatches"] == 0
    assert "State-by-State Breakdown" in stats.detailed_report()
