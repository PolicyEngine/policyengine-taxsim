"""The web runner accepts finite numbers only, in every column that it uses."""

import sys
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def api():
    # api.py builds Modal objects at import; validation does not need Modal.
    with patch.dict(sys.modules, {"modal": MagicMock()}):
        sys.modules.pop("policyengine_taxsim.api", None)
        import policyengine_taxsim.api as module

        yield module
    sys.modules.pop("policyengine_taxsim.api", None)


@pytest.mark.parametrize(
    "value", ["abc", "12 apples", '"1,200"', "nan", "inf", "-inf", "1e999", "True"]
)
@pytest.mark.parametrize("column", ["pwages", "psemp", "mortgage", "age1"])
def test_a_value_that_is_no_number_is_refused(api, column, value):
    with pytest.raises(ValueError, match=f"Column '{column}' contains non-numeric"):
        api._validate_csv(f"year,{column}\n2024,5\n2024,{value}\n")


@pytest.mark.parametrize("value", ["0", "-3000", " 12000.50 ", "1e5", "", "NA"])
def test_numbers_and_missing_values_are_read_as_before(api, value):
    df, warnings = api._validate_csv(f"year,pwages,psemp\n2024,5,{value}\n2024,7,1\n")
    assert warnings == []
    assert list(df["pwages"]) == [5, 7]
    missing = value.strip() in ("", "NA")
    assert df["psemp"].isna().tolist() == [missing, False]
    if not missing:
        assert df["psemp"][0] == float(value)


def test_a_short_row_counts_as_missing(api):
    df, _ = api._validate_csv("year,pwages,psemp\n2024,5,1\n2024,7\n")
    assert df["psemp"].isna().tolist() == [False, True]


def test_a_column_that_is_not_used_may_hold_text(api):
    _, warnings = api._validate_csv("year,pwages,note\n2024,5,abc\n")
    assert "note" in warnings[0]
