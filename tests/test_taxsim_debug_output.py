"""TAXSIM debug counters are not household records."""

import warnings

import pandas as pd
import pytest
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner


def test_known_debug_lines_are_removed(tmp_path):
    output = tmp_path / "taxsim.csv"
    output.write_text(
        "taxsimid,fiitax,siitax,cdate-test\n1,100,20,0\n d3        1257\n d4        1257           0\n2,200,40,0\n"
    )
    runner = TaxsimRunner.__new__(TaxsimRunner)
    result = runner._parse_taxsim_output(str(output))
    assert result.taxsimid.tolist() == [1, 2]
    assert result.fiitax.tolist() == [100, 200]
    assert runner.binary_build_date == "test"


def test_october_build_d1_lines_are_removed(tmp_path):
    """cd2026100817 prints " d1   <value>" before Minnesota 2024-2025 records."""
    output = tmp_path / "taxsim.csv"
    output.write_text(
        "taxsimid,fiitax,siitax\n"
        " d1   0.0000000000000000     \n"
        "1,100,20\n"
        " d1   80.661443071428039     \n"
        " d1   -3     \n"
        "2,200,40\n"
    )
    result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert result.taxsimid.tolist() == [1, 2]
    assert result.siitax.tolist() == [20, 40]


def test_october_27_build_d1_pairs_are_removed(tmp_path):
    """cd2026102718 prints " d1 <integer> <integer>" before Colorado 2021
    records."""
    output = tmp_path / "taxsim.csv"
    output.write_text(
        "taxsimid,fiitax,siitax\n"
        " d1           0           0\n"
        "1,100,20\n"
        " d1       14231       14231\n"
        "2,200,40\n"
    )
    result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert result.taxsimid.tolist() == [1, 2]
    assert result.siitax.tolist() == [20, 40]


def test_modern_build_stamp_is_reported(tmp_path):
    """Builds since August 2026 stamp "cd2026081819" instead of "cdate-..."."""
    output = tmp_path / "taxsim.csv"
    output.write_text('taxsimid,fiitax,siitax,"cd2026081819"\n1,100,20,0\n')
    runner = TaxsimRunner.__new__(TaxsimRunner)
    runner._parse_taxsim_output(str(output))
    assert runner.binary_build_date == "cd2026081819"


def test_invalid_records_are_not_silently_dropped(tmp_path):
    output = tmp_path / "taxsim.csv"
    output.write_text("taxsimid,fiitax,siitax\n1,100,20\nbroken,200,40\n")
    with pytest.warns(UserWarning, match="1 of 2 rows"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert len(result) == 2
    assert pd.isna(result.taxsimid.iloc[1])


def test_november_8_build_d1_d2_pairs_are_removed(tmp_path):
    """cd2026110817 prints " d1 <value> <value>" and " d2 <value> <value>"
    before Georgia 2024 records."""
    output = tmp_path / "taxsim.csv"
    output.write_text(
        "taxsimid,fiitax,siitax\n"
        " d1   580203.31250000000        0.0000000000000000     \n"
        " d2   0.0000000000000000        0.0000000000000000     \n"
        "1,100,20\n"
        " d1   3826.2631835937500        3826.2631835937500     \n"
        " d2   2080.0534241938767        2080.0534241938767     \n"
        "2,200,40\n"
    )
    result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert result.taxsimid.tolist() == [1, 2]
    assert result.siitax.tolist() == [20, 40]


def _parse_without_warnings(output):
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        return TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))


def test_may_2026_build_d2_lines_are_removed(tmp_path):
    """The 20260521 build prints six " d2" lines with four integers before a
    Utah record with a filer aged 73 or older (policyengine-taxsim#1425)."""
    output = tmp_path / "taxsim.csv"
    d2 = " d2       29126       25000         103         346\n"
    output.write_text(
        'taxsimid,fiitax,siitax,"cdate-20260521"\n1,100,20,0\n'
        + d2 * 6
        + "2,200,40,0\n3,300,60,0\n"
    )
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1, 2, 3]
    assert result.siitax.tolist() == [20, 40, 60]


def test_debug_lines_before_the_header_are_removed(tmp_path):
    """When the first record triggers them, the lines come before the
    header; the header must still be the taxsimid line."""
    output = tmp_path / "taxsim.csv"
    d2 = " d2       29126       25000         103         346\n"
    output.write_text(d2 * 6 + "taxsimid,fiitax,siitax\n2,200,40\n1,100,20\n")
    result = _parse_without_warnings(output)
    assert list(result.columns) == ["taxsimid", "fiitax", "siitax"]
    assert result.taxsimid.tolist() == [2, 1]


def test_two_integer_d1_to_d4_lines_are_removed(tmp_path):
    """d1-d4 with two integers each, in the spacing PolicyEngine/taxsim's
    09dc.for prints them."""
    output = tmp_path / "taxsim.csv"
    output.write_text(
        "taxsimid,fiitax,siitax\n"
        " d1       60000       40000\n"
        " d2        6500        6500\n"
        " d3       53500       33500\n"
        " d4        3360        1760\n"
        "1,100,20\n"
    )
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1]


def test_d5_table_lines_with_exponents_are_removed(tmp_path):
    """Values in exponent form, as tablki's d5 lines print them."""
    output = tmp_path / "taxsim.csv"
    output.write_text(
        "taxsimid,fiitax,siitax\n"
        " d5           1   10000.0000       0.00000000    \n"
        " d5           2   1.00000002E+20   500.000000    \n"
        "1,100,20\n"
    )
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1]


def test_unknown_lines_are_kept_and_reported(tmp_path):
    output = tmp_path / "taxsim.csv"
    output.write_text(
        'taxsimid,fiitax,siitax,"cd2026120313"\n1,100,20,0\n debug x=3\n2,200,40,0\n'
    )
    with pytest.warns(UserWarning) as record:
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    message = str(record[0].message)
    assert "1 of 3 rows" in message
    assert "cd2026120313" in message
    assert "' debug x=3'" in message
    assert len(result) == 3
    assert pd.isna(result.taxsimid.iloc[1])


def test_a_record_starting_with_d_is_not_skipped(tmp_path):
    """The debug pattern has no commas, so a malformed record is kept."""
    output = tmp_path / "taxsim.csv"
    output.write_text("taxsimid,fiitax,siitax\n1,100,20\nd1,200,40\n")
    with pytest.warns(UserWarning, match="1 of 2 rows"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert len(result) == 2
    assert result.fiitax.tolist() == [100, 200]
