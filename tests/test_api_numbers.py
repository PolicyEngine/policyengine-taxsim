"""The web runner accepts finite numbers only, in every column that it uses."""

import importlib
import sys
from unittest.mock import MagicMock

import pytest

API = "policyengine_taxsim.api"


@pytest.fixture
def api(monkeypatch):
    # api.py builds Modal objects at import; validation does not need Modal.
    monkeypatch.setitem(sys.modules, "modal", MagicMock())
    monkeypatch.delitem(sys.modules, API, raising=False)
    yield importlib.import_module(API)
    sys.modules.pop(API, None)


@pytest.mark.parametrize(
    "value",
    [
        "abc",
        "12 apples",
        '"1,200"',
        "nan",
        "null",
        "None",
        "inf",
        "-inf",
        "1e999",
        "1e4294967296",
        "1e-999",
        "True",
        "0x10",
        "1_000",
        "\u0663",
    ],
)
@pytest.mark.parametrize("column", ["pwages", "psemp", "mortgage", "age1"])
def test_a_value_that_is_no_number_is_refused(api, column, value):
    with pytest.raises(ValueError, match=f"Column '{column}' contains non-numeric"):
        api._validate_csv(f"year,{column}\n2024,5\n2024,{value}\n")
    with pytest.raises(ValueError, match=f"Column '{column}' contains non-numeric"):
        api._validate_csv(f"year,{column}\n2024,{value}\n")


@pytest.mark.parametrize(
    "value",
    [
        "0",
        "0.0",
        "0e5",
        "-3000",
        "+7",
        " 12000.50 ",
        ".5",
        "5.",
        "1e5",
        "",
        "   ",
        "NA",
        " NA ",
    ],
)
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


def test_a_nul_character_is_refused(api):
    with pytest.raises(ValueError, match="NUL"):
        api._validate_csv("year,pwages\n2024,12\x00abc\n")


def test_row_names_without_a_header_do_not_shift_the_check(api):
    # pandas takes the first cell as a row name if rows have one cell more than the header.
    with pytest.raises(ValueError, match="Column 'pwages' contains non-numeric"):
        api._validate_csv("year,pwages\n1,2024,abc\n")
    df, _ = api._validate_csv("year,pwages\nrowA,2024,500\nrowB,2023,700\n")
    assert list(df["year"]) == [2024, 2023]
    assert list(df["pwages"]) == [500, 700]


def test_whole_numbers_stay_whole(api):
    df, _ = api._validate_csv(
        "taxsimid,year,state,pwages\n1,2024,5,10\n2,2023,33,20.5\n"
    )
    assert [df[c].dtype.kind for c in ("taxsimid", "year", "state", "pwages")] == [
        "i",
        "i",
        "i",
        "f",
    ]


def test_missing_next_to_a_very_large_number(api):
    df, _ = api._validate_csv("year,pwages\n2024,9223372036854775808\n2024,NA\n")
    assert df["pwages"].dtype.kind == "f"
    assert df["pwages"].isna().tolist() == [False, True]


def test_long_record_numbers_stay_apart(api):
    df, _ = api._validate_csv(
        "taxsimid,year\n9007199254740993,2024\n9223372036854775806,2024\n"
        "9223372036854775807,2024\n0007,2024\n"
    )
    assert df["taxsimid"].tolist() == [
        9007199254740993,
        9223372036854775806,
        9223372036854775807,
        7,
    ]
