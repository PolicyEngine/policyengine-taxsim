"""Both engines tax active business income as self-employment income.

Guard against the former difference in self-employment tax and its AGI deduction.
https://github.com/PolicyEngine/policyengine-taxsim/issues/1254
"""

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from policyengine_taxsim import generate_household
from policyengine_taxsim.runners.policyengine_runner import PolicyEngineRunner
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

REPO = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "generate_docs_reference", REPO / "scripts" / "generate_docs_reference.py"
)
generator = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(generator)


OUTPUTS = ["fica", "tfica", "addmed", "niit", "v10", "qbid", "fiitax", "siitax"]
GRID_YEARS = range(2021, 2026)
GRID_AMOUNTS = (1_000, 15_000, 50_000, 100_000, 200_000, 300_000, 1_000_000)
# Year, state, filing status, earner, income -> bundled FICA and AGI
CASES = {
    (2023, 5, 1, "p", 100_000): (14_129.55, 92_935.23),
    (2024, 0, 1, "p", 11_601): (1_639.17, 10_781.42),
    (2024, 0, 1, "p", 300_000): (29_634.30, 285_529.58),
    (2025, 5, 2, "s", 300_000): (30_114.30, 285_064.58),
}


def _run(runner, cases):
    records = []
    for year, state, mstat, earner, amount in cases:
        for source in ("businc", "semp"):
            records.append(
                {
                    "taxsimid": len(records) + 1,
                    "year": year,
                    "state": state,
                    "mstat": mstat,
                    "page": 40,
                    "sage": 40 if mstat == 2 else 0,
                    "depx": 0,
                    "idtl": 2,
                    "psemp": 0,
                    "ssemp": 0,
                    "pbusinc": 0,
                    "sbusinc": 0,
                    earner + source: amount,
                }
            )
    results = runner(pd.DataFrame(records)).run(show_progress=False)
    return results.set_index("taxsimid")[OUTPUTS]


GRID = [
    (year, 5, mstat, earner, amount)
    for year in GRID_YEARS
    for amount in GRID_AMOUNTS
    for mstat, earner in [(1, "p"), (2, "p"), (2, "s")]
]


def _check_pairs(results, cases, *, bundled):
    for i, case in enumerate(cases):
        business = results.loc[2 * i + 1]
        semp = results.loc[2 * i + 2]
        assert business["fica"] > 0, case
        assert business["v10"] < case[-1], case
        for name in OUTPUTS:
            # Bundled TAXSIM gives different federal income tax on these low incomes.
            if bundled and name == "fiitax" and case[-1] in (11_601, 15_000):
                continue
            assert business[name] == semp[name], (case, name)


def test_bundled_business_income_matches_self_employment():
    _check_pairs(_run(TaxsimRunner, GRID), GRID, bundled=True)


def test_engines_agree_on_self_employment_tax_and_agi():
    bundled = _run(TaxsimRunner, CASES)
    emulator = _run(PolicyEngineRunner, CASES)
    _check_pairs(bundled, CASES, bundled=True)
    _check_pairs(emulator, CASES, bundled=False)
    for i, (case, expected) in enumerate(CASES.items()):
        row = 2 * i + 1
        for name, value in zip(("fica", "v10"), expected):
            assert bundled.loc[row, name] == pytest.approx(value, abs=0.01), (
                case,
                name,
            )
            assert emulator.loc[row, name] == pytest.approx(
                bundled.loc[row, name], abs=0.05
            ), (case, name)


def _same(first: dict, second: dict) -> bool:
    return first.keys() == second.keys() and all(
        np.array_equal(first[name], second[name]) for name in first
    )


whole_dollars = st.integers(min_value=-2_000_000, max_value=2_000_000)


@settings(max_examples=60, deadline=None)
@given(
    psemp=whole_dollars,
    pbusinc=whole_dollars,
    ssemp=whole_dollars,
    sbusinc=whole_dollars,
    mstat=st.sampled_from([1, 2, 6, 8]),
    page=st.integers(min_value=18, max_value=95),
    sage=st.integers(min_value=18, max_value=95),
    state=st.integers(min_value=0, max_value=51),
    depx=st.integers(min_value=0, max_value=11),
    year=st.sampled_from(GRID_YEARS),
)
def test_pbusinc_is_interchangeable_with_psemp(
    psemp, pbusinc, ssemp, sbusinc, mstat, page, sage, state, depx, year
):
    """Invariant: whatever the year, filing status, ages and state, moving
    `pbusinc` into `psemp` and `sbusinc` into `ssemp` leaves every input
    of the dataset the emulator builds unchanged. The emulator has no
    other treatment of active business income."""
    record = {
        "year": year,
        "state": state,
        "mstat": mstat,
        "page": page,
        "sage": sage if mstat == 2 else 0,
        "depx": depx,
    }
    split = generator.read_inputs(
        {
            **record,
            "psemp": psemp,
            "pbusinc": pbusinc,
            "ssemp": ssemp,
            "sbusinc": sbusinc,
        }
    )
    merged = generator.read_inputs(
        {
            **record,
            "psemp": psemp + pbusinc,
            "pbusinc": 0,
            "ssemp": ssemp + sbusinc,
            "sbusinc": 0,
        }
    )
    assert _same(split["inputs"], merged["inputs"])


@settings(max_examples=60, deadline=None)
@given(
    psemp=whole_dollars,
    pbusinc=whole_dollars,
    ssemp=whole_dollars,
    sbusinc=whole_dollars,
    mstat=st.sampled_from([1, 2]),
    year=st.sampled_from(GRID_YEARS),
)
def test_single_household_path_sums_them_like_the_runner(
    psemp, pbusinc, ssemp, sbusinc, mstat, year
):
    """generate_household (the per-record library path) and the
    Microsimulation runner both put `psemp + pbusinc` on the primary
    taxpayer and `ssemp + sbusinc` on the spouse of a joint return."""
    record = {
        "taxsimid": 1,
        "year": year,
        "state": 5,
        "mstat": mstat,
        "page": 40,
        "sage": 40 if mstat == 2 else 0,
        "psemp": psemp,
        "pbusinc": pbusinc,
        "ssemp": ssemp,
        "sbusinc": sbusinc,
    }
    people = generate_household(dict(record))["people"]
    household_path = [people["you"]["self_employment_income"][str(year)]]
    if mstat == 2:
        household_path.append(
            people["your partner"]["self_employment_income"][str(year)]
        )

    inputs = generator.read_inputs({**record, "depx": 0})["inputs"]
    roles = generator.roles(inputs)
    runner_path = [inputs["self_employment_income"][roles["head"]].sum()]
    if mstat == 2:
        runner_path.append(inputs["self_employment_income"][roles["spouse"]].sum())

    expected = [psemp + pbusinc] + ([ssemp + sbusinc] if mstat == 2 else [])
    assert household_path == expected
    assert [float(amount) for amount in runner_path] == expected
