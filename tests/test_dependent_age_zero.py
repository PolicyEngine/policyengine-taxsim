"""Dependent age 0 and infants.

taxsimtest documents dependent ages as: "Code infants as "1". Leave as zero
for no dependents." and "Ages are optional. If left unspecified, they will be
treated as 10." The executable counts a dependent slot as a child for the
EITC, CTC and child care credit only when its age is above 0; a dependent
counted in depx with age 0 gets only the credit for other dependents.

The emulator used to turn every age 0 into 10, so a household that coded an
infant as 0 got a 10-year-old's credits in PolicyEngine but none in
taxsimtest. Now an explicit 0 is a dependent that is not a qualifying child
(age 21 on the PolicyEngine side), a missing age is still 10, and an infant
coded 1 is a child under 1.

Ground truth: the bundled binary run on the same rows.
"""

import pandas as pd
import pytest

from policyengine_taxsim.core.input_mapper import _dependent_age
from policyengine_taxsim.core.utils import (
    NONQUALIFYING_DEPENDENT_AGE,
    convert_taxsim32_dependents,
)
from policyengine_taxsim.runners.policyengine_runner import (
    PolicyEngineRunner,
    TaxsimMicrosimDataset,
)
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

PA = 39
_COLUMNS = [
    "taxsimid",
    "year",
    "state",
    "mstat",
    "page",
    "sage",
    "depx",
    "age1",
    "age2",
    "pwages",
    "childcare",
]
_RECORDS = [
    # Single, one dependent coded 0: credit for other dependents only.
    (1, 2021, PA, 1, 30, 0, 1, 0, 0, 30_000, 3_000),
    # Same filer with the infant coded 1, as the documentation asks.
    (2, 2021, PA, 1, 30, 0, 1, 1, 0, 30_000, 3_000),
    # Married, a child aged 5 and a dependent coded 0.
    (3, 2024, PA, 2, 35, 35, 2, 5, 0, 60_000, 0),
    # Married, the same household with the infant coded 1.
    (4, 2024, PA, 2, 35, 35, 2, 5, 1, 60_000, 0),
]
_IDS = [r[0] for r in _RECORDS]
_OUTPUTS = ["fiitax", "v22", "v25"]


def _frame(records=_RECORDS, columns=_COLUMNS):
    df = pd.DataFrame(records, columns=columns)
    df["idtl"] = 2
    return df


def _by_id(result):
    result = result.copy()
    result["taxsimid"] = result["taxsimid"].astype(float).astype(int)
    return result.set_index("taxsimid")


@pytest.fixture(scope="module")
def taxsim(tmp_path_factory):
    df = _frame()
    tmp = tmp_path_factory.mktemp("taxsim")
    runner = TaxsimRunner(df)
    df.to_csv(tmp / "in.csv", index=False)
    runner._execute_taxsim(str(tmp / "in.csv"), str(tmp / "out.csv"))
    return _by_id(runner._parse_taxsim_output(str(tmp / "out.csv")))


@pytest.fixture(scope="module")
def emulator():
    return _by_id(PolicyEngineRunner(_frame(), logs=False).run(show_progress=False))


@pytest.mark.parametrize("taxsimid", _IDS)
def test_emulator_matches_binary(taxsim, emulator, taxsimid):
    for col in _OUTPUTS:
        assert emulator.loc[taxsimid, col] == pytest.approx(
            taxsim.loc[taxsimid, col], abs=1.0
        ), (
            f"record {taxsimid} {col}: emulator {emulator.loc[taxsimid, col]:.2f} "
            f"vs taxsimtest {taxsim.loc[taxsimid, col]:.2f}"
        )


def test_age_zero_gets_only_the_other_dependent_credit(taxsim, emulator):
    # v22 includes the $500 credit for other dependents.
    for frame in (taxsim, emulator):
        assert frame.loc[1, "v22"] == pytest.approx(500, abs=0.01)
        assert frame.loc[2, "v22"] > 500


def _convert(df):
    dataset = TaxsimMicrosimDataset.__new__(TaxsimMicrosimDataset)
    supplied = set(df.columns)
    padded = dataset._ensure_required_columns(df.copy())
    return dataset._apply_defaults_vectorized(padded, supplied)


class TestBatchConversion:
    def test_explicit_zero_is_not_a_qualifying_child(self):
        row = _convert(_frame([_RECORDS[0]])).iloc[0]
        assert row["age1"] == NONQUALIFYING_DEPENDENT_AGE

    def test_infant_coded_one_stays_one(self):
        row = _convert(_frame([_RECORDS[1]])).iloc[0]
        assert row["age1"] == 1

    def test_missing_age_columns_default_to_ten(self):
        df = _frame([_RECORDS[0]]).drop(columns=["age1", "age2"])
        row = _convert(df).iloc[0]
        assert row["age1"] == 10

    def test_missing_age_value_defaults_to_ten(self):
        df = _frame([_RECORDS[0]])
        df["age1"] = float("nan")
        row = _convert(df).iloc[0]
        assert row["age1"] == 10


class TestSingleHouseholdPath:
    def test_dependent_age(self):
        assert _dependent_age(None) == 10
        assert _dependent_age(float("nan")) == 10
        assert _dependent_age(0) == NONQUALIFYING_DEPENDENT_AGE
        assert _dependent_age(0.0) == NONQUALIFYING_DEPENDENT_AGE
        assert _dependent_age(0.5) == 0
        assert _dependent_age(1) == 1
        assert _dependent_age(12) == 12

    def test_shared_conversion_keeps_explicit_zero_for_taxsim(self):
        # The remote TAXSIM runner sends these values to TAXSIM, so an
        # explicit 0 must reach it unchanged.
        out = convert_taxsim32_dependents({"depx": 1, "age1": 0})
        assert out["age1"] == 0
        out = convert_taxsim32_dependents({"depx": 1, "age1": float("nan")})
        assert out["age1"] == 10
