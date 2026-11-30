"""Check that dependent conversion is consistent across the two input paths."""

import pandas as pd
from hypothesis import example, given, strategies as st

from policyengine_taxsim.core.utils import convert_taxsim32_dependents
from policyengine_taxsim.runners.policyengine_runner import TaxsimMicrosimDataset

AGE_COLUMNS = [f"age{i}" for i in range(1, 12)]
DEPENDENT_COLUMNS = ["depx", *AGE_COLUMNS]
COUNT = st.integers(0, 11)
NAN = float("nan")
ROWS = st.fixed_dictionaries(
    {},
    optional={
        **{col: COUNT | st.just(NAN) for col in ("depx", "dep13", "dep17", "dep18")},
        **{col: st.integers(0, 90) | st.just(NAN) for col in AGE_COLUMNS},
    },
)
EXPLICIT_AGE_ROW = dict(depx=1, age1=8, dep13=0, dep17=0, dep18=0)


def _convert_frame(frame):
    dataset = TaxsimMicrosimDataset.__new__(TaxsimMicrosimDataset)
    supplied = set(frame.columns)
    dataset._ensure_required_columns(frame)
    return dataset._apply_defaults_vectorized(frame, supplied)


def _dependents(row):
    return [row[col] for col in DEPENDENT_COLUMNS]


@given(ROWS)
@example(dict(depx=1, dep18=0, age1=0))
@example(dict(depx=1, dep18=0, age1=NAN))
@example(dict(depx=1, dep18=0))
@example(dict(depx=1, dep13=NAN, dep18=0))
@example(dict(depx=1, dep18=NAN))
@example(dict(depx=NAN))
@example(dict(depx=11))
@example(dict(depx=0, dep13=2, dep17=0, dep18=1))
def test_conversions_agree_alone_and_in_a_mixed_frame(row):
    expected = _dependents(convert_taxsim32_dependents(row.copy()))
    for rows in ([row], [row, EXPLICIT_AGE_ROW]):
        frame = pd.DataFrame(rows)
        frame_row = frame.iloc[0].to_dict()
        assert _dependents(convert_taxsim32_dependents(frame_row)) == expected
        assert _dependents(_convert_frame(frame).iloc[0]) == expected


@given(COUNT, st.tuples(COUNT, COUNT, COUNT).map(sorted))
def test_cumulative_counts_round_trip(depx, counts):
    dep13, dep17, dep18 = counts
    row = dict(depx=depx, dep13=dep13, dep17=dep17, dep18=dep18)
    for converted in (
        convert_taxsim32_dependents(row.copy()),
        _convert_frame(pd.DataFrame([row])).iloc[0],
    ):
        total = converted["depx"]
        assert total == max(depx, dep18)
        ages = [converted[col] for col in AGE_COLUMNS[:total]]
        assert [sum(age < limit for age in ages) for limit in (13, 17, 18)] == counts


@given(ROWS, st.sampled_from(AGE_COLUMNS), st.integers(1, 90))
def test_explicit_positive_ages_are_preserved(row, column, age):
    row = {"dep18": 1, **row, column: age}
    for converted in (
        convert_taxsim32_dependents(row.copy()),
        _convert_frame(pd.DataFrame([row])).iloc[0],
    ):
        for col in AGE_COLUMNS:
            if col in row and row[col] > 0:
                assert converted[col] == row[col]


@given(COUNT, st.just(NAN) | st.just(0))
def test_count_conversion_treats_nan_and_zero_ages_as_placeholders(depx, age):
    row = dict(depx=depx, dep13=NAN, dep17=0, dep18=0, age1=age)
    expected = [depx, *([21] * depx), *([10] * (11 - depx))]
    assert _dependents(convert_taxsim32_dependents(row.copy())) == expected
    assert _dependents(_convert_frame(pd.DataFrame([row])).iloc[0]) == expected


@given(COUNT)
def test_a_row_without_counts_inherits_no_counts_from_its_batch(depx):
    row = dict(depx=depx, dep18=NAN)
    expected = [depx, *([10] * 11)]
    assert _dependents(convert_taxsim32_dependents(row.copy())) == expected
    frame = pd.DataFrame([row, EXPLICIT_AGE_ROW])
    assert _dependents(_convert_frame(frame).iloc[0]) == expected


@given(ROWS)
def test_conversions_are_idempotent(row):
    converted = convert_taxsim32_dependents(row.copy())
    assert convert_taxsim32_dependents(converted.copy()) == converted

    converted_frame = _convert_frame(pd.DataFrame([row, EXPLICIT_AGE_ROW]))
    pd.testing.assert_frame_equal(
        _convert_frame(converted_frame.copy()), converted_frame
    )


def test_conversion_helpers_update_their_arguments_in_place():
    row = dict(depx=1, dep18=0)
    frame = pd.DataFrame([row])
    scalar = convert_taxsim32_dependents(row)
    dataset = TaxsimMicrosimDataset.__new__(TaxsimMicrosimDataset)
    vectorized = dataset._apply_defaults_vectorized(frame)
    assert scalar is row
    assert vectorized is frame
    assert row["age1"] == frame.loc[0, "age1"] == 21
