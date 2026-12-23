"""TAXSIM input `dep6` (number of dependents under 6) on both emulator paths.

TAXSIM-35 reads `dep6` (input 37) next to `dep13`, `dep17` and `dep18` and
uses it for credits keyed to a young child: the 2021 $3,600 federal child tax
credit, the California Young Child Tax Credit, Colorado's and Oregon's
under-6 credits, and others. The emulator used to ignore `dep6`, so a child
under 6 given as counts became a 10-year-old and those credits were lost
(2021 CA, $15,000 wages: taxsimtest fiitax -10,018 / siitax -1,398.57;
emulator -9,418 / -399.83).

The emulator now gives the first `dep6` dependents age 1. TAXSIM's `numlt`
counts every `dep6` child below any age cutoff under 6, and the bundled
taxsimtest gives a `dep6` child the same fiitax and siitax as a child with
`age1=1` (checked in all 51 state codes, 2021/2023/2024, $15,000 and $40,000
wages).

Ground truth: the bundled taxsimtest binary (build cd2026120313) run on the
raw count columns with `opt1=30, opt1v=1`. The expected values below are its
output; `test_binary_still_gives_expected_values` reruns it.
"""

import pandas as pd
import pytest

from policyengine_taxsim import export_household, generate_household
from policyengine_taxsim.core.utils import DEP6_AGE, convert_taxsim32_dependents
from policyengine_taxsim.runners.policyengine_runner import (
    PolicyEngineRunner,
    TaxsimMicrosimDataset,
)
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

_COLUMNS = [
    "taxsimid",
    "year",
    "state",
    "mstat",
    "page",
    "sage",
    "depx",
    "dep6",
    "dep13",
    "dep17",
    "dep18",
    "pwages",
]
_RECORDS = [
    # 2021 CA single, one child under 6: $3,600 CTC and the CA YCTC.
    (1, 2021, 5, 1, 30, 0, 1, 1, 1, 1, 1, 15_000),
    # Control: the same child aged 6 to 12.
    (2, 2021, 5, 1, 30, 0, 1, 0, 1, 1, 1, 15_000),
    # 2023 CA single, one child under 6: CA YCTC.
    (3, 2023, 5, 1, 30, 0, 1, 1, 1, 1, 1, 15_000),
    # 2021 PA married: children under 6, 6-12 and 13-16, and an adult.
    (4, 2021, 39, 2, 35, 35, 4, 1, 2, 3, 3, 60_000),
    # 2024 CO single, one child under 6: Colorado child tax credit.
    (5, 2024, 6, 1, 30, 0, 1, 1, 1, 1, 1, 15_000),
    # 2023 OR single, one child under 6: Oregon Kids Credit.
    (6, 2023, 38, 1, 30, 0, 1, 1, 1, 1, 1, 15_000),
    # 2021 NY single, one child under 6 (Empire State child credit).
    (7, 2021, 33, 1, 30, 0, 1, 1, 1, 1, 1, 15_000),
    # 2023 CA married, two children under 6.
    (8, 2023, 5, 2, 35, 35, 2, 2, 2, 2, 2, 30_000),
]
_IDS = [r[0] for r in _RECORDS]

# taxsimtest cd2026120313 output for _RECORDS: (fiitax, siitax).
TAXSIM = {
    1: (-10_018.00, -1_398.57),
    2: (-9_418.00, -398.57),
    3: (-5_595.00, -1_596.30),
    4: (-14_710.00, 1_842.00),
    5: (-5_913.00, -6_683.50),
    6: (-5_595.00, -1_635.28),
    7: (-10_018.00, -973.40),
    8: (-9_408.07, -241.66),
}
# Records 1 and 2: CA siitax differs by $1.26 with or without dep6 (an
# existing CA difference unrelated to dependent ages), so for these the
# test checks the dep6 effect on siitax instead of its level.
_SIITAX_BY_DIFFERENCE = {1, 2}


def _frame(records=_RECORDS):
    df = pd.DataFrame(records, columns=_COLUMNS)
    df["opt1"] = 30
    df["opt1v"] = 1
    df["idtl"] = 2
    return df


def _by_id(result):
    result = result.copy()
    result["taxsimid"] = result["taxsimid"].astype(float).astype(int)
    return result.set_index("taxsimid")


@pytest.fixture(scope="module")
def emulator():
    return _by_id(PolicyEngineRunner(_frame(), logs=False).run(show_progress=False))


@pytest.mark.parametrize("taxsimid", _IDS)
def test_emulator_fiitax_matches_taxsim(emulator, taxsimid):
    assert emulator.loc[taxsimid, "fiitax"] == pytest.approx(
        TAXSIM[taxsimid][0], abs=1.0
    )


@pytest.mark.parametrize("taxsimid", sorted(set(_IDS) - _SIITAX_BY_DIFFERENCE))
def test_emulator_siitax_matches_taxsim(emulator, taxsimid):
    assert emulator.loc[taxsimid, "siitax"] == pytest.approx(
        TAXSIM[taxsimid][1], abs=1.0
    )


def test_ca_2021_dep6_effect_matches_taxsim(emulator):
    """The CA Young Child Tax Credit ($1,000 in 2021) and the $600 extra
    federal child tax credit for a child under 6."""
    taxsim_effect = TAXSIM[1][1] - TAXSIM[2][1]
    emulator_effect = emulator.loc[1, "siitax"] - emulator.loc[2, "siitax"]
    assert taxsim_effect == pytest.approx(-1_000.00, abs=0.01)
    assert emulator_effect == pytest.approx(taxsim_effect, abs=1.0)
    assert emulator.loc[1, "v22"] == pytest.approx(3_600, abs=0.01)
    assert emulator.loc[2, "v22"] == pytest.approx(3_000, abs=0.01)


def test_binary_still_gives_expected_values(tmp_path):
    """Run taxsimtest on the raw count columns (TaxsimRunner.run would first
    convert them to ages with the emulator's own converter)."""
    df = _frame()
    runner = TaxsimRunner(df)
    input_file = tmp_path / "taxsim_in.csv"
    output_file = tmp_path / "taxsim_out.csv"
    df.to_csv(input_file, index=False)
    runner._execute_taxsim(str(input_file), str(output_file))
    binary = _by_id(runner._parse_taxsim_output(str(output_file)))
    for taxsimid, (fiitax, siitax) in TAXSIM.items():
        assert binary.loc[taxsimid, "fiitax"] == pytest.approx(fiitax, abs=0.01)
        assert binary.loc[taxsimid, "siitax"] == pytest.approx(siitax, abs=0.01)


def test_single_household_path_uses_dep6():
    """core/input_mapper.py (generate_household) gives the dep6 child age 1."""
    row = dict(zip(_COLUMNS, _RECORDS[3]))
    situation = generate_household(row)
    people = situation["people"]
    ages = [
        people[name]["age"]["2021"]
        for name in people
        if name not in ("you", "your partner")
    ]
    assert ages == [DEP6_AGE, 10, 15, 21]


@pytest.mark.parametrize("taxsimid", [3, 4])
def test_single_household_path_matches_taxsim(taxsimid):
    row = _frame().set_index("taxsimid", drop=False).loc[taxsimid].to_dict()
    row = {k: int(v) for k, v in row.items()}
    output = export_household(dict(row), generate_household(dict(row)), False, False)
    assert float(output["fiitax"]) == pytest.approx(TAXSIM[taxsimid][0], abs=1.0)
    assert float(output["siitax"]) == pytest.approx(TAXSIM[taxsimid][1], abs=1.0)


def _convert(df):
    """Run only the dataset's default/conversion step, as generate() does."""
    dataset = TaxsimMicrosimDataset.__new__(TaxsimMicrosimDataset)
    supplied = set(df.columns)
    padded = dataset._ensure_required_columns(df.copy())
    return dataset._apply_defaults_vectorized(padded, supplied)


def _row(**values):
    return dict(taxsimid=1, year=2023, state=5, mstat=1, pwages=30_000, **values)


def _batch_ages(values):
    row = _convert(pd.DataFrame([_row(**values)])).iloc[0]
    return int(row["depx"]), [int(row[f"age{i}"]) for i in range(1, row["depx"] + 1)]


def _scalar_ages(values):
    out = convert_taxsim32_dependents(dict(values))
    depx = int(out["depx"])
    return depx, [int(out.get(f"age{i}") or 10) for i in range(1, depx + 1)]


_CONVERSIONS = [
    # dep6 refines the under-13 band.
    (dict(depx=4, dep6=1, dep13=2, dep17=3, dep18=3), (4, [1, 10, 15, 21])),
    (dict(depx=2, dep6=2, dep13=2, dep17=2, dep18=2), (2, [1, 1])),
    # dep6 = 0 or absent: unchanged.
    (dict(depx=2, dep6=0, dep13=1, dep17=1, dep18=2), (2, [10, 17])),
    (dict(depx=2, dep13=1, dep17=1, dep18=2), (2, [10, 17])),
    # dep6 is a lower bound on the wider counts, as in TAXSIM's numlt.
    (dict(depx=1, dep6=1, dep13=0, dep17=0, dep18=0), (1, [1])),
    # dep6 without the other counts: the rest keep the default age 10.
    (dict(depx=2, dep6=1), (2, [1, 10])),
]


@pytest.mark.parametrize("values,expected", _CONVERSIONS)
def test_batch_conversion(values, expected):
    assert _batch_ages(values) == expected


@pytest.mark.parametrize("values,expected", _CONVERSIONS)
def test_scalar_conversion(values, expected):
    assert _scalar_ages(values) == expected


def test_explicit_ages_take_precedence_over_dep6():
    values = dict(depx=2, dep6=2, age1=8, age2=16)
    assert _batch_ages(values) == (2, [8, 16])
    assert _scalar_ages(values) == (2, [8, 16])


def test_dep6_zero_column_changes_nothing_in_a_batch():
    rows = [
        _row(depx=3, dep13=1, dep17=2, dep18=2),
        _row(depx=1, dep13=1, dep17=1, dep18=1),
        _row(depx=2),
    ]
    without = _convert(pd.DataFrame(rows))
    with_zero = _convert(pd.DataFrame(rows).assign(dep6=0))
    cols = ["depx"] + [f"age{i}" for i in range(1, 12)]
    pd.testing.assert_frame_equal(without[cols], with_zero[cols])
