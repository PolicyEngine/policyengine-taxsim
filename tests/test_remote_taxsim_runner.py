"""Tests for RemoteTaxsimRunner response parsing and multi-batch column ordering."""

import csv
from itertools import permutations

import pandas as pd
import pytest

from policyengine_taxsim.runners import remote_taxsim_runner as remote_mod
from policyengine_taxsim.runners.remote_taxsim_runner import RemoteTaxsimRunner


BASIC_COLUMNS = [
    "taxsimid",
    "year",
    "state",
    "fiitax",
    "siitax",
    "fica",
    "frate",
    "srate",
    "ficar",
    "tfica",
]

DETAIL_COLUMNS = [
    "v10",
    "v11",
    "v12",
    "v13",
    "v14",
    "v15",
    "v16",
    "v17",
    "v18",
    "v19",
    "v20",
    "v21",
    "v22",
    "v23",
    "v24",
    "v25",
    "v26",
    "v27",
    "v28",
    "v29",
    "v30",
    "v31",
    "v32",
    "v33",
    "v34",
    "v35",
    "v36",
    "v37",
    "v38",
    "v39",
    "v40",
    "v41",
    "staxbc",
    "srebate",
    "senergy",
    "sctc",
    "sptcr",
    "samt",
    "qbid",
    "niit",
    "addmed",
    "cares",
    "actc",
]


def _make_batch_response(
    rows: list[tuple[int, int]],
    stamp: str = "cd2026081819",
    stamp_token: str | None = None,
) -> str:
    """Build a realistic TAXSIM CSV response for a batch of (taxsimid, idtl) pairs."""
    first_idtl = rows[0][1]
    token = stamp_token if stamp_token is not None else f'"{stamp}"'
    if first_idtl == 2:
        header = ",".join(BASIC_COLUMNS + DETAIL_COLUMNS) + f",{token}"
    else:
        header = ",".join(BASIC_COLUMNS) + f",{token}"

    lines = [header]
    for tid, idtl in rows:
        basic = f"{tid}.,2019,5,3820.00,980.70,7650.00,0.00,0.00,0.00,3825.00"
        if idtl == 2:
            detail = ",".join(["50000.00"] + [".00"] * (len(DETAIL_COLUMNS) - 1))
            lines.append(f"{basic},{detail},0")
        else:
            lines.append(f"{basic},0")
    return "\n".join(lines) + "\n"


def _make_input(rows: list[tuple[int, int]]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "taxsimid": tid,
                "year": 2019,
                "state": 5,
                "mstat": 1,
                "page": 40,
                "pwages": 50000,
                "idtl": idtl,
            }
            for tid, idtl in rows
        ]
    )


def test_remote_batches_keep_widest_header_order_regardless_of_batch_order(monkeypatch):
    """Issue #1439: multi-batch remote runs keep the full-detail header order
    whether the idtl=0 batch or the idtl=2 batch arrives first."""
    monkeypatch.setattr(remote_mod, "BATCH_SIZE", 2)

    def fake_submit(self, csv_text: str) -> str:
        batch_df = pd.read_csv(pd.io.common.StringIO(csv_text))
        pairs = list(
            zip(batch_df["taxsimid"].astype(int), batch_df["idtl"].astype(int))
        )
        return _make_batch_response(pairs)

    monkeypatch.setattr(RemoteTaxsimRunner, "_submit_to_taxsim", fake_submit)

    basic_first = RemoteTaxsimRunner(_make_input([(1, 0), (2, 0), (3, 2), (4, 2)])).run(
        show_progress=False
    )
    detail_first = RemoteTaxsimRunner(
        _make_input([(3, 2), (4, 2), (1, 0), (2, 0)])
    ).run(show_progress=False)

    expected_cols = BASIC_COLUMNS + DETAIL_COLUMNS + ["cd2026081819"]
    assert list(basic_first.columns) == expected_cols
    assert list(detail_first.columns) == expected_cols

    pd.testing.assert_frame_equal(
        basic_first.sort_values("taxsimid").reset_index(drop=True),
        detail_first.sort_values("taxsimid").reset_index(drop=True),
    )

    basic_rows = basic_first[basic_first["taxsimid"].isin([1, 2])]
    assert basic_rows[DETAIL_COLUMNS].isna().all().all()
    assert basic_rows["cd2026081819"].tolist() == [0, 0]

    detail_rows = basic_first[basic_first["taxsimid"].isin([3, 4])]
    assert detail_rows["v10"].tolist() == [50000.0, 50000.0]
    assert detail_rows["cd2026081819"].tolist() == [0, 0]


def test_remote_concat_frames_is_permutation_invariant_with_ties_and_extras():
    """Equal-width frames from different builds and multiple narrower frames
    with distinct extra stamps produce one deterministic column order across
    every batch permutation."""
    old_wide = pd.DataFrame(
        [[1, 2019, 5, 100.0, 50.0, 0]],
        columns=["taxsimid", "year", "state", "fiitax", "rsv", "cd2026081819"],
    )
    new_wide = pd.DataFrame(
        [[2, 2019, 5, 200.0, 60.0, 0]],
        columns=["taxsimid", "year", "state", "fiitax", "v23", "cd2026120313"],
    )
    assert list(RemoteTaxsimRunner._concat_frames([old_wide, new_wide]).columns) == (
        list(RemoteTaxsimRunner._concat_frames([new_wide, old_wide]).columns)
    )

    wide = pd.DataFrame(
        [[1, 2019, 5, 200.0, 50000.0, 0]],
        columns=["taxsimid", "year", "state", "fiitax", "v10", "cd2026120313"],
    )
    narrow_a = pd.DataFrame(
        [[2, 2019, 5, 100.0, 0]],
        columns=["taxsimid", "year", "state", "fiitax", "cd2026081819"],
    )
    narrow_b = pd.DataFrame(
        [[3, 2019, 5, 150.0, 0]],
        columns=["taxsimid", "year", "state", "fiitax", "cd2026110817"],
    )

    expected_cols = [
        "taxsimid",
        "year",
        "state",
        "fiitax",
        "v10",
        "cd2026120313",
        "cd2026081819",
        "cd2026110817",
    ]
    for order in permutations([wide, narrow_a, narrow_b]):
        result = RemoteTaxsimRunner._concat_frames(list(order))
        assert list(result.columns) == expected_cols


@pytest.mark.parametrize(
    "stamp_token, expected_col, prefix",
    [
        ('"cd2026081819"', "cd2026081819", ""),
        ('"cdate-20260521"', "cdate-20260521", ""),
        (
            '"cdate-2025Aug23&params saltlim=10000  "',
            "cdate-2025Aug23&params saltlim=10000",
            "",
        ),
        ('"cd2026120313$params ratmul=1  "', "cd2026120313$params ratmul=1", ""),
        (
            ' "cd2026120313$params ratmul=1,ratmul=2  "',
            "cd2026120313$params ratmul=1,ratmul=2",
            "",
        ),
        (
            '\t"cd2026120313$params ratmul=1,ratmul=2  "',
            "cd2026120313$params ratmul=1,ratmul=2",
            "",
        ),
        (' "cd2026120313"  ', "cd2026120313", "\ufeff"),
    ],
)
def test_remote_parse_response_aligns_mixed_idtl_build_stamp(
    stamp_token, expected_col, prefix
):
    """Issue #1552 also applies to RemoteTaxsimRunner, including trailing
    commas, parameter-suffixed stamps, padded quoted headers, and UTF-8 BOMs."""
    response = prefix + _make_batch_response(
        [(1, 2), (2, 0), (3, 0)], stamp_token=stamp_token
    )
    # Add a trailing comma on row 3 to verify empty trailing fields still align.
    lines = response.splitlines()
    lines[3] = lines[3] + ","
    response = "\n".join(lines) + "\n"

    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)
    result = runner._parse_response(response)

    assert list(result.columns) == BASIC_COLUMNS + DETAIL_COLUMNS + [expected_col]
    assert result["v10"].iloc[0] == 50000.0
    assert result.loc[[1, 2], DETAIL_COLUMNS].isna().all().all()
    assert result[expected_col].tolist() == [0, 0, 0]


def test_remote_parse_response_rejects_idtl0_before_idtl2_in_one_batch():
    response = _make_batch_response([(1, 0), (2, 2)])
    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)
    with pytest.raises(ValueError, match="54 fields, more than the header's 11"):
        runner._parse_response(response)


def test_remote_parse_response_rejects_overflowed_basic_before_detail():
    """Overflowed Fortran IDs print as asterisks and must not be dropped into a
    truncated parse of the following 54-field record."""
    header = ",".join(BASIC_COLUMNS) + ',"cd2026120313"'
    overflow_row = (
        "**************,2024,5,4016.00,1096.16,7650.00,0.00,0.00,0.00,3825.00,0"
    )
    detail = ",".join(["50000.00"] + [".00"] * (len(DETAIL_COLUMNS) - 1))
    detail_row = f"2.,2024,5,4016.00,1096.16,7650.00,0.00,0.00,0.00,3825.00,{detail},0"
    response = "\n".join([header, overflow_row, detail_row]) + "\n"

    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)
    with pytest.raises(ValueError, match="54 fields, more than the header's 11"):
        runner._parse_response(response)


def test_remote_parse_response_preserves_multiline_quoted_field():
    response = _make_batch_response([(1, 2), (2, 0)]).replace(
        "50000.00", '"42\n000"', 1
    )
    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)
    result = runner._parse_response(response)
    assert result["v10"].iloc[0] == "42\n000"
    assert pd.isna(result["v10"].iloc[1])
    assert result["cd2026081819"].tolist() == [0, 0]


def test_remote_parse_and_concat_reject_duplicate_normalized_columns():
    response = 'taxsimid,v.10,v_10,"cd2026120313"\n1,10,20,0\n'
    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)
    with pytest.raises(ValueError, match="duplicate column names"):
        runner._parse_response(response)

    dup_frame = pd.DataFrame([[1, 10, 20]], columns=["taxsimid", "v_10", "v_10"])
    with pytest.raises(ValueError, match="duplicate column names"):
        RemoteTaxsimRunner._concat_frames([dup_frame, dup_frame])


def test_remote_parse_response_handles_long_fields_and_low_csv_limit():
    long_val = "X" * 131073
    response = f'taxsimid,state_name,"cd2026120313"\n1,"{long_val}",0\n'
    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)

    original = csv.field_size_limit(10)
    try:
        result = runner._parse_response(response)
        assert result["state_name"].iloc[0] == long_val
        assert csv.field_size_limit() == 10
    finally:
        csv.field_size_limit(original)


def test_remote_parse_response_recovers_numeric_ids_beside_overflowed_row():
    """An overflowed Fortran ID (**************) must not turn valid IDs into
    strings in the parsed DataFrame."""
    header = ",".join(BASIC_COLUMNS + DETAIL_COLUMNS) + ',"cd2026120313"'
    detail = ",".join(["50000.00"] + [".00"] * (len(DETAIL_COLUMNS) - 1))
    row1 = f"1.,2024,5,4016.00,1096.16,7650.00,0.00,0.00,0.00,3825.00,{detail},0"
    row2 = "**************,2024,5,4016.00,1096.16,7650.00,0.00,0.00,0.00,3825.00,0"
    row3 = "2.,2024,5,4016.00,1096.16,7650.00,0.00,0.00,0.00,3825.00,0"
    response = "\n".join([header, row1, row2, row3]) + "\n"

    result = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)._parse_response(response)
    assert result["taxsimid"].dtype == "Int64"
    assert int(result["taxsimid"].iloc[0]) == 1
    assert pd.isna(result["taxsimid"].iloc[1])
    assert int(result["taxsimid"].iloc[2]) == 2
    assert result["v10"].iloc[0] == 50000.0
    assert result.loc[[1, 2], DETAIL_COLUMNS].isna().all().all()
    assert result["cd2026120313"].tolist() == [0, 0, 0]


def test_remote_parse_response_accepts_trailing_spaces_after_header_quote():
    response = 'taxsimid,fiitax,"cd2026120313"  \r\n1,100,0\r\n'
    result = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)._parse_response(response)
    assert list(result.columns) == ["taxsimid", "fiitax", "cd2026120313"]
    assert result["taxsimid"].tolist() == [1]
    assert result["fiitax"].tolist() == [100]


def test_remote_parse_response_trailing_comma_on_header_still_aligns_stamp():
    lines = _make_batch_response(
        [(1, 2), (2, 0)], stamp_token=' "cd2026120313"  '
    ).splitlines()
    response = "\n".join(line + ",," for line in lines) + "\n"

    result = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)._parse_response(response)
    assert result["v10"].iloc[0] == 50000.0
    assert result.loc[1, DETAIL_COLUMNS].isna().all()
    assert result["cd2026120313"].tolist() == [0, 0]


def test_remote_parse_response_skips_comma_asterisk_diagnostic_and_accepts_multiline_header():
    response = (
        'taxsimid,fiitax,"cd2026120313$params a=1,\nb=2,c=3"\n'
        "1.,100.0,0\n"
        "*** Warning: output, truncated\n"
        "2.,200.0,0\n"
    )
    result = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)._parse_response(response)
    assert result["taxsimid"].tolist() == [1.0, 2.0]
    assert result["fiitax"].tolist() == [100.0, 200.0]


def test_remote_concat_frames_preserves_exact_int64_ids_across_float_batch():
    int_batch = pd.DataFrame(
        {
            "taxsimid": pd.array(
                [9007199254740992, 9007199254740993, pd.NA], dtype="Int64"
            ),
            "fiitax": [10.0, 20.0, 30.0],
        }
    )
    float_batch = pd.DataFrame({"taxsimid": [1.0], "fiitax": [40.0]})

    combined = RemoteTaxsimRunner._concat_frames([int_batch, float_batch])
    assert combined["taxsimid"].dtype == "Int64"
    assert int(combined["taxsimid"].iloc[0]) == 9007199254740992
    assert int(combined["taxsimid"].iloc[1]) == 9007199254740993
    assert pd.isna(combined["taxsimid"].iloc[2])
    assert int(combined["taxsimid"].iloc[3]) == 1


def test_remote_parse_response_diagnostics_with_quotes_do_not_swallow_rows():
    response = (
        "taxsimid,fiitax\n"
        "1,10\n"
        '*** Warning: output,"truncated\n'
        "2,20\n"
        '*** Warning: output,abc"\n'
        '  "3.",30  \r\n'
    )
    result = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)._parse_response(response)
    assert result["taxsimid"].tolist() == [1.0, 2.0, 3.0]
    assert result["fiitax"].tolist() == [10, 20, 30]


def test_remote_parse_response_recovers_large_dotted_ids_without_overflow_row():
    response = (
        'taxsimid,fiitax,"cd2026120313"\n'
        "8000000000000001.0,5,0\n"
        "8000000000000002.0,6,0\n"
        "9007199254740992.,10,0\n"
        "9007199254740993.,20,0\n"
    )
    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)
    batch1 = runner._parse_response(response)
    batch2 = runner._parse_response('taxsimid,fiitax,"cd2026120313"\n1.,30,0\n')

    expected = [
        8000000000000001,
        8000000000000002,
        9007199254740992,
        9007199254740993,
    ]
    assert [int(x) for x in batch1["taxsimid"]] == expected
    combined = RemoteTaxsimRunner._concat_frames([batch1, batch2])
    assert [int(x) for x in combined["taxsimid"]] == [*expected, 1]


def test_remote_parse_response_bom_after_diagnostic_and_trailing_padding():
    lines = _make_batch_response([(1, 2), (2, 0)], stamp="cd2026120313").splitlines()
    lines[0] = "\ufeff" + lines[0]
    lines[1] = lines[1] + ",  "
    lines[2] = lines[2] + ",  "
    response = "TAXSIM: info\n" + "\n".join(lines) + "\r\n"

    result = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)._parse_response(response)
    assert result.columns[0] == "taxsimid"
    assert result["v10"].iloc[0] == 50000.0
    assert pd.isna(result["v10"].iloc[1])
    assert result["cd2026120313"].tolist() == [0, 0]

    # Quoted whitespace with extra trailing commas stays preserved as populated.
    short_hdr = ",".join(BASIC_COLUMNS + ["v10", "v11"]) + ',"cd2026120313"\n'
    quoted_resp = (
        short_hdr
        + "1,2024,5,100,20,30,10,5,7.65,15,50000,100,0,  \r\n"
        + '2,2024,5,100,20,30,10,5,7.65,15,7,"  ",,\n'
    )
    qres = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)._parse_response(quoted_resp)
    assert qres["v10"].iloc[1] == 7.0
    assert pd.isna(qres["cd2026120313"].iloc[1])

    with pytest.raises(ValueError, match="line 1:"):
        RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)._parse_response(
            'taxsimid,"fiitax"x\n1,10\n2,20\n'
        )


def test_remote_parse_response_strict_decimal_context_and_int64_min_beside_blank():
    import decimal

    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)
    with decimal.localcontext() as ctx:
        ctx.traps[decimal.FloatOperation] = True
        parsed = runner._parse_response("taxsimid,fiitax\n1.,100\n")
    assert parsed["taxsimid"].tolist() == [1.0]
    assert parsed["fiitax"].tolist() == [100]

    min_resp = "taxsimid,fiitax\n-9223372036854775808,10\n,20\n"
    result = runner._parse_response(min_resp)
    assert result["taxsimid"].dtype == "Int64"
    assert int(result["taxsimid"].iloc[0]) == -(2**63)
    assert pd.isna(result["taxsimid"].iloc[1])
    assert result["fiitax"].tolist() == [10, 20]


def test_remote_parse_response_unstamped_width_and_quoted_empty_trailing_fields():
    runner = RemoteTaxsimRunner.__new__(RemoteTaxsimRunner)

    # Unstamped headers accept trailing empty fields ("," or ',""') and reject spaces.
    for trailing in ["", '""']:
        ok = runner._parse_response(f"taxsimid,fiitax\n1,10,{trailing}\n")
        assert ok["taxsimid"].tolist() == [1]
        assert ok["fiitax"].tolist() == [10]
    for trailing in ["  ", '"  "']:
        with pytest.raises(ValueError, match="has 3 fields, more than the header's 2"):
            runner._parse_response(f"taxsimid,fiitax\n1,10,{trailing}\n")

    # Stamped extended headers trim quoted zero-length trailing fields (csv.QUOTE_ALL).
    short_hdr = ",".join(BASIC_COLUMNS + ["v10", "v11"]) + ',"cd2026120313"\n'
    quoted_resp = (
        short_hdr
        + '"1","2024","5","100","20","30","10","5","7.65","15","50000","100","0",""\n'
        + '"2","2024","5","100","20","30","10","5","7.65","15","0",""\n'
    )
    res = runner._parse_response(quoted_resp)
    assert res["v10"].iloc[0] == 50000.0
    assert pd.isna(res["v10"].iloc[1])
    assert res["cd2026120313"].tolist() == [0, 0]
