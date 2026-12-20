"""Household IDs must survive comparison and CLI output alongside float values."""

from io import StringIO
from unittest.mock import patch

import pandas as pd
import pytest

from policyengine_taxsim.cli import _emit_results, _generate_yaml_files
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


def test_missing_state_is_reconciled_in_reports():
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
    assert results.federal_mismatches[0].state is None
    stats = ComparisonStatistics(results, pe)
    (state,) = stats.state_breakdown().values()
    # The mismatch's own state is absent, so state_breakdown attributes it via
    # the household's unique ID in input_data (state 1) to reconcile totals.
    assert state["federal_mismatches"] == 1
    assert "State-by-State Breakdown" in stats.detailed_report()


@pytest.fixture
def cli_frames():
    inputs = pd.DataFrame(
        {"taxsimid": [ODD], "pwages": 1.5, "idtl": 5, "year": 2024, "state": 1},
        index=[7],
    )
    results = pd.DataFrame(
        {"taxsimid": pd.array([ODD, None], dtype="Int64"), "fiitax": [25.5, 0]}
    )
    return inputs, results


def test_cli_writes_exact_id_in_both_verbose_sections(cli_frames):
    output = StringIO()
    _emit_results(*cli_frames, output)
    lines = [line for line in output.getvalue().splitlines() if "Record ID" in line]
    assert [line.split()[-1] for line in lines] == [f"{ODD}.00", f"{ODD}.0"]


def test_cli_keeps_the_csv_id_in_mixed_output():
    inputs = pd.DataFrame(
        {"taxsimid": [EVEN, ODD], "pwages": 1.5, "idtl": [5, 2], "state": 1}
    )
    results = pd.DataFrame({"taxsimid": [ODD, EVEN], "fiitax": [25.5, 0]})
    output = StringIO()
    _emit_results(inputs, results, output)
    assert output.getvalue().splitlines()[-2:] == ["taxsimid,fiitax", f"{ODD},25.5"]


def test_cli_uses_exact_id_for_yaml_lookup_and_filename(cli_frames):
    with (
        patch(
            "policyengine_taxsim.cli.form_household_situation",
            return_value={"people": {}},
        ),
        patch("policyengine_taxsim.cli.generate_pe_tests_yaml") as write_yaml,
    ):
        _generate_yaml_files(*cli_frames)
    write_yaml.assert_called_once()
    _, outputs, filename = write_yaml.call_args.args
    assert filename == f"taxsim_record_{ODD}_2024.yaml"
    assert {"variable": "income_tax", "value": 25.5} in outputs
