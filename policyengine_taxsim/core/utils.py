import functools
import numpy as np
import pandas as pd
import yaml
from pathlib import Path


@functools.lru_cache(maxsize=1)
def load_variable_mappings():
    """Load variable mappings from YAML file (cached after first call)."""
    config_path = Path(__file__).parent.parent / "config" / "variable_mappings.yaml"
    with open(config_path, "r") as f:
        return yaml.safe_load(f)


# TAXSIM `nonprop` (other non-property income) is a signed column: TAXSIM
# documents alimony, nonwage fellowships and itemizers' state income tax
# refunds as positive examples, and says adjustments such as alimony paid,
# Keogh/IRA contributions, the foreign income exclusion and NOLs "can be
# entered here as negative income". taxsimtest treats the two signs
# differently: positive nonprop raises federal AGI and every state's income
# base, while negative nonprop lowers federal AGI and the state bases of
# states that take federal adjustments, but not Pennsylvania's or New
# Jersey's. PE-US's irs_gross_income counts only the positive part of each
# income source, so a negative value in an income variable would be dropped.
# Each sign therefore feeds its own PolicyEngine variable, holding that sign's
# magnitude:
#   - positive -> miscellaneous_income: gross income with no treatment of its
#     own, outside the net-investment-income base, earned income and SECA;
#   - negative -> alimony_expense: an above-the-line deduction with no cap
#     (gated on divorce_year, whose PE-US default of 2010 predates the TCJA's
#     2019 cutoff, so it reaches federal AGI).
# TAXSIM column that feeds NONPROP_VARIABLES.
NONPROP_SOURCE = "nonprop"

# States where the positive part goes to alimony_income instead: a state whose
# PE-US gross-income source list names alimony_income but not
# miscellaneous_income, so miscellaneous_income would go untaxed there while
# taxsimtest taxes nonprop. There are none: AL, AR and MS were here until
# PE-US 2.231.2 added miscellaneous_income to their lists (PE-US #12567).
# alimony_income is not used otherwise because PE-US gives alimony treatment
# taxsimtest does not give nonprop: Georgia's retirement-income exclusion
# (age 62+), and the Pennsylvania tax-forgiveness and Rhode Island
# property-tax-relief income tests, which add alimony on top of income that
# already holds it (taxsim #1424).
NONPROP_ALIMONY_STATES = frozenset()

# PolicyEngine variables fed by nonprop; see nonprop_parts.
NONPROP_VARIABLES = ("miscellaneous_income", "alimony_income", "alimony_expense")


def signed_part(value, sign):
    """Magnitude of the ``sign`` (+1 or -1) part of ``value``; 0 otherwise
    (including for a missing value: None, a blank string, NaN or pd.NA)."""
    if isinstance(value, str):
        value = value.strip()
    if value is None or (np.ndim(value) == 0 and pd.isna(value)):
        return 0.0
    number = float(value or 0)
    if number != number:  # NaN from a string such as "nan"
        return 0.0
    return max(sign * number, 0.0) + 0.0  # + 0.0 turns -0.0 into 0.0


def nonprop_parts(value, state_code):
    """Household amount of each NONPROP_VARIABLES entry for a TAXSIM
    ``nonprop`` of ``value`` in the state with postal code ``state_code``."""
    positive = signed_part(value, 1)
    as_alimony = str(state_code).upper() in NONPROP_ALIMONY_STATES
    return {
        "miscellaneous_income": 0.0 if as_alimony else positive,
        "alimony_income": positive if as_alimony else 0.0,
        "alimony_expense": signed_part(value, -1),
    }


STATE_MAPPING = {
    1: "AL",
    2: "AK",
    3: "AZ",
    4: "AR",
    5: "CA",
    6: "CO",
    7: "CT",
    8: "DE",
    9: "DC",
    10: "FL",
    11: "GA",
    12: "HI",
    13: "ID",
    14: "IL",
    15: "IN",
    16: "IA",
    17: "KS",
    18: "KY",
    19: "LA",
    20: "ME",
    21: "MD",
    22: "MA",
    23: "MI",
    24: "MN",
    25: "MS",
    26: "MO",
    27: "MT",
    28: "NE",
    29: "NV",
    30: "NH",
    31: "NJ",
    32: "NM",
    33: "NY",
    34: "NC",
    35: "ND",
    36: "OH",
    37: "OK",
    38: "OR",
    39: "PA",
    40: "RI",
    41: "SC",
    42: "SD",
    43: "TN",
    44: "TX",
    45: "UT",
    46: "VT",
    47: "VA",
    48: "WA",
    49: "WV",
    50: "WI",
    51: "WY",
}


STATE_NUMBERS = {code: number for number, code in STATE_MAPPING.items()}

# TAXSIM state 0 means no state tax; its full text output (idtl=5) prints
# "State not specified" in place of a state.
NO_STATE = 0
NO_STATE_LABEL = "State not specified"
# PolicyEngine always simulates a household in some state, so a state-0 record
# is simulated in Texas, which levies no individual income tax. This is a
# calculation proxy only: state-0 records are never reported or echoed as TX.
NO_STATE_TAX_PROXY = 44


def validate_state_number(state_number):
    """Return a TAXSIM SOI state number (0-51) as an int.

    A missing value (None, blank, NaN, pd.NA) is state 0, as in TAXSIM. Any
    other value outside 0-51 raises ValueError, as TAXSIM stops at the first
    invalid state code; -1 (TAXSIM's compute-every-state option) is not
    supported.
    """
    if isinstance(state_number, str):
        if not state_number.strip():
            return NO_STATE
    elif state_number is None or (np.ndim(state_number) == 0 and pd.isna(state_number)):
        return NO_STATE
    try:
        number = float(state_number)
    except (TypeError, ValueError):
        raise ValueError(
            f"TAXSIM state code must be a number, got {state_number!r}"
        ) from None
    if np.isnan(number):
        return NO_STATE
    if not number.is_integer():
        raise ValueError(f"TAXSIM state code must be an integer, got {number!r}")
    if number == -1:
        raise ValueError("TAXSIM state -1 (compute every state) is not supported")
    if not NO_STATE <= number <= max(STATE_MAPPING):
        raise ValueError(f"{int(number)} is not a valid TAXSIM SOI state code (0-51)")
    return int(number)


def get_state_code(state_number):
    """Postal code of a TAXSIM SOI state number, or None for state 0.

    For labels and reports: state 0 (no state tax) has no postal code and is
    never attributed to a real state. Invalid numbers raise ValueError.
    """
    number = validate_state_number(state_number)
    return None if number == NO_STATE else STATE_MAPPING[number]


def get_state_label(state_number):
    """Postal code of a TAXSIM SOI state number, or TAXSIM's wording for 0."""
    return get_state_code(state_number) or NO_STATE_LABEL


def get_calculation_state_code(state_number):
    """Postal code of the state PolicyEngine simulates for a TAXSIM record.

    State 0 (no state tax) uses NO_STATE_TAX_PROXY. Use only to build or read
    a simulation, never to label output.
    """
    return STATE_MAPPING[validate_state_number(state_number) or NO_STATE_TAX_PROXY]


def get_calculation_fips(state_number):
    """FIPS code of the state PolicyEngine simulates for a TAXSIM record."""
    return SOI_TO_FIPS_MAP[validate_state_number(state_number) or NO_STATE_TAX_PROXY]


def get_state_number(state_code):
    """TAXSIM SOI state number of a postal code; None (no state) is 0."""
    if state_code is None:
        return NO_STATE
    try:
        return STATE_NUMBERS[str(state_code).upper()]
    except KeyError:
        raise ValueError(f"Unknown state code {state_code!r}") from None


def is_date(string):
    """Check if a string represents a valid year."""
    try:
        year = int(string)
        return 1900 <= year <= 2100  # Assuming years between 1900 and 2100 are valid
    except ValueError:
        return False


def to_roundedup_number(value):
    if isinstance(value, np.ndarray):
        return round(value[0], 2)
    else:
        return round(value, 2)


# Age given to dependents counted in `dep6` (under 6). TAXSIM's numlt counts
# every dep6 child below any cutoff under 6 (Oregon's under-3 EITC rate,
# Utah's under-4 credit, the under-6 credits), and the bundled taxsimtest
# gives a dep6 child the same fiitax and siitax as a child with age1=1.
# TAXSIM-35 also says "Code infants as 1".
DEP6_AGE = 1


def _dep6_count(taxsim_vars):
    """Number of dependents under 6 (`dep6`); 0 when absent or blank."""
    value = taxsim_vars.get("dep6")
    if value is None or value == "":
        return 0
    try:
        value = float(value)
    except (TypeError, ValueError):
        return 0
    if np.isnan(value):
        return 0
    return max(int(value), 0)


def convert_taxsim32_dependents(taxsim_vars):
    """
    Convert TAXSIM32 dependent count format (dep13, dep17, dep18)
    to individual age format (age1, age2, etc.).

    TAXSIM32 format uses cumulative counts:
    - dep6: Number of dependents under 6 (TAXSIM-35 input 37)
    - dep13: Number of dependents under 13 (includes those under 6)
    - dep17: Number of dependents under 17 (includes those under 13)
    - dep18: Number of dependents under 18 (includes those under 17 and 13)

    This function infers individual ages based on these counts.
    If depx exceeds dep18, additional dependents are assigned age 21.
    Dependents counted in dep6 are assigned age 1 (see DEP6_AGE).

    Args:
        taxsim_vars (dict): Dictionary containing TAXSIM input variables

    Returns:
        dict: Updated dictionary with age1, age2, etc. fields added
    """
    # Check if we have the TAXSIM32 format fields present
    # Just check for presence, not values, since all three could be 0 with depx > 0 (all dependents 18+)
    has_taxsim32_fields = (
        "dep13" in taxsim_vars or "dep17" in taxsim_vars or "dep18" in taxsim_vars
    )

    # Check if we already have individual age fields explicitly set (including 0 for newborns)
    # We consider age fields as explicitly set if they exist in the input
    has_individual_age_fields = any(
        f"age{i}" in taxsim_vars and taxsim_vars[f"age{i}"] is not None
        for i in range(1, 12)
    )

    # Get depx value
    depx = int(taxsim_vars.get("depx", 0) or 0)

    # Only convert if:
    # 1. We have TAXSIM32 fields (dep13/17/18) with meaningful values
    # 2. AND we don't already have individual age fields set
    # This ensures we only convert when TAXSIM32 format is actually being used
    dep6 = _dep6_count(taxsim_vars)
    if has_taxsim32_fields and not has_individual_age_fields:
        # Each narrower count is a lower bound on the wider cumulative counts
        # (as in TAXSIM's numlt), so an absent or missing wider count cannot
        # turn known younger dependents into older ones or drop them.
        dep13 = max(int(taxsim_vars.get("dep13", 0) or 0), dep6)
        dep17 = max(int(taxsim_vars.get("dep17", 0) or 0), dep13)
        dep18 = max(int(taxsim_vars.get("dep18", 0) or 0), dep17)
        depx = int(taxsim_vars.get("depx", 0) or 0)

        # Calculate the number of dependents in each age bracket
        # Note: These are cumulative, so we need to subtract to get individual counts
        num_under_6 = dep6
        num_under_13 = dep13 - dep6
        num_13_to_16 = dep17 - dep13  # Those under 17 but not under 13
        num_17 = dep18 - dep17  # Those under 18 but not under 17 (i.e., exactly 17)

        # Calculate number of dependents 18 or older
        num_18_or_older = 0
        if depx > dep18:
            num_18_or_older = depx - dep18  # These will be assigned age 21

        # Set depx to the total number of dependents if not already set
        if "depx" not in taxsim_vars or taxsim_vars["depx"] is None:
            taxsim_vars["depx"] = max(depx, dep18)
        else:
            # Ensure depx is at least as large as dep18
            taxsim_vars["depx"] = max(int(taxsim_vars["depx"]), dep18)

        # Generate individual ages based on the counts
        # We'll use typical ages for each bracket
        dep_counter = 1

        # Add dependents under 6 (age DEP6_AGE)
        for _ in range(num_under_6):
            if dep_counter <= 11:
                taxsim_vars[f"age{dep_counter}"] = DEP6_AGE
                dep_counter += 1

        # Add the other dependents under 13 (use age 10 as default)
        for _ in range(num_under_13):
            if dep_counter <= 11:  # TAXSIM supports up to 11 dependents
                taxsim_vars[f"age{dep_counter}"] = 10
                dep_counter += 1

        # Add dependents aged 13-16 (use age 15 as default)
        for _ in range(num_13_to_16):
            if dep_counter <= 11:
                taxsim_vars[f"age{dep_counter}"] = 15
                dep_counter += 1

        # Add dependents aged 17 (use age 17)
        for _ in range(num_17):
            if dep_counter <= 11:
                taxsim_vars[f"age{dep_counter}"] = 17
                dep_counter += 1

        # Add dependents aged 18 or older (use age 21 as default for adult dependents)
        for _ in range(num_18_or_older):
            if dep_counter <= 11:
                taxsim_vars[f"age{dep_counter}"] = 21
                dep_counter += 1

    elif dep6 > 0 and not has_individual_age_fields:
        # dep6 without dep13/dep17/dep18: the first dep6 dependents are
        # under 6; the others keep the default child age, as with depx alone.
        taxsim_vars["depx"] = max(int(taxsim_vars.get("depx", 0) or 0), dep6)
        for i in range(1, min(dep6, 11) + 1):
            taxsim_vars[f"age{i}"] = DEP6_AGE

    # Handle NaN and age 0 inputs - default them to age 10
    # Check all age fields up to age11
    for i in range(1, 12):
        age_field = f"age{i}"
        if age_field in taxsim_vars:
            age_value = taxsim_vars[age_field]
            # Check for NaN (using numpy's isnan if it's a numpy type, or math.isnan for regular floats)
            is_nan = False
            try:
                import math

                if isinstance(age_value, (float, np.floating)):
                    is_nan = (
                        math.isnan(age_value)
                        if not isinstance(age_value, np.ndarray)
                        else np.isnan(age_value)
                    )
            except (TypeError, ValueError):
                pass

            # If age is NaN or 0, default to 10
            if is_nan or age_value == 0 or age_value == 0.0:
                taxsim_vars[age_field] = 10

    return taxsim_vars


def get_ordinal(n):
    ordinals = {
        1: "first",
        2: "second",
        3: "third",
        4: "fourth",
        5: "fifth",
        6: "sixth",
        7: "seventh",
        8: "eighth",
        9: "ninth",
        10: "tenth",
    }
    return ordinals.get(n, f"{n}th")


# TAXSIM SOI to PolicyEngine FIPS state code mapping
# Based on https://taxsim.nber.org/statesoi.html and PolicyEngine's state mapping
SOI_TO_FIPS_MAP = {
    1: 1,  # Alabama
    2: 2,  # Alaska
    3: 4,  # Arizona
    4: 5,  # Arkansas
    5: 6,  # California
    6: 8,  # Colorado
    7: 9,  # Connecticut
    8: 10,  # Delaware
    9: 11,  # DC
    10: 12,  # Florida
    11: 13,  # Georgia
    12: 15,  # Hawaii
    13: 16,  # Idaho
    14: 17,  # Illinois
    15: 18,  # Indiana
    16: 19,  # Iowa
    17: 20,  # Kansas
    18: 21,  # Kentucky
    19: 22,  # Louisiana
    20: 23,  # Maine
    21: 24,  # Maryland
    22: 25,  # Massachusetts
    23: 26,  # Michigan
    24: 27,  # Minnesota
    25: 28,  # Mississippi
    26: 29,  # Missouri
    27: 30,  # Montana
    28: 31,  # Nebraska
    29: 32,  # Nevada
    30: 33,  # NewHampshire
    31: 34,  # NewJersey
    32: 35,  # NewMexico
    33: 36,  # NewYork (SOI 33 → FIPS 36!)
    34: 37,  # NorthCarolina
    35: 38,  # NorthDakota
    36: 39,  # Ohio
    37: 40,  # Oklahoma
    38: 41,  # Oregon
    39: 42,  # Pennsylvania
    40: 44,  # RhodeIsland
    41: 45,  # SouthCarolina
    42: 46,  # SouthDakota
    43: 47,  # Tennessee
    44: 48,  # Texas
    45: 49,  # Utah
    46: 50,  # Vermont
    47: 51,  # Virginia
    48: 53,  # Washington
    49: 54,  # WestVirginia
    50: 55,  # Wisconsin
    51: 56,  # Wyoming
}

# Reverse mapping: FIPS → SOI (for statefip input support). Identical to
# TAXSIM's ifip2irs table (staten.for) for every state and DC.
FIPS_TO_SOI_MAP = {fips: soi for soi, fips in SOI_TO_FIPS_MAP.items()}


def resolve_statefip(state, statefip):
    """Return a record's SOI state after applying TAXSIM-35's statefip input.

    TAXSIM takes the state as either ``state`` (SOI code) or ``statefip``
    (FIPS code, 1 for Alabama to 56 for Wyoming) and stops with an error when
    both are nonzero. A missing ``statefip`` is 0 and leaves ``state`` as
    given. TAXSIM computes no state tax for FIPS codes that are not a state or
    DC (3, 7, 14, 43, 52); these raise instead, as almost certain input errors.
    """
    if isinstance(statefip, str):
        statefip = statefip.strip() or None
    if statefip is None or (np.ndim(statefip) == 0 and pd.isna(statefip)):
        return state
    try:
        fips = float(statefip)
    except (TypeError, ValueError):
        raise ValueError(f"statefip must be a number, got {statefip!r}") from None
    if fips == 0:
        return state
    if fips not in FIPS_TO_SOI_MAP:
        raise ValueError(
            "statefip must be a valid US state FIPS code (1-56, including DC) "
            f"or 0, got {statefip!r}"
        )
    try:
        given_state = validate_state_number(state)
    except ValueError:
        given_state = None  # invalid (e.g. -1), but not "no state"
    if given_state != NO_STATE:
        raise ValueError(
            f"state {state!r} and statefip {statefip!r} are both nonzero; "
            "TAXSIM accepts only one of them"
        )
    return FIPS_TO_SOI_MAP[int(fips)]


def apply_statefip(taxsim_vars):
    """Single-record input with ``statefip`` folded into ``state``.

    Returns a copy when ``statefip`` is present, so the caller's record is
    left as given and can be passed through the single-household path again.
    """
    if "statefip" not in taxsim_vars:
        return taxsim_vars
    record = dict(taxsim_vars)
    record["state"] = resolve_statefip(record.get("state"), record.pop("statefip"))
    return record
