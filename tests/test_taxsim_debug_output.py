"""TAXSIM debug counters are not household records."""

import csv
import warnings
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import thread_time

import pandas as pd
import pytest
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner


def _write_output(tmp_path, text, name="taxsim.csv"):
    output = tmp_path / name
    output.write_text(text, encoding="utf-8", newline="")
    return output


def test_known_debug_lines_are_removed(tmp_path):
    output = _write_output(
        tmp_path,
        "taxsimid,fiitax,siitax,cdate-test\n1,100,20,0\n d3        1257\n d4        1257           0\n2,200,40,0\n",
    )
    runner = TaxsimRunner.__new__(TaxsimRunner)
    result = runner._parse_taxsim_output(str(output))
    assert result.taxsimid.tolist() == [1, 2]
    assert result.fiitax.tolist() == [100, 200]
    assert runner.binary_build_date == "test"


def test_october_build_d1_lines_are_removed(tmp_path):
    """cd2026100817 prints " d1   <value>" before Minnesota 2024-2025 records."""
    output = _write_output(
        tmp_path,
        "taxsimid,fiitax,siitax\n"
        " d1   0.0000000000000000     \n"
        "1,100,20\n"
        " d1   80.661443071428039     \n"
        " d1   -3     \n"
        "2,200,40\n",
    )
    result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert result.taxsimid.tolist() == [1, 2]
    assert result.siitax.tolist() == [20, 40]


def test_october_27_build_d1_pairs_are_removed(tmp_path):
    """cd2026102718 prints " d1 <integer> <integer>" before Colorado 2021
    records."""
    output = _write_output(
        tmp_path,
        "taxsimid,fiitax,siitax\n"
        " d1           0           0\n"
        "1,100,20\n"
        " d1       14231       14231\n"
        "2,200,40\n",
    )
    result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert result.taxsimid.tolist() == [1, 2]
    assert result.siitax.tolist() == [20, 40]


def test_modern_build_stamp_is_reported(tmp_path):
    """Builds since August 2026 stamp "cd2026081819" instead of "cdate-..."."""
    output = _write_output(
        tmp_path, 'taxsimid,fiitax,siitax,"cd2026081819"\n1,100,20,0\n'
    )
    runner = TaxsimRunner.__new__(TaxsimRunner)
    runner._parse_taxsim_output(str(output))
    assert runner.binary_build_date == "cd2026081819"


def test_invalid_records_are_not_silently_dropped(tmp_path):
    output = _write_output(
        tmp_path, "taxsimid,fiitax,siitax\n1,100,20\nbroken,200,40\n"
    )
    with pytest.warns(UserWarning, match="1 of 2 rows"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert len(result) == 2
    assert pd.isna(result.taxsimid.iloc[1])


def test_november_8_build_d1_d2_pairs_are_removed(tmp_path):
    """cd2026110817 prints " d1 <value> <value>" and " d2 <value> <value>"
    before Georgia 2024 records."""
    output = _write_output(
        tmp_path,
        "taxsimid,fiitax,siitax\n"
        " d1   580203.31250000000        0.0000000000000000     \n"
        " d2   0.0000000000000000        0.0000000000000000     \n"
        "1,100,20\n"
        " d1   3826.2631835937500        3826.2631835937500     \n"
        " d2   2080.0534241938767        2080.0534241938767     \n"
        "2,200,40\n",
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
    d2 = " d2       29126       25000         103         346\n"
    output = _write_output(
        tmp_path,
        'taxsimid,fiitax,siitax,"cdate-20260521"\n1,100,20,0\n'
        + d2 * 6
        + "2,200,40,0\n3,300,60,0\n",
    )
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1, 2, 3]
    assert result.siitax.tolist() == [20, 40, 60]


def test_debug_lines_before_the_header_are_removed(tmp_path):
    """When the first record triggers them, the lines come before the
    header; the header must still be the taxsimid line."""
    d2 = " d2       29126       25000         103         346\n"
    output = _write_output(
        tmp_path, d2 * 6 + "taxsimid,fiitax,siitax\n2,200,40\n1,100,20\n"
    )
    result = _parse_without_warnings(output)
    assert list(result.columns) == ["taxsimid", "fiitax", "siitax"]
    assert result.taxsimid.tolist() == [2, 1]


def test_two_integer_d1_to_d4_lines_are_removed(tmp_path):
    """d1-d4 with two integers each, in the spacing PolicyEngine/taxsim's
    09dc.for prints them."""
    output = _write_output(
        tmp_path,
        "taxsimid,fiitax,siitax\n"
        " d1       60000       40000\n"
        " d2        6500        6500\n"
        " d3       53500       33500\n"
        " d4        3360        1760\n"
        "1,100,20\n",
    )
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1]


def test_d5_table_lines_with_exponents_are_removed(tmp_path):
    """Values in exponent form, as tablki's d5 lines print them."""
    output = _write_output(
        tmp_path,
        "taxsimid,fiitax,siitax\n"
        " d5           1   10000.0000       0.00000000    \n"
        " d5           2   1.00000002E+20   500.000000    \n"
        "1,100,20\n",
    )
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1]


def test_unknown_lines_are_kept_and_reported(tmp_path):
    output = _write_output(
        tmp_path,
        'taxsimid,fiitax,siitax,"cd2026120313"\n1,100,20,0\n debug x=3\n2,200,40,0\n',
    )
    with pytest.warns(UserWarning) as record:
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    message = str(record[0].message)
    assert "1 of 3 rows" in message
    assert "cd2026120313" in message
    assert "' debug x=3'" in message
    assert len(result) == 3
    assert pd.isna(result.taxsimid.iloc[1])


def test_debug_like_line_with_a_nonnumeric_suffix_is_rejected_quickly(tmp_path):
    line = "d5 " + "123456 " * 8 + "unknown\n"
    # Measure only the match, excluding disk IO, pandas and scheduler delays.
    start = thread_time()
    assert TaxsimRunner._DEBUG_LINE.fullmatch(line) is None
    assert thread_time() - start < 0.05

    output = _write_output(tmp_path, "taxsimid,fiitax\n" + line)
    with pytest.warns(UserWarning, match="1 of 1 rows.*123456 unknown"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert len(result) == 1
    assert pd.isna(result.taxsimid.iloc[0])


def test_a_record_starting_with_d_is_not_skipped(tmp_path):
    """The debug pattern has no commas, so a malformed record is kept."""
    output = _write_output(tmp_path, "taxsimid,fiitax,siitax\n1,100,20\nd1,200,40\n")
    with pytest.warns(UserWarning, match="1 of 2 rows"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert len(result) == 2
    assert result.fiitax.tolist() == [100, 200]


@pytest.mark.parametrize("line", ["d3 1", "d5 1"])
def test_a_quoted_field_spanning_lines_is_one_record(tmp_path, line):
    """The line-by-line parser on main keeps the entire field, including
    "d3 1", but drops the following Utah record."""
    output = _write_output(
        tmp_path, f'taxsimid,state_name\n1,"New\n{line}\nYork"\n2,Utah\n'
    )
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1, 2]
    assert result.state_name.tolist() == [f"New\n{line}\nYork", "Utah"]


def test_crlf_inside_a_quoted_field_is_preserved(tmp_path):
    output = _write_output(
        tmp_path, 'taxsimid,state_name\r\n1,"New\r\nYork"\r\n2,Utah\r\n'
    )
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1, 2]
    assert result.state_name.tolist() == ["New\r\nYork", "Utah"]


def test_a_debug_line_after_a_multiline_record_is_removed(tmp_path):
    output = _write_output(tmp_path, 'taxsimid,fiitax\n1,"100\n"\n d5 1\n2,200\n')
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1, 2]


def test_unknown_text_before_the_header_is_an_error(tmp_path):
    """Never let a leftover line become the header."""
    output = _write_output(
        tmp_path, " d2 1 2 3 4\n d5 Infinity\ntaxsimid,fiitax\n1,100\nbad,200\n"
    )
    with pytest.raises(Exception, match="before its taxsimid header"):
        TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))


@pytest.mark.parametrize(
    "text, error",
    [
        (
            'taxsimid,state_name\n1,"Basic Output:\n1. Record ID: 123.\n"\n2,"Utah"x\n',
            "line 5",
        ),
        (
            'taxsimid,fiitax\n1,10\n2,"broken\nBasic Output:\n  1. Record ID: 3.\n',
            "line 5: unexpected end of data",
        ),
        (
            # mixed_idtl_basic_first followed by Utah idtl=5, reduced to
            # the original record widths and the verbose ID section.
            "taxsimid,year,state,fiitax,siitax,fica,frate,srate,ficar,tfica,cd2026081819\n"
            f"1{',0' * 10}\n2{',0' * 53}\n"
            " NBER TAXSIM @(#) $Version of: 20260521\n"
            " Basic Output:\n  1. Record ID: 2.\n  3. State (SOI code): 45 Utah\n",
            "line 3 has 54 fields, more than the header's 11",
        ),
    ],
)
def test_verbose_text_cannot_hide_a_csv_error(tmp_path, text, error):
    output = _write_output(tmp_path, text)
    with pytest.raises(ValueError, match=error):
        TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))


@pytest.mark.parametrize(
    "prefix", ["", " Input Data:\n", " NBER TAXSIM @(#) $Version of: 20260521\n"]
)
def test_verbose_output_without_a_csv_header(tmp_path, prefix):
    output = _write_output(
        tmp_path,
        prefix + " d2 1 2 3 4\n Basic Output:\n  1. Record ID: 2.\n"
        "  3. State (SOI code): 45 Utah\n"
        " Marginal Rates wrt  Earner\n  7. Federal Marginal Rate: 12.50\n",
    )
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [2]
    assert result.state_name.tolist() == ["Utah"]
    assert result.frate.tolist() == [12.5]


def test_a_trailing_comma_does_not_shift_columns(tmp_path):
    output = _write_output(
        tmp_path, "taxsimid,fiitax,siitax\n d2 1 2 3 4\nbroken,10,20,\n2,30,40\n"
    )
    with pytest.warns(UserWarning, match="1 of 2 rows") as record:
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert "'broken,10,20,'" in str(record[0].message)
    assert pd.isna(result.taxsimid.iloc[0])
    assert result.taxsimid.iloc[1] == 2
    assert result.fiitax.tolist() == [10, 30]
    assert result.siitax.tolist() == [20, 40]


def test_a_nonempty_extra_field_is_an_error(tmp_path):
    output = _write_output(tmp_path, "taxsimid,fiitax,siitax\n1,10,20,99\n2,30,40\n")
    with pytest.raises(Exception, match="more than the header's 3"):
        TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))


def test_quoted_spaces_past_the_header_are_not_empty(tmp_path):
    output = _write_output(tmp_path, 'taxsimid,fiitax\n1,10,"  "\n')
    with pytest.raises(
        ValueError, match="line 2 has 3 fields, more than the header's 2"
    ):
        TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))


def test_whitespace_only_lines_are_not_rows(tmp_path):
    """A form feed or other whitespace-only line is blank, so it neither adds
    a NaN-id row nor shifts the rows the warning names."""
    output = _write_output(tmp_path, 'taxsimid,fiitax\n1,"100\n"\n2,200\n\f\n\u00a0\n')
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1, 2]


def test_the_warning_names_the_malformed_record_after_a_multiline_one(tmp_path):
    output = _write_output(tmp_path, 'taxsimid,fiitax\n1,"100\n"\n\nbad,200\n3,300\n')
    with pytest.warns(UserWarning, match="1 of 3 rows") as record:
        TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert "First: 'bad,200'" in str(record[0].message)


def test_warnings_as_errors_raise_the_warning_not_the_batch(tmp_path):
    """A caller that turns warnings into errors gets the bounded warning, not
    the verbose fallback with the whole file."""
    output = _write_output(tmp_path, "taxsimid,fiitax\n1,100\nbad,200\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error", UserWarning)
        with pytest.raises(UserWarning) as raised:
            TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert "'bad,200'" in str(raised.value)
    assert "1,100" not in str(raised.value)


def test_the_build_comes_from_this_file_only(tmp_path):
    runner = TaxsimRunner.__new__(TaxsimRunner)
    stamped = _write_output(
        tmp_path, "taxsimid,fiitax,cd2026120313\n1,10,0\n", "stamped.csv"
    )
    runner._parse_taxsim_output(str(stamped))
    unstamped = _write_output(tmp_path, "taxsimid,fiitax\nbad,20\n", "unstamped.csv")
    with pytest.warns(UserWarning, match="binary build unknown"):
        runner._parse_taxsim_output(str(unstamped))


def _parse_error(output):
    with pytest.raises(Exception) as raised:
        TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    return str(raised.value)


@pytest.mark.parametrize(
    "text",
    [
        'taxsimid,fiitax\n1,"100\n2,200\n3,300\n',
        'taxsimid,fiitax\n"1,100\n2,200\n3,300\n',
    ],
)
def test_an_unclosed_quote_is_an_error(tmp_path, text):
    """An unclosed quote never swallows the records after it, and the error
    doesn't repeat them."""
    output = _write_output(tmp_path, text)
    message = _parse_error(output)
    assert "unexpected end of data" in message
    assert "2,200" not in message and "3,300" not in message


def test_a_quoted_whitespace_record_stays_a_row(tmp_path):
    output = _write_output(tmp_path, 'taxsimid,fiitax\n1,10\n"  "\nbad,20\n')
    with pytest.warns(UserWarning, match="2 of 3 rows") as record:
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert result.fiitax.tolist()[::2] == [10, 20]
    message = str(record[0].message)
    assert "'\"  \"'" in message and "'bad,20'" in message


def test_a_carriage_return_inside_a_field_stays_there(tmp_path):
    output = tmp_path / "taxsim.csv"
    output.write_bytes(b'taxsimid,state_name\n1,"New\r123"\n2,Utah\n')
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1, 2]
    assert result.state_name.tolist() == ["New\r123", "Utah"]


def test_a_width_error_names_only_its_record(tmp_path):
    output = _write_output(tmp_path, "taxsimid,fiitax\n1,10,99\n2,20\n")
    message = _parse_error(output)
    assert "line 2" in message and "'1,10,99'" in message
    assert "2,20" not in message


def test_a_padded_taxsimid_header_is_taxsimid(tmp_path):
    output = _write_output(tmp_path, " taxsimid ,fiitax\nbad,200\n")
    with pytest.warns(UserWarning, match="1 of 1 rows"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert list(result.columns) == ["taxsimid", "fiitax"]


def test_a_byte_order_mark_is_not_part_of_the_header(tmp_path):
    output = tmp_path / "taxsim.csv"
    output.write_bytes("\ufefftaxsimid,fiitax\n1,10\n".encode("utf-8"))
    result = _parse_without_warnings(output)
    assert result.taxsimid.tolist() == [1]


@pytest.mark.parametrize(
    "text", ["taxsimid,fiitax\nTrue,100\n", "taxsimid,fiitax\nTrue,100\n,\n"]
)
def test_a_boolean_taxsimid_is_reported(tmp_path, text):
    output = _write_output(tmp_path, text)
    with pytest.warns(UserWarning, match="'True,100'"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert pd.isna(result.taxsimid.iloc[0])


def test_a_long_field_is_kept(tmp_path):
    name = "X" * 131073
    output = _write_output(tmp_path, f'taxsimid,state_name\n1,"{name}"\n')
    result = _parse_without_warnings(output)
    assert result.state_name.tolist() == [name]


def test_overlapping_parses_restore_the_csv_field_limit(monkeypatch):
    many_rows = "taxsimid,fiitax\n" + "1,100\n" * 25000
    name = "Y" * 160000
    long_field = f"taxsimid,state_name\n1,{name}\n"
    first_header = Event()
    second_header = Event()
    reader = csv.reader

    def synchronized_lines(lines):
        lines = iter(lines)
        header = next(lines)
        yield header
        # Start B after A reads its header. If reads are serialized, let
        # A finish. Otherwise hold B's long field until A restores the limit.
        if header == "taxsimid,fiitax\n":
            first_header.set()
            second_header.wait(timeout=0.5)
        else:
            second_header.set()
            first.result(timeout=5)
        yield from lines

    def parse(text):
        return TaxsimRunner.__new__(TaxsimRunner)._taxsim_csv_records(text)

    monkeypatch.setattr(
        csv, "reader", lambda lines, **kw: reader(synchronized_lines(lines), **kw)
    )
    original = csv.field_size_limit(131072)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(parse, many_rows)
            assert first_header.wait(timeout=5)
            second = pool.submit(parse, long_field)
            _, rows = first.result()
            _, long_rows = second.result()
            assert len(rows) == 25000
            assert long_rows == [(f"1,{name}\n", ["1", name])]
        assert csv.field_size_limit() == 131072
    finally:
        csv.field_size_limit(original)


@pytest.mark.parametrize(
    "code, name",
    [
        (45, "Utah"),
        (31, "New Jersey"),
        (34, "North Carolina"),
        (9, "DC"),
        (9, "District of Columbia"),
        (0, "none"),
    ],
)
def test_verbose_output_keeps_the_whole_state_name(tmp_path, code, name):
    # TAXSIM writes the code, eight blanks and the name in a 20-character
    # field (out.for format 5: a31,i11,8x,a20).
    output = _write_output(
        tmp_path,
        " Basic Output:\n  1. Record ID: 2.\n"
        f"      3. State (SOI code):        {code:11d}        {name:<20s}\n",
    )
    result = _parse_without_warnings(output)
    assert result.state.tolist() == [code]
    assert result.state_name.tolist() == [name]


def test_verbose_state_name_from_issue_1580(tmp_path):
    # Reproduce #1580's synthetic substitution of "30 New Jersey" for
    # "45 Utah". SOI code 30 is really New Hampshire.
    output = _write_output(
        tmp_path, " Basic Output:\n  3. State (SOI code): 30 New Jersey\n"
    )
    result = _parse_without_warnings(output)
    assert result.state_name.tolist() == ["New Jersey"]


@pytest.mark.parametrize(
    "first, second",
    [
        ("+1152921504606846976", "2."),
        ("+1152921504606846976", "2.5"),
        ("9223372036854775808 ", "2"),
    ],
)
def test_valid_taxsimids_keep_csv_inference(tmp_path, first, second):
    output = _write_output(tmp_path, f"taxsimid,fiitax\n{first},1\n{second},2\n")
    # Reading as strings first can change both float rounding and dtype.
    expected = pd.to_numeric(pd.read_csv(output).taxsimid, errors="coerce")
    result = _parse_without_warnings(output)
    pd.testing.assert_series_equal(result.taxsimid, expected, check_exact=True)


def test_malformed_taxsimid_cannot_duplicate_a_valid_id(tmp_path):
    output = _write_output(tmp_path, "taxsimid,fiitax,siitax\n_1,99,0\n1,0,0\n")
    with pytest.warns(UserWarning, match="1 of 2 rows.*'_1,99,0'"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert pd.isna(result.taxsimid.iloc[0])
    assert result.loc[result.taxsimid == 1, "fiitax"].tolist() == [0]


def test_exact_recovery_uses_original_tokens_up_to_signed_limits(tmp_path):
    output = _write_output(
        tmp_path,
        "taxsimid,fiitax\n-9223372036854775808,1\n9223372036854775807,2\n"
        "9.007199254740993e15,3\n,4\n",
    )
    with pytest.warns(UserWarning, match="1 of 4 rows"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert result.taxsimid.dtype == "Int64"
    assert result.taxsimid.dropna().tolist() == [-(2**63), 2**63 - 1, 2**53 + 1]


@pytest.mark.parametrize("other", ["2.5", "9223372036854775808", "inf"])
def test_ids_that_cannot_use_int64_keep_float_fallback(tmp_path, other):
    output = _write_output(
        tmp_path, f"taxsimid,fiitax\n9007199254740993,1\n{other},2\nbad,3\n"
    )
    with pytest.warns(UserWarning, match="1 of 3 rows.*'bad,3'"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    expected = pd.to_numeric(pd.read_csv(output).taxsimid, errors="coerce")
    assert result.taxsimid.dtype == "float64"
    pd.testing.assert_series_equal(result.taxsimid, expected, check_exact=True)


@pytest.mark.parametrize("bad", ["True", "", "abc"])
def test_a_large_taxsimid_stays_exact_beside_a_missing_one(tmp_path, bad):
    output = _write_output(tmp_path, f"taxsimid,fiitax\n9007199254740993,1\n{bad},2\n")
    with pytest.warns(UserWarning, match="1 of 2 rows"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    # Compare as Python ints: numpy compares 9007199254740992.0 equal to
    # 9007199254740993 because it converts the int to a float.
    assert int(result.taxsimid.iloc[0]) == 9007199254740993
    assert result.taxsimid.dtype == "Int64"
    assert pd.isna(result.taxsimid.iloc[1])
    assert result.fiitax.tolist() == [1, 2]


def test_large_taxsimids_without_a_missing_one_stay_exact(tmp_path):
    output = _write_output(tmp_path, "taxsimid,fiitax\n9007199254740993,1\n2,2\n")
    result = _parse_without_warnings(output)
    assert result.taxsimid.dtype == "int64"
    assert [int(i) for i in result.taxsimid] == [9007199254740993, 2]


def test_a_fractional_taxsimid_beside_a_missing_one_stays_a_number(tmp_path):
    output = _write_output(tmp_path, "taxsimid,fiitax\n1.5,1\nTrue,2\n")
    with pytest.warns(UserWarning, match="1 of 2 rows"):
        result = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(str(output))
    assert result.taxsimid.iloc[0] == 1.5
    assert pd.isna(result.taxsimid.iloc[1])
