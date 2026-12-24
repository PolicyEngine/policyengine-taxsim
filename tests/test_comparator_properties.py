import numpy as np
import pandas as pd
import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from policyengine_taxsim.comparison import (
    ComparisonConfig,
    ComparisonStatistics,
    TaxComparator,
)
from policyengine_taxsim.core.utils import get_state_label

TAX_TYPES = ("federal", "state")
DOLLARS = st.integers(-100, 100)
TAX_AMOUNT = st.integers(-10_000, 10_000).map(lambda cents: cents / 100)
AGI = st.integers(-10_000, 10_000)
STATE = st.integers(0, 51)
RELATIVE_TOLERANCE = st.sampled_from([0, 0.001, 0.01])


def _frame(ids=(1,), **columns):
    return pd.DataFrame(
        {
            "taxsimid": ids,
            "state": 1,
            "fiitax": 0,
            "siitax": 0,
            "v10": 0,
            "srebate": 0,
            **columns,
        }
    )


@st.composite
def _pairs(draw):
    ids = draw(st.lists(st.integers(1, 100), min_size=1, max_size=6, unique=True))
    size = len(ids)
    states = draw(st.lists(STATE, min_size=size, max_size=size))
    columns = ("fiitax", "siitax", "v10", "srebate")
    rows = st.lists(
        st.tuples(TAX_AMOUNT, TAX_AMOUNT, AGI, TAX_AMOUNT), min_size=size, max_size=size
    )
    return tuple(
        _frame(ids, state=states, **dict(zip(columns, zip(*draw(rows)), strict=True)))
        for _ in range(2)
    )


def _compare(left, right, **options):
    return TaxComparator(left, right, ComparisonConfig(**options)).compare()


def _counts(result):
    return tuple(getattr(result, f"{tax}_match_count") for tax in TAX_TYPES)


def _mismatches(result, tax):
    return getattr(result, f"{tax}_mismatches")


def _assert_same_results(actual, expected):
    assert actual.total_records == expected.total_records
    assert _counts(actual) == _counts(expected)
    for tax in TAX_TYPES:
        assert (
            getattr(actual, f"{tax}_matches").tolist()
            == getattr(expected, f"{tax}_matches").tolist()
        )
        assert _mismatches(actual, tax) == _mismatches(expected, tax)


@given(_pairs())
def test_matches_and_mismatches_account_for_every_pair(frames):
    result = _compare(*frames)
    assert result.total_records == len(frames[0])
    for tax, count in zip(TAX_TYPES, _counts(result), strict=True):
        assert count + len(_mismatches(result, tax)) == result.total_records


@given(_pairs())
def test_self_comparison_matches_every_pair(frames):
    for frame in frames:
        result = _compare(frame, frame)
        assert result.federal_match_percentage == result.state_match_percentage == 100.0


@given(_pairs(), st.data())
def test_shuffling_either_input_preserves_results(frames, data):
    left, right = frames
    expected = _compare(left, right)
    left_order = list(data.draw(st.permutations(range(len(left)))))
    right_order = list(data.draw(st.permutations(range(len(right)))))
    _assert_same_results(_compare(left.iloc[left_order], right), expected)
    _assert_same_results(_compare(left, right.iloc[right_order]), expected)


@given(frames=_pairs(), relative=RELATIVE_TOLERANCE)
def test_swapping_inputs_preserves_counts_and_reverses_differences(frames, relative):
    left, right = frames
    forward = _compare(left, right, relative_tolerance=relative)
    reverse = _compare(right, left, relative_tolerance=relative)
    assert _counts(forward) == _counts(reverse)
    for tax in TAX_TYPES:
        for a, b in zip(
            _mismatches(forward, tax), _mismatches(reverse, tax), strict=True
        ):
            assert (a.taxsimid, a.tax_type, a.state) == (
                b.taxsimid,
                b.tax_type,
                b.state,
            )
            assert a.taxsim_value == b.policyengine_value
            assert a.policyengine_value == b.taxsim_value
            assert a.difference == -b.difference


@pytest.mark.parametrize("taxsim_agi_present", [True, False])
@pytest.mark.parametrize(
    ("left_tax", "right_tax", "agi"),
    [
        (0.0, 20.0, 2_000),
        (0.0, np.float32(20.03), np.float32(2_003)),
        (16.06, 36.09, np.float32(2_003)),
    ],
)
def test_relative_tolerance_matches_at_income_scaled_boundary(
    taxsim_agi_present, left_tax, right_tax, agi
):
    left = _frame(fiitax=left_tax, siitax=left_tax)
    if not taxsim_agi_present:
        left = left.drop(columns="v10")
    right = _frame(fiitax=right_tax, siitax=right_tax, v10=agi)

    for first, second in ((left, right), (right, left)):
        assert _counts(_compare(first, second)) == (0, 0)
        assert _counts(_compare(first, second, relative_tolerance=0.01)) == (1, 1)


@pytest.mark.parametrize("net_of_rebates", [False, True])
def test_cent_difference_matches_exact_decimal_relative_cutoff(net_of_rebates):
    left = _frame(fiitax=500.0, siitax=500.0, v10=3_004)
    right = _frame(fiitax=545.06, siitax=545.06, v10=3_004)
    for first, second in ((left, right), (right, left)):
        at_cutoff = _compare(
            first, second, relative_tolerance=0.015, net_of_rebates=net_of_rebates
        )
        below_cutoff = _compare(
            first,
            second,
            relative_tolerance=np.nextafter(0.015, 0.0),
            net_of_rebates=net_of_rebates,
        )
        assert _counts(at_cutoff) == (1, 1)
        assert _counts(below_cutoff) == (0, 0)


def test_relative_tolerance_uses_available_agi_for_each_pair():
    left = _frame((1, 2), v10=[2_000, 0])
    right = _frame(
        (1, 2), fiitax=20, siitax=20, v10=pd.Series([pd.NA, 2_000], dtype=object)
    )

    for first, second in ((left, right), (right, left)):
        assert _counts(_compare(first, second, relative_tolerance=0.01)) == (2, 2)


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_unadjusted_taxes_preserve_subcent_differences(dtype):
    left = _frame(fiitax=dtype(15.004), siitax=dtype(15.004))
    assert _counts(_compare(left, _frame())) == (0, 0)


@given(_pairs(), st.integers(0, 50), st.integers(0, 50), RELATIVE_TOLERANCE)
def test_higher_tolerance_cannot_reduce_match_counts(
    frames, tolerance, increase, relative
):
    base = _compare(*frames, federal_tolerance=tolerance, state_tolerance=tolerance)
    higher_absolute = _compare(
        *frames,
        federal_tolerance=tolerance + increase,
        state_tolerance=tolerance + increase,
    )
    higher_relative = _compare(
        *frames,
        federal_tolerance=tolerance,
        state_tolerance=tolerance,
        relative_tolerance=relative,
    )
    for lower, absolute, scaled in zip(
        _counts(base), _counts(higher_absolute), _counts(higher_relative), strict=True
    ):
        assert lower <= absolute
        assert lower <= scaled


@given(frames=_pairs(), cents=st.integers(1, 10_000), side=st.integers(0, 1))
@example(frames=(_frame(siitax=15.01), _frame(siitax=0.01)), cents=10_000, side=0)
def test_moving_tax_to_rebates_preserves_net_comparison(frames, cents, side):
    amount = cents / 100
    expected = _compare(*frames, net_of_rebates=True)
    updated = list(frames)
    frame = updated[side]
    updated[side] = frame.assign(
        siitax=frame.siitax - amount, srebate=frame.srebate + amount
    )
    _assert_same_results(_compare(*updated, net_of_rebates=True), expected)


@pytest.mark.parametrize(
    ("tax", "rebate", "tolerance", "expected_matches"),
    [
        (15.94, 0.06, 15.0, 1),
        (15.95, 0.06, 15.0, 1),
        (15.96, 0.06, 15.0, 0),
        (1.25, 0.05, 0.29, 1),
    ],
)
@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_rebate_adjusted_tolerance_compares_cent_difference(
    tax, rebate, tolerance, expected_matches, dtype
):
    left = _frame(siitax=dtype(tax), srebate=dtype(rebate))
    right = _frame(siitax=dtype(1.01), srebate=dtype(0))
    for first, second in ((left, right), (right, left)):
        result = _compare(first, second, net_of_rebates=True, state_tolerance=tolerance)
        assert result.state_match_count == expected_matches


@pytest.mark.parametrize(
    ("tax", "column"), [("federal", "fiitax"), ("state", "siitax")]
)
@pytest.mark.parametrize("missing_value", [np.nan, pd.NA])
@given(value=DOLLARS)
def test_nan_and_missing_tax_columns_are_accounted_for(
    tax, column, missing_value, value
):
    present = _frame(**{column: value})
    nan = _frame(**{column: missing_value})
    missing = present.drop(columns=column)
    for left, right, count in (
        (nan, nan, 0),
        (nan, present, 0),
        (present, nan, 0),
        (missing, present, 0),
        (present, missing, 0),
        (missing, missing, 0),
    ):
        result = _compare(left, right, relative_tolerance=0.01)
        assert result.total_records == 1
        assert getattr(result, f"{tax}_match_count") == count
        assert getattr(result, f"{tax}_match_percentage") == 100.0 * count
        mismatches = _mismatches(result, tax)
        assert len(mismatches) == 1 - count
        if mismatches:
            assert np.isnan(mismatches[0].difference)
            assert pd.isna(mismatches[0].taxsim_value) == (left is not present)
            assert pd.isna(mismatches[0].policyengine_value) == (right is not present)


@pytest.mark.parametrize(("key", "keys"), [("year", [2021, 2022]), ("state", [1, 44])])
@given(tax=st.integers(16, 100))
def test_repeated_shared_ids_raise_a_clear_error(key, keys, tax):
    panel = _frame((1, 1), fiitax=[0, tax], siitax=[0, tax], **{key: keys})
    for left, right, engine in (
        (panel, panel.iloc[::-1], "TAXSIM"),
        (panel, panel.iloc[:1], "TAXSIM"),
        (panel.iloc[:1], panel, "PolicyEngine"),
    ):
        with pytest.raises(ValueError, match=f"Duplicate taxsimid.*{engine}"):
            _compare(left, right)


@given(_pairs(), st.booleans())
def test_unshared_ids_are_excluded_from_both_frames(frames, overlap):
    left, right = frames
    expected = _compare(left, right) if overlap else _compare(left[:0], right[:0])
    if not overlap:
        right = right.assign(taxsimid=right.taxsimid + 100)
    left = pd.concat([left, _frame((201, 201), fiitax=100)])
    right = pd.concat([_frame((202,), siitax=100), right])
    result = _compare(left, right)
    assert result.total_records == (len(frames[0]) if overlap else 0)
    assert (
        result.taxsim_results.taxsimid.tolist()
        == expected.taxsim_results.taxsimid.tolist()
    )
    assert (
        result.policyengine_results.taxsimid.tolist()
        == expected.policyengine_results.taxsimid.tolist()
    )
    _assert_same_results(result, expected)


@pytest.mark.parametrize(
    ("input_kind", "result_kind"),
    [
        (int, int),
        (float, float),
        (str, str),
        (str, int),
        (float, str),
        ("missing", "missing"),
        ("missing", int),
        ("mixed", "mixed"),
    ],
)
@given(extra_states=st.lists(STATE, max_size=4))
def test_state_breakdown_preserves_households_and_mismatches(
    input_kind, result_kind, extra_states
):
    states = [0, 0, 44, 1, *extra_states]

    def encode(kind):
        if kind == "missing":
            return [0, np.nan, *states[2:]]
        if kind == "mixed":
            return [0, "0", *states[2:]]
        return [kind(state) for state in states]

    ids = range(1, len(states) + 1)
    inputs = _frame(ids, state=encode(input_kind))
    left = _frame(ids, state=encode(result_kind))
    federal_diff = [i % 2 == 1 for i in ids]
    state_diff = [i % 3 != 0 for i in ids]
    right = left.assign(
        fiitax=[20 * d for d in federal_diff], siitax=[20 * d for d in state_diff]
    )
    result = _compare(left, right)
    breakdown = ComparisonStatistics(result, inputs).state_breakdown()

    assert sum(row["total_households"] for row in breakdown.values()) == len(inputs)
    for tax in TAX_TYPES:
        assert sum(row[f"{tax}_mismatches"] for row in breakdown.values()) == len(
            _mismatches(result, tax)
        )
    for state in set(states):
        row = breakdown[get_state_label(state)]
        assert row["total_households"] == states.count(state)
        assert row["federal_mismatches"] == sum(
            d for s, d in zip(states, federal_diff) if s == state
        )
        assert row["state_mismatches"] == sum(
            d for s, d in zip(states, state_diff) if s == state
        )


@pytest.mark.parametrize("id_col", ["taxsimid", "household_id"])
@pytest.mark.parametrize("result_state", [0, np.nan])
def test_state_breakdown_uses_input_state_for_identified_households(
    id_col, result_state
):
    ids = (2**53 + 1, 2**53 + 2)
    inputs = _frame(ids[::-1], state=[44, 1]).rename(columns={"taxsimid": id_col})
    left = _frame(ids, state=result_state, fiitax=0.0).rename(
        columns={"taxsimid": id_col}
    )
    right = left.assign(fiitax=[20.0, 0.0], siitax=[0.0, 20.0])
    result = _compare(left, right, id_col=id_col)
    breakdown = ComparisonStatistics(result, inputs).state_breakdown()

    assert set(breakdown) == {"AL", "TX"}
    assert breakdown["AL"]["total_households"] == 1
    assert breakdown["TX"]["total_households"] == 1
    assert breakdown["AL"]["federal_mismatches"] == 1
    assert breakdown["AL"]["state_mismatches"] == 0
    assert breakdown["TX"]["federal_mismatches"] == 0
    assert breakdown["TX"]["state_mismatches"] == 1


@pytest.mark.parametrize("extra_engine", ["TAXSIM", "PolicyEngine"])
def test_households_only_one_model_returned_are_reported(extra_engine, capsys):
    inputs = _frame((1, 2, 3), state=[1, 44, 44])
    both = inputs.iloc[:2]
    frames = (inputs, both) if extra_engine == "TAXSIM" else (both, inputs)
    result = _compare(*frames)
    only_ids = (result.taxsim_only_ids, result.policyengine_only_ids)
    assert only_ids == (([3], []) if extra_engine == "TAXSIM" else ([], [3]))

    # The extra household stays out of the match rate.
    assert result.total_records == 2
    assert _counts(result) == (2, 2)
    assert result.federal_match_percentage == result.state_match_percentage == 100.0

    stats = ComparisonStatistics(result, inputs)
    capsys.readouterr()
    stats.print_summary()
    for text in (capsys.readouterr().out, stats.detailed_report()):
        for engine in ("TAXSIM", "PolicyEngine"):
            assert f"{int(engine == extra_engine)} only in {engine}" in text

    # The state table adds up to the compared total.
    breakdown = stats.state_breakdown()
    assert {code: row["total_households"] for code, row in breakdown.items()} == {
        "AL": 1,
        "TX": 1,
    }


def test_state_breakdown_rate_excludes_households_only_one_model_returned():
    inputs = _frame((1, 2, 3), state=44)
    pe = _frame((1, 2), state=44, fiitax=[100, 0], siitax=[100, 0])
    stats = ComparisonStatistics(_compare(inputs, pe), inputs)
    (row,) = stats.state_breakdown().values()
    assert row["total_households"] == 2
    for tax in TAX_TYPES:
        assert row[f"{tax}_mismatches"] == 1
        assert row[f"{tax}_match_rate"] == 50.0


def test_state_breakdown_counts_compared_households_without_input_ids():
    results = _frame((1, 2, 3), state=[1, 44, 44])
    inputs = results.drop(columns="taxsimid")
    breakdown = ComparisonStatistics(
        _compare(results, results.iloc[:2]), inputs
    ).state_breakdown()
    assert {code: row["total_households"] for code, row in breakdown.items()} == {
        "AL": 1,
        "TX": 1,
    }


def test_no_shared_ids_give_zero_rates(capsys):
    left, right = _frame((1, 2)), _frame((3,))
    result = _compare(left, right)
    assert (result.taxsim_only_ids, result.policyengine_only_ids) == ([1, 2], [3])
    assert result.total_records == 0
    assert result.federal_match_percentage == result.state_match_percentage == 0.0

    stats = ComparisonStatistics(result, pd.concat([left, right]))
    capsys.readouterr()
    stats.print_summary()
    for text in (capsys.readouterr().out, stats.detailed_report()):
        assert "2 only in TAXSIM, 1 only in PolicyEngine" in text
    assert stats.state_breakdown() == {}


def test_same_ids_without_missing_values_keep_their_counts_and_rates():
    ids = (1, 2, 3, 4)
    left = _frame(ids, state=[1, 1, 44, 0])
    right = left.assign(fiitax=[0, 20, 0, 0], siitax=[0, 20, 20, 0])
    result = _compare(left, right)
    assert (result.taxsim_only_ids, result.policyengine_only_ids) == ([], [])
    stats = ComparisonStatistics(result, left)

    summary = stats.summary()
    assert summary["total_records"] == 4
    for tax, matches, rate in (("federal", 3, 75.0), ("state", 2, 50.0)):
        assert summary[f"{tax}_tax"]["matches"] == matches
        assert summary[f"{tax}_tax"]["mismatches"] == 4 - matches
        assert summary[f"{tax}_tax"]["match_percentage"] == rate

    assert {
        code: (
            row["total_households"],
            row["federal_match_rate"],
            row["state_match_rate"],
        )
        for code, row in stats.state_breakdown().items()
    } == {
        "AL": (2, 50.0, 50.0),
        "TX": (1, 100.0, 0.0),
        get_state_label(0): (1, 100.0, 100.0),
    }
