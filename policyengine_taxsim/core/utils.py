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


TAXSIM32_COUNT_COLUMNS = ("dep13", "dep17", "dep18")
DEPENDENT_AGE_COLUMNS = tuple(f"age{i}" for i in range(1, 12))


def _is_missing_count(value):
    """Return True when a TAXSIM count field is absent, NaN, or blank text."""
    return pd.isna(value) or (isinstance(value, str) and value.strip() == "")


def convert_taxsim32_dependents(taxsim_vars):
    """Normalize a TAXSIM row's dependent counts and ages in place.

    Supports cumulative TAXSIM-32/35 count inputs:
    - ``dep6``: dependents under 6 (TAXSIM-35 input 37), assigned ``DEP6_AGE`` (1).
    - ``dep13``: children under 13 with eligible child-care expenses (TAXSIM-32
      input 8), assigned age 10 above ``dep6``.
    - ``dep17``: children under 17 for the child tax credit (TAXSIM-32 input 9),
      assigned age 15 above ``dep13``.
    - ``dep18``: qualifying children for the EITC (TAXSIM-32 input 10; NBER
      allows an eligible 18-year-old or full-time student under 24, represented
      here by proxy age 17 above ``dep17``).

    A row with at least one non-missing ``dep13``, ``dep17``, or ``dep18`` count
    and no positive ``age1``..``age11`` infers dependent ages from cumulative
    counts (``dep6 <= dep13 <= dep17 <= dep18``, with omitted wider counts
    inheriting the previous narrower count) and assigns age 21 to dependents
    beyond ``dep18``. A row with no ``dep13``..``dep18`` counts, positive
    ``dep6``, and no positive age assigns ``DEP6_AGE`` to the first ``dep6``
    slots and leaves other dependents at default age 10. Remaining missing or
    zero ``age1``..``age11`` slots default to 10.
    """

    def count(column, default=0):
        value = taxsim_vars.get(column)
        if _is_missing_count(value):
            return default
        return int(pd.to_numeric(value) if isinstance(value, str) else value)

    depx = count("depx")
    dep6 = max(count("dep6"), 0)
    has_counts = any(
        not _is_missing_count(taxsim_vars.get(col)) for col in TAXSIM32_COUNT_COLUMNS
    )
    ages = {}
    for col in DEPENDENT_AGE_COLUMNS:
        age = taxsim_vars.get(col)
        if isinstance(age, str):
            age = np.nan if age.strip() == "" else pd.to_numeric(age)
        ages[col] = age
    has_positive_age = any(pd.notna(age) and age > 0 for age in ages.values())
    if has_counts and not has_positive_age:
        dep13 = max(count("dep13", dep6), dep6)
        dep17 = max(count("dep17", dep13), dep13)
        dep18 = max(count("dep18", dep17), dep17)
        bands = (
            (DEP6_AGE, dep6),
            (10, dep13 - dep6),
            (15, dep17 - dep13),
            (17, dep18 - dep17),
            (21, max(depx - dep18, 0)),
        )
        slot = 0
        for age, size in bands:
            for _ in range(min(max(size, 0), len(DEPENDENT_AGE_COLUMNS) - slot)):
                ages[DEPENDENT_AGE_COLUMNS[slot]] = age
                slot += 1
        depx = max(depx, dep18)
    elif dep6 > 0 and not has_positive_age:
        depx = max(depx, dep6)
        for slot in range(min(dep6, len(DEPENDENT_AGE_COLUMNS))):
            ages[DEPENDENT_AGE_COLUMNS[slot]] = DEP6_AGE

    taxsim_vars["depx"] = depx
    for col, age in ages.items():
        taxsim_vars[col] = 10 if pd.isna(age) or age == 0 else age

    return taxsim_vars


def convert_taxsim32_dependent_rows(df):
    """Apply the scalar converter to a frame and replace its dependent columns."""
    output_columns = ["depx", *DEPENDENT_AGE_COLUMNS]
    input_columns = [*output_columns, "dep6", *TAXSIM32_COUNT_COLUMNS]
    rows = df.reindex(columns=input_columns).itertuples(index=False, name=None)
    converted = [
        convert_taxsim32_dependents(dict(zip(input_columns, row))) for row in rows
    ]
    df[output_columns] = pd.DataFrame(converted, columns=output_columns, index=df.index)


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


def normalize_idtl(column: pd.Series) -> pd.Series:
    """``idtl`` as numbers, whatever type the caller's column has.

    A missing or blank value asks for the standard output (0). Text that is no
    number, or True or False, stays as it is, for the engine to reject.
    """
    values = column.astype(object)
    numbers = pd.to_numeric(values, errors="coerce").astype("float64")
    numbers = numbers.mask(values.map(lambda v: isinstance(v, (bool, np.bool_))))
    blank = values.isna() | values.astype(str).str.strip().eq("")
    numbers = numbers.mask(blank.astype(bool), 0)
    if numbers.isna().any():
        return numbers.astype(object).where(numbers.notna(), values)
    if np.mod(numbers, 1).eq(0).all():
        return numbers.astype("int64")
    return numbers
