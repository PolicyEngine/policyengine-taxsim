"""Regression tests for 50/50 spouse income splitting in PolicyEngineRunner.

Household-aggregate TAXSIM inputs (intrec, dividends, ltcg, stcg, pensions,
gssi, scorp, nonprop) have no per-spouse pair field. For MFJ, the runner
allocates these evenly between spouses so that per-person state rules (e.g. DE
age 60+ exclusion, DE pension exclusion) apply to both spouses. See issues #665
and #838.

Pension and Social Security income use an age-aware rule: split only when
both spouses are 60 or older; otherwise the full amount stays with the
primary filer to preserve state per-person elderly exclusions (CO, GA, MD,
NJ, etc.). See issue #924.
"""

import numpy as np
import pandas as pd
import pytest

from policyengine_taxsim.core.input_mapper import generate_household
from policyengine_taxsim.core.yaml_generator import PETestsYAMLGenerator
from policyengine_taxsim.runners.policyengine_runner import (
    PolicyEngineRunner,
    TaxsimMicrosimDataset,
)
from policyengine_us import Microsimulation


def _run_allocation(df, pe_var, year=2024):
    """Return the per-person values of a PE variable after dataset build."""
    ds = TaxsimMicrosimDataset(df)
    ds.generate()
    sim = Microsimulation(dataset=ds)
    return sim.calculate(pe_var, year).values


def _base_mfj_record(taxsimid=1, **overrides):
    record = {
        "taxsimid": taxsimid,
        "year": 2024,
        "state": 44,  # TX — no state tax noise
        "mstat": 2,
        "pwages": 0,
        "swages": 0,
        "page": 45,
        "sage": 45,
        "depx": 0,
        "idtl": 2,
    }
    record.update(overrides)
    return record


@pytest.mark.parametrize(
    "taxsim_field,pe_var,amount",
    [
        ("intrec", "taxable_interest_income", 100000),
        ("dividends", "qualified_dividend_income", 80000),
        ("ltcg", "long_term_capital_gains", 60000),
        ("stcg", "short_term_capital_gains", 30000),
        ("scorp", "partnership_s_corp_income", 50000),
        ("nonprop", "miscellaneous_income", 30000),
    ],
)
def test_mfj_household_income_splits_between_spouses(taxsim_field, pe_var, amount):
    """MFJ: household aggregate income should be $amount/2 on each spouse."""
    df = pd.DataFrame([_base_mfj_record(**{taxsim_field: amount})])
    values = _run_allocation(df, pe_var)
    # Two people (primary + spouse). Each should get half.
    assert len(values) == 2
    np.testing.assert_allclose(values, [amount / 2, amount / 2])


def test_mfj_negative_nonprop_splits_as_alimony_expense():
    """MFJ: negative `nonprop` (an adjustment such as alimony paid) becomes
    alimony_expense, $amount/2 on each spouse, and no income. PE-US floors
    each gross-income source at zero, so a negative miscellaneous_income would
    be lost (taxsim #1424)."""
    df = pd.DataFrame([_base_mfj_record(nonprop=-12000)])
    np.testing.assert_allclose(_run_allocation(df, "alimony_expense"), [6000, 6000])
    np.testing.assert_allclose(_run_allocation(df, "miscellaneous_income"), [0, 0])
    np.testing.assert_allclose(_run_allocation(df, "alimony_income"), [0, 0])


def test_mfj_positive_nonprop_is_miscellaneous_income_in_alabama():
    """Alabama counts miscellaneous_income since PE-US 2.231.2, so positive
    `nonprop` goes there as in other states, split 50/50."""
    df = pd.DataFrame([_base_mfj_record(state=1, nonprop=30000)])
    np.testing.assert_allclose(
        _run_allocation(df, "miscellaneous_income"), [15000, 15000]
    )
    np.testing.assert_allclose(_run_allocation(df, "alimony_income"), [0, 0])


def test_scorp_maps_to_partnership_s_corp_income():
    """TAXSIM `scorp` maps to `partnership_s_corp_income`, the variable named
    in the § 199A QBI `income_definition`, so S-corp income earns the QBID.

    Previously `scorp` mapped to the `s_corp_income` leaf. In the emulator's
    dataset every mapped PE variable is set as an input, so holding the leaf
    (a) suppressed its own uprating formula and (b) — combined with
    `qualified_business_income` also being held at 0 by the old `pbusinc`
    mapping — produced correct AGI but *no* QBID for S-corp income (Dan
    Feenberg's 2026-06-30 five-source comparison; taxsim #943/#1004/#1018).

    `partnership_s_corp_income` `adds` partnership_income + s_corp_income, so
    setting it as an input leaves both leaves at 0 while the aggregate carries
    the value into the QBI base. S-corp income remains free of self-employment
    tax (no SECA), consistent with the earlier taxsim #977 intent that scorp
    not be treated as active partnership income."""
    df = pd.DataFrame([_base_mfj_record(scorp=50000)])
    partnership_s_corp = _run_allocation(df, "partnership_s_corp_income")
    partnership = _run_allocation(df, "partnership_income")
    np.testing.assert_allclose(partnership_s_corp, [25000.0, 25000.0])
    # The value lives in the aggregate; the partnership leaf stays 0 so scorp
    # is never misclassified as active partnership income subject to SECA.
    np.testing.assert_allclose(partnership, [0.0, 0.0])


@pytest.mark.parametrize(
    "taxsim_field,pe_var,amount",
    [
        ("intrec", "taxable_interest_income", 100000),
        ("pensions", "taxable_private_pension_income", 50000),
        ("gssi", "social_security_retirement_reported", 40000),
        ("nonprop", "miscellaneous_income", 30000),
    ],
)
def test_single_filer_household_income_stays_on_primary(taxsim_field, pe_var, amount):
    """Single: household income stays fully on the primary (no spouse exists)."""
    df = pd.DataFrame(
        [
            {
                "taxsimid": 1,
                "year": 2024,
                "state": 44,
                "mstat": 1,
                "pwages": 0,
                "swages": 0,
                "page": 45,
                "sage": 0,
                "depx": 0,
                taxsim_field: amount,
                "idtl": 2,
            }
        ]
    )
    values = _run_allocation(df, pe_var)
    assert len(values) == 1
    assert values[0] == amount


def test_pension_splits_when_both_spouses_are_60_plus():
    """Pension: when both spouses ≥ 60, allocate 50/50 so both qualify
    for state per-person elderly pension exclusions."""
    df = pd.DataFrame([_base_mfj_record(page=65, sage=65, pensions=40000)])
    values = _run_allocation(df, "taxable_private_pension_income")
    np.testing.assert_allclose(values, [20000.0, 20000.0])


def test_pension_splits_when_both_spouses_are_55_plus():
    """Pension: when both spouses ≥ 55 (CO's threshold), allocate 50/50
    so each spouse claims the per-person CO pension subtraction. See
    taxsim issue #933: CO joint, page=58, sage=56 — both qualify for
    CO's 55-64 $20K subtraction. Pre-fix PE put pension on primary
    only, giving $20K total subtraction; correct behavior splits 50/50
    so each spouse claims $20K = $40K total (matching TaxAct)."""
    df = pd.DataFrame([_base_mfj_record(page=58, sage=56, pensions=40000)])
    values = _run_allocation(df, "taxable_private_pension_income")
    np.testing.assert_allclose(values, [20000.0, 20000.0])


def test_pension_goes_to_primary_when_primary_is_older():
    """Pension: mixed-age, primary older — keep full pension on primary
    so they claim the per-person elderly exclusion. Splitting 50/50 would
    push half onto the under-60 spouse and lose half the exclusion
    (see #838 validation)."""
    df = pd.DataFrame([_base_mfj_record(page=70, sage=50, pensions=40000)])
    values = _run_allocation(df, "taxable_private_pension_income")
    np.testing.assert_allclose(values, [40000.0, 0.0])


def test_pension_goes_to_spouse_when_spouse_is_older():
    """Pension: mixed-age, spouse older — assign full pension to spouse
    so the qualifying filer claims the exclusion. See taxsim issue #774:
    IA pension subtraction is age-55+, and with page=54 / sage=55 the
    older spouse should hold the pension."""
    df = pd.DataFrame([_base_mfj_record(page=54, sage=55, pensions=40000)])
    values = _run_allocation(df, "taxable_private_pension_income")
    np.testing.assert_allclose(values, [0.0, 40000.0])


def test_pension_splits_when_both_spouses_under_threshold():
    """Pension: when both spouses are on the same (younger) side of the
    eligibility line, split 50/50 — matching TAXSIM (which splits the
    household pension column) and giving age-independent per-person
    exclusions (KY, OK) to both spouses. See taxsim #965 (KY) / #966 (OK):
    both filers age 45, where dumping pension on the primary denied the
    spouse's exclusion. Verified against the NBER binary."""
    df = pd.DataFrame([_base_mfj_record(page=45, sage=45, pensions=30000)])
    values = _run_allocation(df, "taxable_private_pension_income")
    np.testing.assert_allclose(values, [15000.0, 15000.0])


def test_pension_routes_to_older_spouse_when_straddling_ga_age_62():
    """Pension, per-state age: Georgia's retirement exclusion qualifies at
    62 (not the 55 default). A GA 65/61 couple are both ≥55 but straddle
    GA's 62 gate, so the pension routes entirely to the 65-year-old; a 50/50
    split would strand the 61-year-old's half, which GA cannot exclude under
    62 (taxsim #1027). state=11 is GA."""
    df = pd.DataFrame([_base_mfj_record(state=11, page=65, sage=61, pensions=77954)])
    values = _run_allocation(df, "taxable_private_pension_income")
    np.testing.assert_allclose(values, [77954.0, 0.0])


def test_pension_splits_for_ga_couple_both_over_62():
    """Pension, per-state age: a GA couple both ≥62 are on the qualifying
    side of GA's 62 gate, so split 50/50."""
    df = pd.DataFrame([_base_mfj_record(state=11, page=66, sage=64, pensions=80000)])
    values = _run_allocation(df, "taxable_private_pension_income")
    np.testing.assert_allclose(values, [40000.0, 40000.0])


def test_pension_splits_for_ga_couple_55_to_61_both_below_62():
    """Pension, per-state age: a GA couple both in 55-61 are both below
    GA's 62 gate (same, non-qualifying side), so split 50/50 — neither
    qualifies for GA's exclusion regardless of allocation."""
    df = pd.DataFrame([_base_mfj_record(state=11, page=60, sage=58, pensions=80000)])
    values = _run_allocation(df, "taxable_private_pension_income")
    np.testing.assert_allclose(values, [40000.0, 40000.0])


def test_pension_splits_for_ky_mixed_age_independent_exclusion():
    """Pension, age-independent state: Kentucky's $31,110 retirement exclusion
    is per-person with no age requirement (Schedule P), and kytax caps the
    combined pension at $31,110*nret == the 50/50-split result. So a mixed-age
    KY couple splits 50/50 rather than routing to the older spouse, which would
    strand the younger spouse's exclusion (taxsim #1026). state=18 is KY."""
    df = pd.DataFrame([_base_mfj_record(state=18, page=59, sage=37, pensions=71414.92)])
    values = _run_allocation(df, "taxable_private_pension_income")
    np.testing.assert_allclose(values, [35707.46, 35707.46])


def test_pension_routes_to_older_spouse_for_mt_mixed_age():
    """Pension, Montana: for 2021-2023 TAXSIM's mttax taxes a joint return in
    two columns and calls splitagi, which gives a mixed-age pension to the
    spouse aged 55 or older. So a mixed-age MT couple (56/51) uses the default
    rule: the whole pension goes to the 56-year-old. state=27 is MT."""
    df = pd.DataFrame(
        [_base_mfj_record(year=2023, state=27, page=56, sage=51, pensions=20000)]
    )
    values = _run_allocation(df, "taxable_private_pension_income", year=2023)
    np.testing.assert_allclose(values, [20000.0, 0.0])


# Montana mixed-age couples (state=27, MFJ). Expected fiitax, siitax and
# srebate are the bundled taxsimtest output (cd2026110817, idtl=2, opt1=30,
# opt1v=1). A 50/50 pension split gives a different siitax + srebate for the
# first four cases (2021: 4,635.51; 2022: 1,442.60; 2023: 3,273.95 and
# 1,128.70).
_MT_MIXED_AGE_CASES = [
    # (year, page, sage, pwages, swages, pensions, fiitax, siitax, srebate)
    (2021, 56, 51, 60000, 0, 40000, 5790.00, 2778.22, 2500.00),
    (2022, 56, 51, 30000, 0, 20000, 2481.00, 1731.65, 0.00),
    (2023, 56, 51, 40000, 30000, 20000, 7036.00, 3616.25, 0.00),
    (2023, 51, 56, 0, 30000, 20000, 2236.00, 1644.40, 0.00),
]


@pytest.mark.parametrize(
    "year,page,sage,pwages,swages,pensions,fiitax,siitax,srebate",
    _MT_MIXED_AGE_CASES,
)
def test_mt_mixed_age_pension_matches_taxsim(
    year, page, sage, pwages, swages, pensions, fiitax, siitax, srebate
):
    """Routing the pension to the spouse aged 55 or older gives TAXSIM's
    fiitax and siitax + srebate for mixed-age MT couples in 2021-2023."""
    df = pd.DataFrame(
        [
            _base_mfj_record(
                year=year,
                state=27,
                page=page,
                sage=sage,
                pwages=pwages,
                swages=swages,
                pensions=pensions,
                opt1=30,
                opt1v=1,
            )
        ]
    )
    result = PolicyEngineRunner(df, logs=False, disable_salt=False).run(
        show_progress=False
    )
    row = result.iloc[0]
    assert float(row["fiitax"]) == pytest.approx(fiitax, abs=1.0)
    assert float(row["siitax"]) + float(row["srebate"]) == pytest.approx(
        siitax + srebate, abs=1.0
    )


def test_gssi_ignores_per_state_pension_age_for_ga_straddle():
    """gssi: the per-state pension age (GA 62) applies to the pension field
    only, NOT to Social Security. A GA 65/61 couple straddles GA's 62
    pension gate, so the *pension* routes to the older spouse — but SS is
    exempt regardless of age, so gssi still splits 50/50 on the default 55
    gate. Routing gssi on the 62 gate over-excluded SS and diverged from
    TAXSIM (eCPS regression record #27269, GA 68/60)."""
    df = pd.DataFrame([_base_mfj_record(state=11, page=65, sage=61, gssi=40000)])
    values = _run_allocation(df, "social_security_retirement_reported")
    np.testing.assert_allclose(values, [20000.0, 20000.0])


def test_gssi_splits_when_both_spouses_are_60_plus():
    """gssi: when both spouses ≥ 60, allocate 50/50 so both qualify
    for state per-person SS exclusions."""
    df = pd.DataFrame([_base_mfj_record(page=65, sage=65, gssi=40000)])
    values = _run_allocation(df, "social_security_retirement_reported")
    np.testing.assert_allclose(values, [20000.0, 20000.0])


def test_gssi_goes_to_older_spouse_for_mixed_age_couple():
    """gssi: mixed-age (primary 75, spouse 40), keep full SS on the older
    primary so age-based state exclusions (CO, MD) reach the qualifying
    filer. See taxsim issue #924."""
    df = pd.DataFrame([_base_mfj_record(page=75, sage=40, gssi=40000)])
    values = _run_allocation(df, "social_security_retirement_reported")
    np.testing.assert_allclose(values, [40000.0, 0.0])


def test_gssi_goes_to_spouse_when_spouse_is_older():
    """gssi: mixed-age, spouse older — assign all SS to spouse so they
    claim the age-based subtraction."""
    df = pd.DataFrame([_base_mfj_record(page=40, sage=75, gssi=40000)])
    values = _run_allocation(df, "social_security_retirement_reported")
    np.testing.assert_allclose(values, [0.0, 40000.0])


def test_gssi_splits_when_both_spouses_under_threshold():
    """gssi: when both spouses are on the same (younger) side of the
    eligibility line, split 50/50 — matching TAXSIM. Mirrors the pension
    rule (see taxsim #924 for the mixed-age -> older convention)."""
    df = pd.DataFrame([_base_mfj_record(page=45, sage=45, gssi=40000)])
    values = _run_allocation(df, "social_security_retirement_reported")
    np.testing.assert_allclose(values, [20000.0, 20000.0])


def test_gssi_reaches_the_reported_retirement_input():
    """gssi is the Social Security a record reports, so every path gives it
    to PolicyEngine US as the input `social_security_retirement_reported`,
    never as `social_security_retirement`, which PolicyEngine US calculates
    from the reported amount: the runner's dataset, the single-household
    situation, and the YAML test case written from that situation."""
    record = _base_mfj_record(page=65, sage=65, gssi=40000)

    dataset = TaxsimMicrosimDataset(pd.DataFrame([record]))
    try:
        dataset.generate()
        stored_inputs = dataset.load_dataset()
        calculated_retirement = (
            Microsimulation(dataset=dataset)
            .calculate("social_security_retirement", 2024)
            .values
        )
    finally:
        dataset.cleanup()
    assert stored_inputs.get("social_security_retirement", {}) == {}
    np.testing.assert_allclose(
        stored_inputs["social_security_retirement_reported"]["2024"],
        [20000.0, 20000.0],
    )
    # PolicyEngine US calculates the benefit from the reported input.
    np.testing.assert_allclose(calculated_retirement, [20000.0, 20000.0])

    situation = generate_household(dict(record))
    for person in situation["people"].values():
        assert "social_security_retirement" not in person
    assert [
        person["social_security_retirement_reported"]["2024"]
        for person in situation["people"].values()
    ] == [20000.0, 20000.0]

    [test_case] = PETestsYAMLGenerator().generate_yaml(
        household_data=situation,
        pe_outputs=[{"variable": "income_tax", "value": 0}],
    )
    for person in test_case["input"]["people"].values():
        assert "social_security_retirement" not in person
    assert [
        person["social_security_retirement_reported"]
        for person in test_case["input"]["people"].values()
    ] == [20000.0, 20000.0]


def test_de_elderly_pension_matches_issue_838():
    """End-to-end: DE elderly couple with pension income should produce
    a state tax close to TAXSIM after the 50/50 split. Issue #838 reported
    a $848 siitax where TAXSIM gave $386; after the fix PE gives ~$276."""
    df = pd.DataFrame(
        [
            {
                "taxsimid": 838,
                "year": 2024,
                "state": 8,  # DE
                "mstat": 2,
                "pwages": 0,
                "swages": 20000,
                "page": 65,
                "sage": 65,
                "depx": 2,
                "age1": 8,
                "age2": 12,
                "pensions": 44000,
                "idtl": 2,
            }
        ]
    )
    result = PolicyEngineRunner(df).run()
    siitax = result["siitax"].iloc[0]
    # Pre-fix was $848; TAXSIM is $386. Guard against a regression
    # past $500 (well below the pre-fix value) without pinning to an
    # exact number that may drift with policyengine-us releases.
    assert siitax < 500, (
        f"DE elderly pension siitax {siitax} looks like the split regressed"
    )
