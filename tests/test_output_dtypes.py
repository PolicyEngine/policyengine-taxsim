"""Check numeric dtypes in PolicyEngine and stitched runner tables.

Rounding in float32 leaves 4009.20 stored as 4009.199951171875.
That artifact shows up when the stitched runner widens the amount column.
After scaling by 100, float32 spacing is half a cent at $41,943.04 and
reaches one cent at $83,886.08. At $44,737.546875, scaling in float32
creates a half-cent tie and rounds down instead of up.
These dtype and precision checks are for tables, with separate cases for
CSV text and Stata storage.
"""

import csv
import decimal
import io
import math
import re
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd
import pytest
from click.testing import CliRunner
from hypothesis import HealthCheck, Phase, example, given, settings
from hypothesis import strategies as st

from policyengine_taxsim.cli import cli
from policyengine_taxsim.core.io import write_output
from policyengine_taxsim.core.output_dtypes import (
    IDENTIFIER_COLUMNS,
    identifiers_as_integers,
    round_float64,
)
from policyengine_taxsim.runners import PolicyEngineRunner, StitchedRunner
from policyengine_taxsim.runners import stitched_runner
from policyengine_taxsim.runners.policyengine_runner import TaxsimMicrosimDataset
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

RATE_COLUMNS = ("frate", "srate", "ficar")

PE_YEARS = (2021, 2022, 2023, 2024, 2025)
TAXSIM_YEARS = (1995, 2005, 2015, 2019, 2020)

WHOLE_NUMBER = re.compile(r"-?\d+")
AMOUNT = re.compile(r"-?\d+(\.\d{1,2})?")
RATE = re.compile(r"-?\d+(\.\d{1,4})?")
BUILD_MARKER = re.compile(
    r"cdate[-_].+|cd\d{10}|taxsim(?:_(?:0|[1-9]\d*)){3}(?:_[0-9a-z]+)*"
)


def decimals_of(column):
    return 4 if column in RATE_COLUMNS else 2


def assert_number_types(df):
    """Check runner identifiers, amounts, rates and TAXSIM metadata."""
    for column in IDENTIFIER_COLUMNS:
        assert pd.api.types.is_integer_dtype(df[column].dtype), (
            f"{column} is {df[column].dtype}"
        )
    for column in df.columns:
        if column in IDENTIFIER_COLUMNS or column == "state_name":
            continue
        if BUILD_MARKER.fullmatch(column):
            marker = df[column].dropna()
            assert not marker.empty and marker.eq(0).all()
            continue
        dtype = df[column].dtype
        assert dtype == np.float64, f"{column} is {dtype}"
        values = df[column].to_numpy()
        rounded = np.round(values, decimals_of(column))
        assert np.array_equal(values, rounded, equal_nan=True), (
            f"{column} holds {values[values != rounded][:3]}"
        )


def assert_csv_text(text):
    """Check the CSV cells for the inputs that exercise that interface."""
    rows = list(csv.reader(io.StringIO(text)))
    header, records = rows[0], rows[1:]
    assert header[:3] == list(IDENTIFIER_COLUMNS)
    assert records
    for record in records:
        assert len(record) == len(header)
        for column, cell in zip(header, record):
            if column in IDENTIFIER_COLUMNS:
                assert WHOLE_NUMBER.fullmatch(cell), f"{column} printed as {cell}"
            elif BUILD_MARKER.fullmatch(column):
                assert cell in ("", "0", "0.0")
            elif cell:
                pattern = RATE if column in RATE_COLUMNS else AMOUNT
                assert pattern.fullmatch(cell), f"{column} printed as {cell}"


def holds_cents_float32_cannot(df):
    """Check that a fixture exercises amounts that lose cents in float32."""
    columns = [
        column
        for column in df.columns
        if column not in (*IDENTIFIER_COLUMNS, *RATE_COLUMNS, "state_name")
        and not BUILD_MARKER.fullmatch(column)
    ]
    amounts = df[columns].to_numpy(dtype=np.float64)
    amounts = amounts[np.isfinite(amounts)]
    return bool((amounts != amounts.astype(np.float32).astype(np.float64)).any())


def assert_policyengine_rows_match(stitched, alone):
    assert stitched.columns[: len(alone.columns)].equals(alone.columns)
    policyengine_columns = stitched.iloc[:, : len(alone.columns)]
    pd.testing.assert_frame_equal(policyengine_columns, alone)
    assert policyengine_columns.to_csv(index=False) == alone.to_csv(index=False)


# ---------------------------------------------------------------------------
# Rounding
# ---------------------------------------------------------------------------

float32_amounts = st.floats(width=32, allow_nan=False, allow_infinity=False)


def test_rounding_in_32_bits_was_the_defect():
    computed = np.float32(4009.2)
    in_32_bits = np.round(np.array([computed]), 2)
    assert in_32_bits.dtype == np.float32
    assert float(in_32_bits[0]) == 4009.199951171875

    assert round_float64(np.array([computed])).tolist() == [4009.2]
    # Scaling in float32 creates a tie and rounds to the lower even cent.
    stored = np.array([44737.546875], dtype=np.float32)
    assert f"{np.round(stored, 2)[0]:.2f}" == "44737.54"
    assert round_float64(stored).tolist() == [44737.55]


@settings(
    max_examples=500,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
@given(st.lists(float32_amounts, min_size=1, max_size=20))
def test_float32_rounding_agrees_with_exact_decimal_arithmetic(values):
    computed = np.array(values, dtype=np.float32)

    rounded = round_float64(computed)

    assert rounded.dtype == np.float64
    with decimal.localcontext() as context:
        context.prec = 50
        cent = decimal.Decimal("0.01")
        exact = [
            float(
                decimal.Decimal(float(value)).quantize(
                    cent, rounding=decimal.ROUND_HALF_EVEN
                )
            )
            for value in computed
        ]
    assert rounded.tolist() == exact
    assert np.array_equal(rounded, np.round(rounded, 2))


@settings(max_examples=500, deadline=None)
@given(
    values=st.lists(
        st.floats(min_value=-1e9, max_value=1e9, allow_nan=False),
        min_size=1,
        max_size=20,
    ),
    decimals=st.sampled_from([2, 4]),
    width=st.sampled_from([np.float32, np.float64]),
)
def test_rounded_values_equal_themselves_rounded(values, decimals, width):
    computed = np.array(values, dtype=width)

    rounded = round_float64(computed, decimals)

    assert rounded.dtype == np.float64
    assert np.array_equal(rounded, np.round(rounded, decimals))
    # Never further from the computed value than half a unit in the last
    # place kept, apart from float64's own error in scaling by a power of 10.
    distance = np.abs(rounded - computed.astype(np.float64))
    assert (distance <= 0.5 * 10.0**-decimals + 1e-6).all()


def test_rounding_keeps_missing_values():
    rounded = round_float64(np.array([np.nan, 1.005], dtype=np.float32))
    assert math.isnan(rounded[0]) and rounded[1] == 1.0


@pytest.mark.parametrize(("value", "expected"), [(2.675, 2.68), (16.055, 16.06)])
def test_float64_amounts_follow_numpy_rounding(value, expected):
    assert round_float64(np.array([value], dtype=np.float64)).tolist() == [expected]


@pytest.mark.parametrize("decimals", [2, 4])
def test_rounding_preserves_large_finite_and_special_values(decimals):
    largest_safe = np.finfo(np.float64).max / 10**decimals
    overflowing = np.nextafter(largest_safe, np.inf)
    values = np.array(
        [largest_safe, overflowing, 1e308, -1e308, np.nan, np.inf, -np.inf, -0.0]
    )

    rounded = round_float64(values, decimals)

    assert rounded.dtype == np.float64
    np.testing.assert_array_equal(rounded, values)
    assert np.signbit(rounded[-1])


def test_policyengine_marginal_rates_round_to_four_places_in_float64():
    runner = PolicyEngineRunner(pd.DataFrame({"year": [2023], "state": [6]}))
    sim = Mock()
    sim.branches = {runner._MTR_BRANCH: Mock()}
    sim.calculate.side_effect = [[0.0], [True], [False]]
    sim.map_result.side_effect = [[0.0], [0.0]]
    sim.populations = {"tax_unit": Mock(members_entity_id=[0])}
    deltas = [
        np.array([value], dtype=np.float32) for value in (0, 0, 12.345703125, -1.234375)
    ]

    with (
        patch.object(runner, "_calc_tax_unit", side_effect=deltas),
        patch.object(runner, "_wage_perturbation_branch"),
    ):
        rates = runner._compute_marginal_rates(sim, "2023", runner.input_df)

    assert rates["frate"].dtype == rates["srate"].dtype == np.float64
    assert rates["frate"].tolist() == [12.3457]
    assert rates["srate"].tolist() == [-1.2344]


# ---------------------------------------------------------------------------
# Identifier columns
# ---------------------------------------------------------------------------

# Consecutive integers representable exactly in float64.
whole_numbers = st.integers(min_value=-(2**53), max_value=2**53)
not_whole_numbers = st.one_of(
    st.sampled_from([math.nan, math.inf, -math.inf, 2.0**63, -(2.0**64), 1e300]),
    st.floats(min_value=-1e6, max_value=1e6, allow_nan=False).filter(
        lambda value: value != int(value)
    ),
)


@settings(max_examples=300, deadline=None)
@given(
    values=st.lists(whole_numbers, min_size=1, max_size=20),
    column=st.sampled_from(IDENTIFIER_COLUMNS),
    dtype=st.sampled_from(["float64", "Float64"]),
)
def test_whole_number_identifiers_become_int64(values, column, dtype):
    df = pd.DataFrame({column: pd.array(values, dtype=dtype), "fiitax": 100.0})

    result = identifiers_as_integers(df)

    assert result[column].dtype == np.int64
    assert result[column].tolist() == values
    # A whole-dollar amount is still an amount.
    assert result["fiitax"].dtype == np.float64


@settings(max_examples=300, deadline=None)
@given(
    values=st.lists(whole_numbers, max_size=20),
    other=not_whole_numbers,
    position=st.integers(min_value=0, max_value=20),
    column=st.sampled_from(IDENTIFIER_COLUMNS),
)
def test_identifiers_with_a_fraction_or_a_gap_are_left_alone(
    values, other, position, column
):
    values = [float(value) for value in values]
    values.insert(min(position, len(values)), other)
    df = pd.DataFrame({column: values})

    result = identifiers_as_integers(df.copy())

    pd.testing.assert_frame_equal(result, df)


@pytest.mark.parametrize("column", IDENTIFIER_COLUMNS)
@pytest.mark.parametrize(
    ("endpoint", "expected_dtype"), [(-(2.0**63), np.int64), (2.0**63, np.float64)]
)
def test_float_identifier_int64_bounds(column, endpoint, expected_dtype):
    frame = pd.DataFrame({column: [endpoint, 1.0]})

    result = identifiers_as_integers(frame)

    assert result[column].dtype == expected_dtype
    assert result[column].tolist() == [int(endpoint), 1]


requires_extended_precision = pytest.mark.skipif(
    np.finfo(np.longdouble).nmant <= np.finfo(np.float64).nmant,
    reason="longdouble has float64 precision",
)


@requires_extended_precision
def test_extended_precision_whole_identifiers_cast_directly_to_int64():
    ids = [2**53 + 1, 2**53, 2**63 - 1, -(2**63)]
    values = np.array([str(value) for value in ids], dtype=np.longdouble)

    result = identifiers_as_integers(pd.DataFrame({"taxsimid": values}))

    assert result["taxsimid"].dtype == np.int64
    assert result["taxsimid"].tolist() == ids


@requires_extended_precision
def test_extended_precision_fraction_keeps_identifier_column_unchanged():
    fraction = np.nextafter(np.longdouble(1), np.longdouble(2))
    values = np.array([1, fraction], dtype=np.longdouble)

    result = identifiers_as_integers(pd.DataFrame({"taxsimid": values}))

    assert result["taxsimid"].dtype == np.dtype(np.longdouble)
    np.testing.assert_array_equal(result["taxsimid"].to_numpy(), values)


@pytest.mark.parametrize("dtype", ["int8", "int16", "int32", "int64", "uint32"])
def test_integer_identifiers_keep_their_type(dtype):
    df = pd.DataFrame({"taxsimid": np.array([1, 2, 3], dtype=dtype)})

    result = identifiers_as_integers(df.copy())

    pd.testing.assert_frame_equal(result, df)


def test_float32_identifiers_from_a_stata_file_become_integers(tmp_path):
    """Stata's default numeric type is a 4-byte float, so an ID generated
    there arrives as float32."""
    path = tmp_path / "ids.dta"
    pd.DataFrame({"taxsimid": np.array([1, 2], dtype=np.float32)}).to_stata(
        path, write_index=False
    )
    from_stata = pd.read_stata(path)
    assert from_stata["taxsimid"].dtype == np.float32

    result = identifiers_as_integers(from_stata)

    assert result["taxsimid"].dtype == np.int64
    assert result["taxsimid"].tolist() == [1, 2]


# ---------------------------------------------------------------------------
# Stitching, with both engines replaced by tables
# ---------------------------------------------------------------------------

cents = st.integers(min_value=-(10**9), max_value=10**9).map(lambda c: c / 100)


@settings(max_examples=200, deadline=None)
@given(
    records=st.lists(
        st.tuples(
            st.sampled_from(["pe", "taxsim"]), st.integers(-(2**63), 2**63 - 1), cents
        ),
        min_size=1,
        max_size=12,
    )
)
@example(records=[("taxsim", 1, 10.25), ("pe", 2**53 + 1, 20.50)])
@example(records=[("pe", -(2**63), -0.25), ("taxsim", 2**63 - 1, 10.25)])
def test_stitched_runner_uses_exact_input_ids_in_input_order(records):
    engines, ids, amounts = zip(*records)
    years = [2023 if engine == "pe" else 2019 for engine in engines]
    input_df = pd.DataFrame(
        {"taxsimid": np.array(ids, dtype=np.int64), "year": years, "state": 6}
    )

    def engine_output(engine, engine_ids):
        rows = [i for i, name in enumerate(engines) if name == engine]
        return pd.DataFrame(
            {
                "taxsimid": engine_ids,
                "year": [years[i] for i in rows],
                "state": 6,
                "fiitax": np.array([amounts[i] for i in rows], dtype=np.float64),
            }
        )

    with (
        patch.object(stitched_runner, "PolicyEngineRunner") as policyengine,
        patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner") as taxsim,
    ):
        policyengine.return_value.run.return_value = engine_output(
            "pe", [record_id for engine, record_id, _ in records if engine == "pe"]
        )
        taxsim.return_value.run.return_value = engine_output(
            "taxsim", np.arange(1, engines.count("taxsim") + 1, dtype=np.float64)
        )
        result = StitchedRunner(input_df).run(show_progress=False)

    assert_number_types(result)
    assert result["taxsimid"].dtype == np.int64
    assert result["taxsimid"].tolist() == list(ids)
    assert result["year"].tolist() == years
    assert result["fiitax"].tolist() == list(amounts)


def test_stitched_runner_normalizes_taxsim_amounts_and_rates_and_numbers_rows():
    input_df = pd.DataFrame({"year": [2019], "state": [6]})
    binary_results = pd.DataFrame(
        {
            "taxsimid": [1.0],
            "year": [2019.0],
            "state": [6.0],
            "fiitax": [100],
            "siitax": [16.05],
            "frate": [12.3456],
            "srate": [-1.2345],
            "ficar": [7.6543],
            "cd2026110817": [0],
        }
    )
    columns = binary_results.columns.copy()
    with patch("policyengine_taxsim.runners.taxsim_runner.TaxsimRunner") as taxsim:
        taxsim.return_value.run.return_value = binary_results
        result = StitchedRunner(input_df).run(show_progress=False)

    assert_number_types(result)
    assert result.columns.equals(columns)
    assert result["taxsimid"].tolist() == [1]
    assert result["siitax"].tolist() == [16.05]
    assert result.loc[0, list(RATE_COLUMNS)].tolist() == [
        12.3456,
        -1.2345,
        7.6543,
    ]
    assert pd.api.types.is_integer_dtype(result["cd2026110817"].dtype)


@pytest.mark.parametrize("use_remote", [False, True])
def test_stitched_runner_preserves_a_wide_parsed_taxsim_amount(tmp_path, use_remote):
    raw_output = tmp_path / "taxsim.csv"
    raw_output.write_text(
        "taxsimid,year,state,fiitax\n1.,2019,6,100000000000000032.00\n"
    )
    parsed = TaxsimRunner.__new__(TaxsimRunner)._parse_taxsim_output(raw_output)
    patch_target = (
        "policyengine_taxsim.runners.remote_taxsim_runner.RemoteTaxsimRunner"
        if use_remote
        else "policyengine_taxsim.runners.taxsim_runner.TaxsimRunner"
    )

    with patch(patch_target) as taxsim:
        taxsim.return_value.run.return_value = parsed.copy()
        result = StitchedRunner(
            pd.DataFrame({"year": [2019]}), use_remote_taxsim=use_remote
        ).run(show_progress=False)

    assert result["fiitax"].dtype == np.float64
    assert format(result["fiitax"].iloc[0], ".2f") == "100000000000000032.00"


def test_microsim_dataset_does_not_pad_record_ids():
    records = pd.DataFrame({"taxsimid": [2**63 - 1], "year": [2023], "state": [6]})
    dataset = TaxsimMicrosimDataset(records)
    try:
        dataset.generate()

        assert "taxsimid" not in dataset.input_df
        assert dataset.load("household_id/2023").tolist() == [0]
    finally:
        dataset.tmp_file.close()
        dataset.cleanup()


# ---------------------------------------------------------------------------
# Both engines for real
# ---------------------------------------------------------------------------

# The pair from the report (a 2019 record for the TAXSIM binary, a 2023 one
# for PolicyEngine), and a record whose wages 32 bits cannot hold exactly. The
# PolicyEngine records share a year: the runner simulates each year apart.
MIXED_CSV = (
    "taxsimid,year,state,mstat,page,pwages,idtl\n"
    "1,2019,5,1,40,50000,2\n"
    "2,2023,33,1,30,52000,2\n"
    "3,2023,22,1,45,81234.56,2\n"
)


def mixed_input():
    return pd.read_csv(io.StringIO(MIXED_CSV))


@pytest.fixture(scope="module")
def mixed_result():
    return StitchedRunner(mixed_input()).run(show_progress=False)


@pytest.fixture(scope="module")
def policyengine_only_result():
    records = mixed_input()
    records = records[records["year"] >= StitchedRunner.PE_MIN_YEAR]
    return PolicyEngineRunner(records).run(show_progress=False)


def test_policyengine_runner_returns_cents_in_float64(policyengine_only_result):
    assert_number_types(policyengine_only_result)
    assert_csv_text(policyengine_only_result.to_csv(index=False))
    assert policyengine_only_result["taxsimid"].tolist() == [2, 3]
    assert holds_cents_float32_cannot(policyengine_only_result)


def test_stitched_runner_returns_cents_in_float64_for_mixed_years(mixed_result):
    assert_number_types(mixed_result)
    assert_csv_text(mixed_result.to_csv(index=False))
    assert mixed_result["taxsimid"].tolist() == [1, 2, 3]
    assert mixed_result["year"].tolist() == [2019, 2023, 2023]
    assert mixed_result["state"].tolist() == [5, 33, 22]
    policyengine_rows = mixed_result[mixed_result["year"] >= 2021]
    assert holds_cents_float32_cannot(policyengine_rows)


def test_policyengine_rows_do_not_depend_on_taxsim_rows(
    mixed_result, policyengine_only_result
):
    beside_taxsim = mixed_result[mixed_result["year"] >= 2021]
    assert_policyengine_rows_match(
        beside_taxsim.reset_index(drop=True),
        policyengine_only_result.reset_index(drop=True),
    )


@pytest.mark.parametrize("ids", [[np.nan, np.nan], [np.inf, 2.0**63]])
def test_policyengine_runner_preserves_nonconvertible_record_ids(ids):
    records = mixed_input().iloc[1:].assign(taxsimid=ids, state=[0, 22])

    result = PolicyEngineRunner(records).run(show_progress=False)

    assert result.columns[0] == "taxsimid"
    pd.testing.assert_series_equal(
        result["taxsimid"], records["taxsimid"].reset_index(drop=True)
    )


def test_stitched_runner_returns_integer_ids_for_taxsim_only_input():
    records = mixed_input()
    records = records[records["year"] < StitchedRunner.PE_MIN_YEAR]

    result = StitchedRunner(records).run(show_progress=False)

    assert_number_types(result)
    assert result["taxsimid"].tolist() == [1]


def test_stdin_command_writes_cents_and_integer_ids_for_mixed_years():
    """In process; test_public_contract.py runs the installed command."""
    invoked = CliRunner().invoke(cli, [], input=MIXED_CSV)

    assert invoked.exit_code == 0, invoked.output
    assert "TAXSIM completed successfully (binary build " in invoked.stderr
    assert_csv_text(invoked.stdout)
    result = pd.read_csv(io.StringIO(invoked.stdout), float_precision="round_trip")
    assert_number_types(result)
    assert result["taxsimid"].tolist() == [1, 2, 3]


@pytest.mark.parametrize("extension", ["csv", "dta"])
def test_policyengine_subcommand_writes_cents_and_integer_ids(tmp_path, extension):
    input_path = tmp_path / "mixed.csv"
    input_path.write_text(MIXED_CSV)
    output_path = tmp_path / f"output.{extension}"

    invoked = CliRunner().invoke(
        cli, ["policyengine", str(input_path), "-o", str(output_path)]
    )

    assert invoked.exit_code == 0, invoked.output
    if extension == "csv":
        assert_csv_text(output_path.read_text())
        result = pd.read_csv(output_path, float_precision="round_trip")
    else:
        result = pd.read_stata(output_path)
    assert_number_types(result)
    assert result["taxsimid"].tolist() == [1, 2, 3]
    assert holds_cents_float32_cannot(result[result["year"] >= 2021])


def test_stata_output_stores_policyengine_amounts_as_doubles(
    tmp_path, policyengine_only_result
):
    """A Stata float is 32 bits: `tfica == 4009.2` is false for it."""
    path = tmp_path / "output.dta"

    write_output(policyengine_only_result, path)

    from_stata = pd.read_stata(path)
    assert_number_types(from_stata)
    pd.testing.assert_frame_equal(
        from_stata, policyengine_only_result, check_dtype=False
    )


# ---------------------------------------------------------------------------
# Both engines for real, on generated records
# ---------------------------------------------------------------------------

dollars_and_cents = st.integers(min_value=0, max_value=500_000_000).map(
    lambda c: c / 100
)
sometimes = st.one_of(st.just(0.0), dollars_and_cents)


@st.composite
def taxsim_record(draw, years):
    married = draw(st.booleans())
    dependents = draw(st.integers(min_value=0, max_value=3))
    record = {
        "year": draw(st.sampled_from(years)),
        "state": draw(st.integers(min_value=0, max_value=51)),
        "mstat": 2 if married else 1,
        "page": draw(st.integers(min_value=18, max_value=85)),
        "sage": draw(st.integers(min_value=18, max_value=85)) if married else 0,
        "depx": dependents,
        "pwages": draw(dollars_and_cents),
        "swages": draw(sometimes) if married else 0.0,
        "intrec": draw(sometimes),
        "dividends": draw(sometimes),
        "ltcg": draw(sometimes),
        "proptax": draw(sometimes),
    }
    for i in (1, 2, 3):
        record[f"age{i}"] = (
            draw(st.integers(min_value=1, max_value=17)) if i <= dependents else 0
        )
    return record


# Each example runs PolicyEngine, so these tests take a few examples and do not
# shrink a failure, which would rerun the simulation many times. A failing
# example is reported as generated.
POLICYENGINE_EXAMPLES = settings(
    max_examples=4,
    deadline=None,
    derandomize=True,
    phases=[Phase.explicit, Phase.generate],
)


@st.composite
def taxsim_input(draw, mixed_years):
    """Two to five records with distinct IDs. A mixed-year input has at least
    one record for each engine. The identifier columns arrive as integers or
    as whole-number floats, as they do from a Stata or R data frame."""
    if mixed_years:
        records = [
            draw(taxsim_record(TAXSIM_YEARS)),
            draw(taxsim_record(PE_YEARS)),
            *draw(st.lists(taxsim_record(TAXSIM_YEARS + PE_YEARS), max_size=3)),
        ]
    else:
        records = draw(st.lists(taxsim_record(PE_YEARS), min_size=2, max_size=5))
    records = draw(st.permutations(records))
    ids = draw(
        st.lists(
            st.integers(min_value=1, max_value=10**6),
            min_size=len(records),
            max_size=len(records),
            unique=True,
        )
    )
    df = pd.DataFrame(records)
    df.insert(0, "taxsimid", ids)
    df["idtl"] = draw(st.sampled_from([0, 2]))
    identifier_type = draw(st.sampled_from([np.int64, np.float64]))
    for column in IDENTIFIER_COLUMNS:
        df[column] = df[column].astype(identifier_type)
    return df


@POLICYENGINE_EXAMPLES
@given(input_df=taxsim_input(mixed_years=False))
def test_policyengine_runner_output_dtypes_and_decimal_places(input_df):
    result = PolicyEngineRunner(input_df).run(show_progress=False)

    assert_number_types(result)
    assert_csv_text(result.to_csv(index=False))
    assert sorted(result["taxsimid"]) == sorted(input_df["taxsimid"].astype(int))


class RecordingPolicyEngineRunner(PolicyEngineRunner):
    """PolicyEngineRunner that keeps the table it returned."""

    returned = []

    def run(self, *args, **kwargs):
        result = super().run(*args, **kwargs)
        self.returned.append(result.copy())
        return result


@POLICYENGINE_EXAMPLES
@given(input_df=taxsim_input(mixed_years=True))
def test_stitched_runner_output_dtypes_and_decimal_places(input_df):
    RecordingPolicyEngineRunner.returned.clear()
    with patch.object(
        stitched_runner, "PolicyEngineRunner", RecordingPolicyEngineRunner
    ):
        result = StitchedRunner(input_df).run(show_progress=False)

    assert_number_types(result)
    assert_csv_text(result.to_csv(index=False))
    assert result["taxsimid"].tolist() == input_df["taxsimid"].astype(int).tolist()
    assert result["year"].tolist() == input_df["year"].astype(int).tolist()
    assert result["state"].tolist() == input_df["state"].astype(int).tolist()

    # Invariant 4: stitching leaves PolicyEngine's rows exactly as
    # PolicyEngineRunner returned them.
    (alone,) = RecordingPolicyEngineRunner.returned
    alone = alone.sort_values("taxsimid").reset_index(drop=True)
    stitched = result[result["year"] >= StitchedRunner.PE_MIN_YEAR]
    stitched = stitched.sort_values("taxsimid").reset_index(drop=True)
    assert_policyengine_rows_match(stitched, alone)
