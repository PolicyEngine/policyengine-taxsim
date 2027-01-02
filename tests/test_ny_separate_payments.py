"""
New York separate-payment parity with TAXSIM.

The Additional Empire State child credit payment and the supplemental earned
income payment are separate checks, not lines on Form IT-201. TAXSIM's siitax
excludes both. PolicyEngine models them as refundable credits booked to the
return year, so the emulator zeros them (NY is SOI code 33) so siitax and the
state child credit (sctc) match TAXSIM's return-based figures. See taxsim
#1154 / #1185.

The 2023 inflation refund is also a separate check, but TAXSIM reports it:
33ny.for computes $200/$150 (single) or $400/$300 (joint) for law 2023 and
passes it through rebatef(rebate,law,2023,2025). With option 30 (which sets
option 27 = 1) TAXSIM books it to 2023 in siitax and srebate. PE-US also books
ny_inflation_refund_credit to 2023, so the emulator treats it like the other
one-time rebates (ONE_TIME_REBATE_VARIABLES): included in siitax and reported
in srebate.

Reproduces the #1154 record: NY joint 2023, one child, $14,667 wages,
$6,794 property tax. TaxAct's IT-201 shows Empire State child credit $330
(line 63) and a $1,529 refund; without the fix PolicyEngine reported sctc
$577.50 (330 + $247.50 additional payment).
"""

import pandas as pd

from policyengine_taxsim.runners.policyengine_runner import PolicyEngineRunner
from policyengine_taxsim.core.input_mapper import form_household_situation
from policyengine_taxsim.core.output_mapper import export_household
from policyengine_taxsim.core.utils import get_state_code

_COLUMNS = (
    "taxsimid,year,state,mstat,page,sage,depx,pwages,psemp,swages,ssemp,"
    "dividends,intrec,stcg,ltcg,otherprop,nonprop,pensions,gssi,pui,sui,"
    "transfers,rentpaid,proptax,otheritem,childcare,mortgage,scorp,idtl"
).split(",")


def _run_1154():
    columns = (
        "taxsimid,year,state,mstat,page,sage,depx,pwages,psemp,swages,ssemp,"
        "dividends,intrec,stcg,ltcg,otherprop,nonprop,pensions,gssi,pui,sui,"
        "transfers,rentpaid,proptax,otheritem,childcare,mortgage,scorp,idtl"
    ).split(",")
    values = [
        5024033,
        2023,
        33,
        2,
        43,
        49,
        1,
        14666.667,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        6794.4863,
        0,
        0,
        0,
        0,
        5,
    ]
    df = pd.DataFrame([dict(zip(columns, values))])
    return PolicyEngineRunner(df, logs=False).run(show_progress=False).iloc[0]


def test_ny_sctc_excludes_additional_esc_payment():
    """sctc should be the Empire State child credit alone ($330), not the
    $577.50 that includes the separate Additional ESC payment."""
    row = _run_1154()
    assert abs(row["sctc"] - 330) < 1, (
        f"NY sctc {row['sctc']} should be the $330 Empire State child credit, "
        "not include the separate Additional ESC payment"
    )


def test_ny_siitax_excludes_additional_esc_includes_inflation_refund():
    """siitax should exclude the Additional ESC payment ($247.50) and include
    the $400 inflation refund, which is also reported in srebate.

    Bundled taxsimtest (cd2026110817), this record with opt1=30, opt1v=1:
    siitax -1,678.50, srebate 400.00, sctc 33.00. Its sctc is 0.33 x the
    $330 Empire State child credit that TaxAct shows on IT-213 (taxsim
    #1461), so the bundled siitax is $297 (330 - 33) higher than the return
    gives: -1,678.50 - 297 = -1,975.50. Without the Additional ESC payment
    PolicyEngine gives exactly that; with it, -2,223."""
    row = _run_1154()
    assert abs(row["srebate"] - 400) < 1, (
        f"NY 2023 srebate {row['srebate']} should be the $400 joint inflation refund"
    )
    assert abs(row["siitax"] - (-1975.5)) < 1, (
        f"NY siitax {row['siitax']} should be -1,975.50: the Additional ESC "
        "payment excluded, the $400 inflation refund included"
    )


# taxsim #1461 rows without children (so the sctc difference in #1461 does
# not apply), plus 2022/2024/2025 controls. Expected (siitax, srebate) are
# the bundled taxsimtest output (cd2026110817, idtl=2, opt1=30, opt1v=1).
_INFLATION_REFUND_CASES = [
    # (id, year, mstat, pwages, TAXSIM siitax, TAXSIM srebate)
    (101, 2023, 1, 50000, 1945.00, 200.00),
    (104, 2023, 1, 100000, 4801.75, 150.00),
    (105, 2023, 1, 200000, 11520.00, 0.00),
    (102, 2023, 2, 100000, 3884.75, 400.00),
    (103, 2023, 2, 200000, 10550.33, 300.00),
    (106, 2022, 1, 50000, 2243.35, 0.00),
    (107, 2024, 1, 50000, 2145.00, 0.00),
    (108, 2025, 1, 50000, 2145.00, 0.00),
]


def test_ny_inflation_refund_matches_taxsim():
    """The 2023 NY inflation refund appears in srebate and in siitax, as in
    TAXSIM with option 30; other years have none."""
    df = pd.DataFrame(
        [
            {
                "taxsimid": tid,
                "year": year,
                "state": 33,
                "mstat": mstat,
                "page": 40,
                "sage": 40 if mstat == 2 else 0,
                "depx": 0,
                "pwages": wages,
                "idtl": 2,
            }
            for tid, year, mstat, wages, _, _ in _INFLATION_REFUND_CASES
        ]
    )
    out = PolicyEngineRunner(df, logs=False, disable_salt=False).run(
        show_progress=False
    )
    out = out.set_index(out["taxsimid"].astype(int))
    for tid, year, _, _, siitax, srebate in _INFLATION_REFUND_CASES:
        assert abs(float(out.loc[tid, "srebate"]) - srebate) < 1, (
            f"id {tid} ({year}): srebate {out.loc[tid, 'srebate']} != {srebate}"
        )
        assert abs(float(out.loc[tid, "siitax"]) - siitax) < 1, (
            f"id {tid} ({year}): siitax {out.loc[tid, 'siitax']} != {siitax}"
        )


def _run_1185():
    """taxsim #1185: NY head-of-household 2021, one child (age 10), $24,097.71
    wages, $1,524.17 property tax. TaxAct's return shows NY earned income
    credit $807 (IT-215 line 16 = 30% x recomputed federal EIC $2,890 - $60
    household credit) and Empire State child credit $330 (IT-213 line 16 =
    33% x the $1,000 2017-law federal CTC). Without the fix PolicyEngine adds
    the $721.62 supplemental EIC payment (25% of the federal EITC) into v39 and
    the $247.50 Additional ESC payment into sctc -- both fall-2022 separate
    checks not on the 2021 return."""
    columns = (
        "taxsimid,year,state,mstat,page,sage,depx,pwages,psemp,swages,ssemp,"
        "dividends,intrec,stcg,ltcg,otherprop,nonprop,pensions,gssi,pui,sui,"
        "transfers,rentpaid,proptax,otheritem,childcare,mortgage,scorp,idtl"
    ).split(",")
    values = [
        9326633,
        2021,
        33,
        1,
        24,
        0,
        1,
        24097.709,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        1524.1686,
        0,
        0,
        0,
        0,
        5,
    ]
    df = pd.DataFrame([dict(zip(columns, values))])
    return PolicyEngineRunner(df, logs=False).run(show_progress=False).iloc[0]


def test_ny_v39_excludes_supplemental_eic_payment():
    """v39 (state EITC) should be the NY earned income credit alone (TaxAct
    IT-215 line 16 = $807), not include the ~$721.62 supplemental EIC payment
    that would push it toward $1,508."""
    row = _run_1185()
    assert row["v39"] < 900, (
        f"NY v39 {row['v39']} should be the ~$807 NY earned income credit, "
        "not include the separate supplemental EIC payment"
    )


def test_ny_2021_siitax_excludes_supplemental_payments():
    """siitax should exclude the supplemental EIC payment ($721.62) and the
    Additional ESC payment ($247.50), separate 2021 checks not on Form IT-201.
    With both removed the refund is ~-$700.73, not the pre-fix -$1,669.85."""
    row = _run_1185()
    assert -750 < row["siitax"] < -650, (
        f"NY 2021 siitax {row['siitax']} looks like it still includes the "
        "supplemental EIC and/or Additional ESC payment (expected ~ -700.73)"
    )


# --- Cross-path consistency ------------------------------------------------
#
# The batch PolicyEngineRunner path (exercised above) and the public
# single-household path (form_household_situation -> export_household) must
# exclude the NY separate payments (and include the inflation refund)
# identically. The runner zeros them on its
# Microsimulation; input_mapper zeros them in the single-household situation.
# Both draw the variable list from NY_SEPARATE_PAYMENT_VARIABLES, so these
# tests guard against the two paths drifting apart again.

_VALUES_1154 = [
    5024033,
    2023,
    33,
    2,
    43,
    49,
    1,
    14666.667,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    6794.4863,
    0,
    0,
    0,
    0,
    5,
]
_VALUES_1185 = [
    9326633,
    2021,
    33,
    1,
    24,
    0,
    1,
    24097.709,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    0,
    1524.1686,
    0,
    0,
    0,
    0,
    5,
]


def _single_household_siitax(values):
    """Run one record through the public single-household path, the
    counterpart to the batch PolicyEngineRunner path used above."""
    record = dict(zip(_COLUMNS, values))
    record["idtl"] = 2  # standard numeric output (dict of TAXSIM variables)
    state = get_state_code(int(record["state"]))
    year = int(record["year"])
    situation = form_household_situation(year, state, record)
    output = export_household(record, situation, logs=False, disable_salt=False)
    return output["siitax"]


def test_ny_1154_siitax_consistent_across_paths():
    """taxsim #1154: the single-household path must exclude the Additional ESC
    payment and include the inflation refund exactly like the batch path, so
    both siitax figures agree (-1,975.50, see
    test_ny_siitax_excludes_additional_esc_includes_inflation_refund)."""
    batch_siitax = _run_1154()["siitax"]
    single_siitax = _single_household_siitax(_VALUES_1154)
    assert abs(single_siitax - (-1975.5)) < 1, (
        f"single-household siitax {single_siitax} should be -1,975.50"
    )
    assert abs(batch_siitax - single_siitax) < 1, (
        f"NY 2023 siitax differs across paths: batch {batch_siitax} vs "
        f"single-household {single_siitax}"
    )


def test_ny_1185_siitax_consistent_across_paths():
    """taxsim #1185: the single-household path must exclude the supplemental
    EIC payment and Additional ESC payment exactly like the batch path."""
    batch_siitax = _run_1185()["siitax"]
    single_siitax = _single_household_siitax(_VALUES_1185)
    assert -750 < single_siitax < -650, (
        f"single-household siitax {single_siitax} still looks like it includes "
        "the separate NY payments"
    )
    assert abs(batch_siitax - single_siitax) < 1, (
        f"NY 2021 siitax differs across paths: batch {batch_siitax} vs "
        f"single-household {single_siitax}"
    )
