"""Check that dependent conversion is consistent across the two input paths."""

from csv import DictReader
from io import StringIO

import pandas as pd
from hypothesis import example, given, strategies as st

from policyengine_taxsim import generate_household
from policyengine_taxsim.core.utils import convert_taxsim32_dependents
from policyengine_taxsim.runners.policyengine_runner import TaxsimMicrosimDataset
from policyengine_taxsim.runners.remote_taxsim_runner import RemoteTaxsimRunner
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

AGE_COLUMNS = [f"age{i}" for i in range(1, 12)]
DEPENDENT_COLUMNS = ["depx", *AGE_COLUMNS]
AGE_LIMITS = {"dep13": 13, "dep17": 17, "dep18": 18}
COUNT = st.integers(0, 11)
CUMULATIVE_COUNTS = st.tuples(COUNT, COUNT, COUNT).map(sorted)
NAN = float("nan")
ROWS = st.fixed_dictionaries(
    {},
    optional={
        **{
            col: COUNT | st.just(NAN)
            for col in ("depx", "dep6", "dep13", "dep17", "dep18")
        },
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
@example(dict(depx="1", dep18="0", age1=""))
@example(dict(depx="1", dep18="2", age1="17"))
@example(dict(depx="2.0", dep18="1.0", age1=""))
def test_conversions_agree_alone_and_in_a_mixed_frame(row):
    expected = _dependents(convert_taxsim32_dependents(row.copy()))
    for rows in ([row], [row, EXPLICIT_AGE_ROW]):
        frame = pd.DataFrame(rows)
        frame_row = frame.iloc[0].to_dict()
        assert _dependents(convert_taxsim32_dependents(frame_row)) == expected
        assert _dependents(_convert_frame(frame).iloc[0]) == expected


@given(COUNT, CUMULATIVE_COUNTS)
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


@given(
    COUNT,
    CUMULATIVE_COUNTS,
    st.sets(st.sampled_from(tuple(AGE_LIMITS)), min_size=1, max_size=2),
    st.sampled_from([None, NAN, ""]),
)
@example(3, [1, 1, 2], {"dep13", "dep18"}, None)
def test_sparse_cumulative_counts_round_trip(depx, counts, supplied, missing):
    given_counts = {
        col: count for col, count in zip(AGE_LIMITS, counts) if col in supplied
    }
    expected_counts = [
        max(
            (count for col, count in given_counts.items() if AGE_LIMITS[col] <= limit),
            default=0,
        )
        for limit in AGE_LIMITS.values()
    ]
    row = dict(depx=depx, age1=0, **given_counts)
    if missing is not None:
        row.update({col: missing for col in AGE_LIMITS.keys() - supplied})

    for converted in (
        convert_taxsim32_dependents(row.copy()),
        _convert_frame(pd.DataFrame([row])).iloc[0],
    ):
        total = converted["depx"]
        assert total == max(depx, *given_counts.values())
        ages = [converted[col] for col in AGE_COLUMNS[: int(total)]]
        assert [
            sum(age < limit for age in ages) for limit in AGE_LIMITS.values()
        ] == expected_counts


def test_blank_count_in_csv_dictionary():
    row = next(DictReader(StringIO("depx,dep13,dep17,dep18\n1,,0,0\n")))
    scalar = convert_taxsim32_dependents(row.copy())
    vectorized = _convert_frame(pd.DataFrame([row])).iloc[0]
    assert _dependents(scalar) == _dependents(vectorized) == [1, 21, *([10] * 10)]
    household = generate_household(row)
    assert household["people"]["your first dependent"]["age"] == {"2021": 21}


def test_blank_and_numeric_text_ages_in_csv_rows():
    rows = list(
        DictReader(
            StringIO(
                "year,depx,dep18,age1\n2021,0,0,\n2021,1,0,0\n2021,1,2,17\n2021,1,,\n"
            )
        )
    )
    # Nullable count columns export integral values like 2.0 and 1.0.
    decimal_csv = pd.DataFrame(
        [{"year": 2021, "depx": 2, "dep18": 1, "age1": None}, {"year": 2021}]
    ).to_csv(index=False)
    rows.append(next(DictReader(StringIO(decimal_csv))))
    assert list(generate_household(rows[0].copy())["people"]) == ["you"]
    people = generate_household(rows[-1].copy())["people"]
    assert people["your first dependent"]["age"] == {"2021": 17}
    assert people["your second dependent"]["age"] == {"2021": 21}
    frame = pd.DataFrame(rows)

    local = TaxsimRunner.__new__(TaxsimRunner)._format_input_for_taxsim(frame)
    hosted = RemoteTaxsimRunner(frame)
    hosted_csv = pd.read_csv(StringIO(hosted._format_input(hosted.input_df)))
    for formatted in (local, hosted_csv):
        assert formatted["depx"].tolist() == [0, 1, 1, 1, 2]
        assert formatted["age1"].iloc[1:].tolist() == [21, 17, 10, 17]
        assert formatted["age2"].iloc[-1] == 21


@given(ROWS, st.sampled_from(AGE_COLUMNS), st.integers(1, 90))
@example(dict(depx=1, dep18=3), "age1", 8)
def test_explicit_positive_ages_are_preserved(row, column, age):
    row = {"dep18": 1, **row, column: age}
    for converted in (
        convert_taxsim32_dependents(row.copy()),
        _convert_frame(pd.DataFrame([row])).iloc[0],
    ):
        depx = row.get("depx")
        assert converted["depx"] == (0 if pd.isna(depx) else depx)
        for col in AGE_COLUMNS:
            value = row.get(col)
            assert converted[col] == (10 if pd.isna(value) or value == 0 else value)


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


def test_whitespace_only_counts_and_ages_are_treated_as_missing():
    row = dict(depx=" ", dep6=" ", dep13=" ", dep17=" ", dep18="2.0", age1=" ")
    scalar = convert_taxsim32_dependents(row.copy())
    vectorized = _convert_frame(pd.DataFrame([row])).iloc[0]
    assert _dependents(scalar) == _dependents(vectorized) == [2, 17, 17, *([10] * 9)]

    blank_row = dict(depx="1", dep18=" ", age1=" ")
    scalar_blank = convert_taxsim32_dependents(blank_row.copy())
    vectorized_blank = _convert_frame(pd.DataFrame([blank_row])).iloc[0]
    assert (
        _dependents(scalar_blank) == _dependents(vectorized_blank) == [1, *([10] * 11)]
    )


def test_codex_proposed_explicit_band_boundaries():
    row = dict(
        year=2023,
        mstat=2,
        depx=5,
        age1=12,
        age2=13,
        age3=16,
        age4=17,
        age5=18,
    )
    household = generate_household(row.copy())
    dep_ages = [
        p["age"]["2023"]
        for name, p in household["people"].items()
        if name not in ("you", "your partner")
    ]
    assert dep_ages == [12, 13, 16, 17, 18]
    vectorized = _convert_frame(pd.DataFrame([row])).iloc[0]
    assert [int(vectorized[f"age{i}"]) for i in range(1, 6)] == [12, 13, 16, 17, 18]


def test_codex_proposed_blank_total_with_supplied_count():
    row = dict(year=2023, mstat=1, depx="", dep18="2.0", age1="")
    household = generate_household(row.copy())
    dep_ages = [
        p["age"]["2023"]
        for name, p in household["people"].items()
        if name not in ("you", "your partner")
    ]
    assert dep_ages == [17, 17]
    frame = pd.DataFrame([row])
    vectorized = _convert_frame(frame.copy()).iloc[0]
    assert int(vectorized["depx"]) == 2
    assert [int(vectorized["age1"]), int(vectorized["age2"])] == [17, 17]
    local = TaxsimRunner.__new__(TaxsimRunner)._format_input_for_taxsim(frame)
    hosted = RemoteTaxsimRunner(frame)
    hosted_csv = pd.read_csv(StringIO(hosted._format_input(hosted.input_df)))
    for formatted in (local, hosted_csv):
        assert int(formatted["depx"].iloc[0]) == 2
        assert [int(formatted["age1"].iloc[0]), int(formatted["age2"].iloc[0])] == [
            17,
            17,
        ]


def test_codex_proposed_eleventh_dependent_gets_person_age():
    row = dict(year=2023, mstat=1, depx=11)
    vectorized = _convert_frame(pd.DataFrame([row])).iloc[0]
    assert int(vectorized["depx"]) == 11
    assert int(vectorized["age11"]) == 10
