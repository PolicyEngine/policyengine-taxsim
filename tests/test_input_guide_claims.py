"""docs/input-guide.md's lists of rejected and unchecked inputs match the
emulator.

The guide's "What the emulator rejects" table quotes each error message, and
"Values the emulator does not check" says what happens instead. Each case here
feeds the input to the emulator and checks both that the guide still quotes the
message and that the emulator still behaves that way. The rejections all
happen before any simulation; the unchecked cases are read off the
PolicyEngine inputs the emulator builds, and one simulation covers the cases
that only show in the output. A property-based test checks that amount
columns are conserved on their way into PolicyEngine.
"""

import importlib.util
import io
import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from policyengine_taxsim.runners import PolicyEngineRunner, StitchedRunner
from policyengine_taxsim.runners.remote_taxsim_runner import RemoteTaxsimRunner
from policyengine_taxsim.runners.taxsim_runner import TaxsimRunner

REPO = Path(__file__).resolve().parents[1]
GUIDE = (REPO / "docs" / "input-guide.md").read_text(encoding="utf-8")

_spec = importlib.util.spec_from_file_location(
    "generate_docs_reference", REPO / "scripts" / "generate_docs_reference.py"
)
generator = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(generator)


def _frame(csv: str) -> pd.DataFrame:
    return pd.read_csv(io.StringIO(csv))


HEADER = "taxsimid,year,state,mstat,pwages\n"

REJECTED = {
    "no year column": (
        StitchedRunner,
        "taxsimid,state,mstat,pwages\n1,5,1,50000\n",
        "Input data must contain a 'year' column",
    ),
    "blank year, command line": (
        StitchedRunner,
        HEADER + "1,,5,1,50000\n",
        "Cannot convert non-finite values (NA or inf) to integer",
    ),
    "blank year, PolicyEngineRunner": (
        PolicyEngineRunner,
        HEADER + "1,,5,1,50000\n",
        "cannot convert float NaN to integer",
    ),
    "early year, PolicyEngineRunner": (
        PolicyEngineRunner,
        HEADER + "1,2007,12,1,25000\n",
        "Record 1: PolicyEngine does not cover tax year 2007. "
        "It covers 2015 and later.",
    ),
    "state out of range": (
        StitchedRunner,
        HEADER + "1,2023,52,1,50000\n",
        "Record 1: 52 is not a valid TAXSIM SOI state code (0-51)",
    ),
    "state -1": (
        StitchedRunner,
        HEADER + "1,2023,-1,1,50000\n",
        "TAXSIM state -1 (compute every state) is not supported",
    ),
    "state as text": (
        StitchedRunner,
        HEADER + "1,2023,CA,1,50000\n",
        "TAXSIM state code must be a number, got 'CA'",
    ),
    "statefip not a state": (
        StitchedRunner,
        "taxsimid,year,statefip,mstat,pwages\n1,2023,3,1,50000\n",
        "statefip must be a valid US state FIPS code (1-56, including DC) or 0",
    ),
    "state and statefip": (
        StitchedRunner,
        "taxsimid,year,state,statefip,mstat,pwages\n1,2023,5,6,1,50000\n",
        "state 5 and statefip 6 are both nonzero; TAXSIM accepts only one of them",
    ),
    "text in a numeric column": (
        StitchedRunner,
        HEADER + "1,2023,5,1,.\n",
        "could not convert string to float: '.'",
    ),
}


@pytest.mark.parametrize("case", sorted(REJECTED))
def test_guide_quotes_the_error(case):
    message = REJECTED[case][2]
    assert message in GUIDE, f"docs/input-guide.md no longer quotes: {message}"


@pytest.mark.parametrize("case", sorted(REJECTED))
def test_emulator_rejects_the_input(case):
    runner, csv, message = REJECTED[case]
    with pytest.raises(Exception) as error:
        runner(_frame(csv)).run(show_progress=False)
    assert message in str(error.value)


def test_policyengine_runner_starts_in_2015():
    """The first record too early is the one named, and TAXSIM still has it."""
    rows = "3,2015,5,1,50000\n4,2014,5,1,50000\n5,2007,5,1,50000\n"
    runner = PolicyEngineRunner(_frame(HEADER + rows))
    with pytest.raises(ValueError, match="^Record 4: .* tax year 2014.*TAXSIM"):
        runner.run(show_progress=False)
    kept = runner.filter_by_year(2015).run(show_progress=False)
    assert kept["taxsimid"].tolist() == [3]
    assert kept["fiitax"].iloc[0] == pytest.approx(5718.75, abs=0.01)
    results = StitchedRunner(_frame(HEADER + rows)).run(show_progress=False)
    assert results["taxsimid"].tolist() == [3, 4, 5]


@pytest.mark.parametrize(
    "years, ids, record",
    [
        (["\uff12\uff10\uff11\uff14", "2007"], [81, 82], "Record 81: .*year 2014"),
        (["2014\u00a0", "2007"], [81, 82], "Record 81: .*year 2014"),
        ([2014.999, 2015.0], [1, 2], "Record 1: .*year 2014"),
        (pd.array([None, 2014], dtype="Int64"), [1, 2], "Record 2: .*year 2014"),
        (
            [2021, 2014, 2015],
            pd.array([2**53, 2**53 + 1, pd.NA], dtype="Int64"),
            f"Record {2**53 + 1}: ",
        ),
    ],
)
def test_early_year_names_its_record(years, ids, record):
    """Years are read as the run reads them, whatever type the column has."""
    frame = pd.DataFrame(
        {"taxsimid": ids, "year": years, "state": 5, "mstat": 1, "pwages": 50000}
    )
    with pytest.raises(ValueError, match=f"^{record}"):
        PolicyEngineRunner(frame).run(show_progress=False)


PRE_2021 = "taxsimid,year,state,mstat,page,pwages,idtl\n"


def test_records_before_2021_skip_the_state_checks():
    """TAXSIM expands -1 without displacing the next record."""
    assert "51 rows" in GUIDE
    with pytest.raises(Exception):
        StitchedRunner(_frame(PRE_2021 + "1,2019,52,1,40,50000,0\n")).run(
            show_progress=False
        )
    results = StitchedRunner(
        _frame(PRE_2021 + "7,2019,-1,1,40,50000,0\n8,2019,5,1,40,60000,0\n")
    ).run(show_progress=False)
    assert results["taxsimid"].tolist() == [7] * 51 + [8]
    assert results["state"].tolist() == [*range(1, 52), 5]


def test_idtl_5_before_2021():
    """The router returns TAXSIM's detail for every pre-2021 idtl 5 record.
    TaxsimRunner alone reads the first text report, and only its standard
    columns. The guide says to use idtl 2 there."""
    assert "a table through the file and Python interfaces, for every year" in GUIDE
    assert "`TaxsimRunner` call TAXSIM-35 directly" in GUIDE
    two = PRE_2021 + "1,2019,5,1,40,50000,5\n2,2019,33,1,40,80000,5\n"
    results = StitchedRunner(_frame(two)).run(show_progress=False)
    assert results["taxsimid"].tolist() == [1, 2]
    assert results["v10"].tolist() == [50000, 80000]

    direct = TaxsimRunner(_frame(two)).run(show_progress=False)
    assert direct["taxsimid"].tolist() == [1]
    assert "v10" not in direct.columns


def _inputs(**record) -> dict:
    """The PolicyEngine inputs the emulator builds for one 2023 California
    record."""
    return generator.read_inputs({"year": 2023, "state": 5, **record})["inputs"]


def _same(first: dict, second: dict) -> bool:
    return first.keys() == second.keys() and all(
        np.array_equal(first[name], second[name]) for name in first
    )


def test_dependent_filer():
    inputs = _inputs(mstat=8, pwages=50000)
    assert inputs["claimed_as_dependent_on_another_return"].tolist() == [True]


@pytest.mark.parametrize("code", [3, 4, 5, 7, 9])
def test_other_filing_status_codes_build_an_unmarried_return(code):
    assert _same(_inputs(mstat=code, pwages=50000), _inputs(mstat=1, pwages=50000))


@pytest.mark.parametrize(
    "column", ["sage", "swages", "ssemp", "sbusinc", "sprofinc", "sui"]
)
def test_spouse_columns_are_ignored_unless_joint(column):
    assert "Spouse columns on non-joint returns" in GUIDE
    for mstat in (1, 6):
        with_value = _inputs(mstat=mstat, pwages=50000, **{column: 30000})
        assert _same(with_value, _inputs(mstat=mstat, pwages=50000)), (column, mstat)


def _head(inputs: dict, name: str) -> list:
    return inputs[name][inputs["is_tax_unit_head"]].tolist()


def test_nonprop_is_split_by_sign():
    """The generated table says positive nonprop is miscellaneous income
    in every state and negative nonprop a deduction."""
    assert _head(_inputs(mstat=1, nonprop=10000), "miscellaneous_income") == [10000]
    assert _head(_inputs(mstat=1, nonprop=-10000), "alimony_expense") == [10000]
    alabama = generator.read_inputs(
        {"year": 2023, "state": 1, "mstat": 1, "nonprop": 10000}
    )["inputs"]
    assert _head(alabama, "miscellaneous_income") == [10000]


def test_negative_amounts_are_passed_through():
    inputs = _inputs(mstat=1, pwages=-5000)
    assert inputs["employment_income"][inputs["is_tax_unit_head"]].tolist() == [-5000]


def test_fractions_in_codes_and_counts_are_cut():
    fractional = generator.read_inputs(
        {"year": 2023.9, "state": 5, "mstat": 2.6, "page": 40.7, "sage": 38.2,
         "depx": 1.9, "age1": 7.9}
    )  # fmt: skip
    whole = generator.read_inputs(
        {
            "year": 2023,
            "state": 5,
            "mstat": 2,
            "page": 40,
            "sage": 38,
            "depx": 1,
            "age1": 7,
        }
    )
    assert fractional["frame"]["year"] == 2023
    assert _same(fractional["inputs"], whole["inputs"])


def test_ages_beyond_depx_are_ignored():
    inputs = _inputs(mstat=1, depx=1, age1=3, age2=4)
    assert inputs["age"][inputs["is_tax_unit_dependent"]].tolist() == [3]


@pytest.mark.parametrize(
    "counts, ages",
    [
        ({"depx": 2, "dep6": 1}, [1, 10]),
        ({"depx": 2, "dep13": 1}, [10, 21]),
        ({"depx": 1, "dep6": 2}, [1, 1]),
        ({"depx": 1, "dep13": 2}, [10, 10]),
    ],
)
def test_dependent_counts_become_the_documented_ages(counts, ages):
    """Remaining dependents get age 10 when dep6 is the only count and 21
    otherwise, and a count above depx raises depx, for both engines."""
    assert "If you give only `dep6`, the remaining dependents get age 10" in GUIDE
    assert "A count larger than `depx` raises `depx`" in GUIDE
    inputs = _inputs(mstat=1, **counts)
    assert inputs["age"][inputs["is_tax_unit_dependent"]].tolist() == ages
    written = generator.read_taxsim_file(
        {"taxsimid": 1, "year": 2019, "state": 5, "mstat": 1, **counts}
    )
    assert written["depx"] == len(ages)
    assert [written[f"age{slot + 1}"] for slot in range(len(ages))] == ages


def test_bundled_taxsim_claims():
    """The guides say the bundled TAXSIM-35 build deducts state income tax
    federally and applies self-employment tax to pbusinc. The design document
    gives the itemized deductions for the first record."""
    design = (REPO / "docs" / "design.md").read_text(encoding="utf-8")
    assert "$39,420" in design and "$2,420" in design
    assert "both apply self-employment tax to it" in GUIDE
    results = TaxsimRunner(
        _frame(
            "taxsimid,year,state,mstat,page,pwages,mortgage,psemp,pbusinc,idtl\n"
            "1,2023,33,1,40,84000,37000,0,0,2\n"
            "2,2023,0,1,40,0,0,100000,0,2\n"
            "3,2023,0,1,40,0,0,0,100000,2\n"
        )
    ).run(show_progress=False)
    itemizer, psemp, pbusinc = (row for _, row in results.iterrows())
    assert (itemizer["v17"], itemizer["siitax"]) == (39420, 2420)
    assert pbusinc["fica"] == psemp["fica"] > 0


def test_web_page_disables_the_salt_deduction():
    """The guide says the web page sends disable_salt: true with every file
    and that the runners leave it off."""
    assert "sends `disable_salt: true` with every file" in GUIDE
    page = (REPO / "dashboard" / "src" / "components" / "CsvRunner.jsx").read_text(
        encoding="utf-8"
    )
    # The browser run and the email run.
    assert re.findall(r"disable_salt: *(\w+)", page) == ["true", "true"]
    record = _frame(HEADER + "1,2023,5,1,50000\n")
    assert PolicyEngineRunner(record).disable_salt is False
    assert "disable_salt" not in StitchedRunner(record)._pe_kwargs


def test_columns_the_remote_runner_leaves_out():
    """The guides name the columns RemoteTaxsimRunner does not send to NBER
    (#1592). Update them when it sends more."""
    missing = set(TaxsimRunner.INCOME_COLUMNS) - set(RemoteTaxsimRunner.INCOME_COLUMNS)
    assert missing == {"pbusinc", "sbusinc", "pprofinc", "sprofinc"}
    for name in ("design.md", "security-and-deployment.md"):
        text = (REPO / "docs" / name).read_text(encoding="utf-8")
        assert "`pbusinc`, `sbusinc`, `pprofinc` and `sprofinc`" in text, name


def test_unknown_and_misspelled_columns_are_ignored():
    record = {"year": 2023, "state": 5, "mstat": 1}
    misspelled = generator.read_inputs({**record, "PWAGES": 50000, "wages": 50000})
    assert _same(misspelled["inputs"], generator.read_inputs(record)["inputs"])


def test_missing_value_words_read_as_blank():
    df = _frame("taxsimid,year,state,mstat,pwages,page\n1,2023,5,1,NA,null\n")
    assert df[["pwages", "page"]].isna().all().all()
    inputs = generator.read_inputs(df.iloc[0].to_dict())["inputs"]
    assert inputs["employment_income"].tolist() == [0]
    assert inputs["age"].tolist() == [40]


def test_output_level_claims():
    """One simulation: an idtl other than 0, 2 and 5 leaves the record's
    output cells blank, and duplicate taxsimids are both computed."""
    results = PolicyEngineRunner(
        _frame(
            "taxsimid,year,state,mstat,pwages,idtl\n"
            "1,2023,5,1,50000,7\n"
            "2,2023,5,1,50000,2\n"
            "2,2023,5,1,80000,2\n"
        )
    ).run(show_progress=False)
    odd = results[results["taxsimid"] == 1].iloc[0]
    assert pd.isna(odd["fiitax"]) and pd.isna(odd["siitax"])
    duplicates = results[results["taxsimid"] == 2]
    assert len(duplicates) == 2
    assert duplicates["fiitax"].nunique() == 2


# Columns that go to the spouse, so they count only on joint returns.
SPOUSE_COLUMNS = {"swages", "ssemp", "sbusinc", "sprofinc", "sui"}
# Signed columns whose negative part arrives as a positive deduction: nonprop
# below zero becomes alimony_expense of the same size. Conserved in magnitude.
MAGNITUDE_COLUMNS = {"nonprop"}
AMOUNT_COLUMNS = sorted(
    name
    for name, entry in generator.load_input_metadata().items()
    if entry["type"] == "Dollars per year"
)


@settings(max_examples=75, deadline=None)
@given(
    column=st.sampled_from(AMOUNT_COLUMNS),
    amount=st.integers(min_value=-5_000_000, max_value=5_000_000).filter(bool),
    mstat=st.sampled_from([1, 2, 6]),
    page=st.integers(min_value=18, max_value=95),
    sage=st.integers(min_value=18, max_value=95),
    state=st.integers(min_value=1, max_value=51),
    depx=st.integers(min_value=0, max_value=3),
)
def test_every_dollar_reaches_policyengine_exactly_once(
    column, amount, mstat, page, sage, state, depx
):
    """Conservation: whatever the filing status, ages and state, an amount
    column adds exactly its value to the PolicyEngine inputs, summed over
    people and variables. Splitting between spouses and the pension age rule
    move money between people but never create or lose it. Two intended
    exceptions: spouse columns add nothing off joint returns, and nonprop adds
    its magnitude, because a negative nonprop is entered as a deduction."""
    record = {
        "year": 2023,
        "state": state,
        "mstat": mstat,
        "page": page,
        "sage": sage,
        "depx": depx,
    }
    with_amount = generator.read_inputs({**record, column: amount})
    without = generator.read_inputs({**record, column: 0})
    added = sum(
        float(delta.sum())
        for delta in generator.changed_inputs(with_amount, without).values()
    )
    counts = column not in SPOUSE_COLUMNS or mstat == 2
    expected = abs(amount) if column in MAGNITUDE_COLUMNS else amount
    assert added == (expected if counts else 0)
