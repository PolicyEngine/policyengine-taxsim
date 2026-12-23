from .utils import (
    load_variable_mappings,
    apply_statefip,
    get_calculation_state_code,
    get_ordinal,
    convert_taxsim32_dependents,
    NO_STATE,
    validate_state_number,
    NONPROP_SOURCE,
    NONPROP_VARIABLES,
    nonprop_parts,
)
from .state_output_resolver import NY_SEPARATE_PAYMENT_VARIABLES
import copy
import math
from .scorp import classify_scorp, validate_scorp_treatment

# TAXSIM-35 mstat 6: "separate (married)" -- one spouse's married-filing-
# separately return. TAXSIM requires swages and sage to be zero for it, so
# the emulator builds a single-person tax unit whose head is is_separated.
MSTAT_MARRIED_SEPARATE = 6
# TAXSIM-35 mstat 8: "Dependent taxpayer (Typically a child with income)".
MSTAT_DEPENDENT_FILER = 8


def add_additional_units(state, year, situation, taxsim_vars):
    additional_tax_units_config = load_variable_mappings()["taxsim_to_policyengine"][
        "household_situation"
    ]["additional_tax_units"]
    additional_income_units_config = load_variable_mappings()["taxsim_to_policyengine"][
        "household_situation"
    ]["additional_income_units"]

    tax_unit = situation["tax_units"]["your tax unit"]
    people_unit = situation["people"]

    # Minnesota's renter's credit requires a Certificate of Rent Paid, which
    # TAXSIM input never carries. Assume any MN renter has one. Mirrors
    # PolicyEngineRunner._build_configured_sim so both execution paths agree.
    if state.lower() == "mn" and taxsim_vars.get("rentpaid", 0) > 0:
        tax_unit["mn_renters_credit_qualifying_crp"] = {str(year): True}

    # TAXSIM's Maryland siitax is state-only, so zero PE's net county tax.
    # Mirrors PolicyEngineRunner._build_configured_sim so both execution paths
    # agree; see tests/test_md_local_tax_parity.py.
    if state.lower() == "md":
        tax_unit["md_local_income_tax_before_refundable_credits"] = {str(year): 0}

    # TAXSIM has no health coverage input, so no record buys marketplace
    # coverage: turn off PE's ACA take-up, which otherwise assigns a premium
    # tax credit to every eligible unit (it reaches Oregon's federal tax
    # liability subtraction). Mirrors PolicyEngineRunner._build_configured_sim.
    tax_unit["takes_up_aca_if_eligible"] = {str(year): False}

    # Get marital status to determine if income should be split
    mstat = taxsim_vars.get("mstat", 1)
    is_married_filing_jointly = mstat == 2

    # Income types that should be split evenly between spouses when married filing jointly
    income_types_to_split = {
        "taxable_interest_income",
        "qualified_dividend_income",
        "long_term_capital_gains",
        "partnership_s_corp_income",
        "taxable_private_pension_income",
        "short_term_capital_gains",
        "social_security_retirement_reported",
    }

    for item in additional_tax_units_config:
        for field, values in item.items():
            if not values:
                continue

            if field == "state_use_tax":
                if state.lower() in values:
                    tax_unit[f"{state}_use_tax"] = {str(year): 0}
                continue

            if field == "de_relief_rebate":
                tax_unit["de_relief_rebate"] = {str(year): 0}
                continue

            if field == "state_sales_tax":
                tax_unit["state_sales_tax"] = {str(year): 0}
                continue

            if len(values) > 1:
                matching_values = [
                    taxsim_vars.get(value, 0)
                    for value in values
                    if value in taxsim_vars
                ]
                if matching_values:
                    tax_unit[field] = {str(year): sum(matching_values)}

            elif len(values) == 1 and values[0] in taxsim_vars:
                tax_unit[field] = {str(year): taxsim_vars[values[0]]}

    for item in additional_income_units_config:
        for field, values in item.items():
            if not values:
                continue

            if field == "self_employment_income":
                # psemp (self-employment) and pbusinc (active QBI) both feed the
                # primary's self_employment_income; ssemp and sbusinc feed the
                # spouse's. Both income types are active-participation, SECA-
                # bearing, and QBID-eligible without the SSTB phaseout, so they
                # share one PolicyEngine variable (Dan Feenberg: businc is, by
                # his spec, identical to semp). Summing here — rather than
                # giving pbusinc a second field — keeps one input from
                # overwriting the other.
                primary_se = taxsim_vars.get("psemp", 0) + taxsim_vars.get("pbusinc", 0)
                if "psemp" in taxsim_vars or "pbusinc" in taxsim_vars:
                    people_unit["you"][field] = {str(year): primary_se}
                if "your partner" in people_unit and (
                    "ssemp" in taxsim_vars or "sbusinc" in taxsim_vars
                ):
                    spouse_se = taxsim_vars.get("ssemp", 0) + taxsim_vars.get(
                        "sbusinc", 0
                    )
                    people_unit["your partner"][field] = {str(year): spouse_se}

            elif field == "sstb_self_employment_income":
                if "pprofinc" in taxsim_vars:
                    people_unit["you"][field] = {
                        str(year): taxsim_vars.get("pprofinc", 0)
                    }
                if "your partner" in people_unit and "sprofinc" in taxsim_vars:
                    people_unit["your partner"][field] = {
                        str(year): taxsim_vars.get("sprofinc", 0)
                    }

            elif field in NONPROP_VARIABLES:
                # One part of signed TAXSIM nonprop (income when positive,
                # an adjustment when negative), split evenly between spouses
                # for MFJ like the other household aggregates.
                if NONPROP_SOURCE not in taxsim_vars:
                    continue
                amount = nonprop_parts(taxsim_vars[NONPROP_SOURCE], state)[field]
                if is_married_filing_jointly and "your partner" in people_unit:
                    people_unit["you"][field] = {str(year): amount / 2}
                    people_unit["your partner"][field] = {str(year): amount / 2}
                else:
                    people_unit["you"][field] = {str(year): amount}

            elif field == "unemployment_compensation":
                if "pui" in taxsim_vars:
                    people_unit["you"][field] = {str(year): taxsim_vars.get("pui", 0)}
                if "your partner" in people_unit and "sui" in taxsim_vars:
                    people_unit["your partner"][field] = {
                        str(year): taxsim_vars.get("sui", 0)
                    }

            elif len(values) > 1:
                matching_values = [
                    taxsim_vars.get(value, 0)
                    for value in values
                    if value in taxsim_vars
                ]
                if matching_values:
                    total_value = sum(matching_values)

                    # Split evenly between spouses if married filing jointly and this income type should be split
                    if (
                        is_married_filing_jointly
                        and "your partner" in people_unit
                        and field in income_types_to_split
                    ):
                        split_value = total_value / 2
                        people_unit["you"][field] = {str(year): split_value}
                        people_unit["your partner"][field] = {str(year): split_value}
                    else:
                        people_unit["you"][field] = {str(year): total_value}

            elif len(values) == 1 and values[0] in taxsim_vars:
                total_value = taxsim_vars[values[0]]

                # Split evenly between spouses if married filing jointly and this income type should be split
                if (
                    is_married_filing_jointly
                    and "your partner" in people_unit
                    and field in income_types_to_split
                ):
                    split_value = total_value / 2
                    people_unit["you"][field] = {str(year): split_value}
                    people_unit["your partner"][field] = {str(year): split_value}
                else:
                    people_unit["you"][field] = {str(year): total_value}

    # New York separate-payment programs (Additional Empire State child credit
    # payment, supplemental earned income payment, inflation refund): not on
    # Form IT-201 and excluded from TAXSIM's siitax. The batch PolicyEngineRunner
    # zeroes them on its Microsimulation; zero them here in the single-household
    # situation too so both execution paths match TAXSIM's coverage consistently
    # (taxsim #1154 / #1185). Pinning them to 0 in the situation also carries
    # into the srebate twin, which is rebuilt from this situation input.
    if state.lower() == "ny":
        for var in NY_SEPARATE_PAYMENT_VARIABLES:
            tax_unit[var] = {str(year): 0}

    return situation


def form_household_situation(year, state, taxsim_vars):
    mappings = load_variable_mappings()["taxsim_to_policyengine"]

    household_situation = copy.deepcopy(mappings["household_situation"])
    household_situation.pop("additional_tax_units", None)
    household_situation.pop("additional_income_units", None)

    depx = taxsim_vars["depx"]
    mstat = taxsim_vars["mstat"]

    if mstat == 2:  # Married filing jointly
        members = ["you", "your partner"]
    else:  # Single, separate, or dependent taxpayer
        members = ["you"]

    for i in range(1, depx + 1):
        members.append(f"your {get_ordinal(i)} dependent")

    household_situation["families"]["your family"]["members"] = members
    household_situation["households"]["your household"]["members"] = members
    household_situation["tax_units"]["your tax unit"]["members"] = members

    household_situation["spm_units"]["your household"]["members"] = members

    if depx > 0:
        household_situation["marital_units"] = {
            "your marital unit": {
                "members": ["you", "your partner"] if mstat == 2 else ["you"]
            }
        }
        for i in range(1, depx + 1):
            dep_name = f"your {get_ordinal(i)} dependent"
            household_situation["marital_units"][f"{dep_name}'s marital unit"] = {
                "members": [dep_name],
                "marital_unit_id": {str(year): i},
            }
    else:
        household_situation["marital_units"]["your marital unit"]["members"] = (
            ["you", "your partner"] if mstat == 2 else ["you"]
        )

    household_situation["households"]["your household"]["state_name"][str(year)] = state

    people = household_situation["people"]

    people["you"] = {
        "age": {str(year): int(taxsim_vars.get("page") or 40)},
        "employment_income": {str(year): float(taxsim_vars.get("pwages", 0))},
        "is_tax_unit_head": {str(year): True},
    }

    if mstat == MSTAT_MARRIED_SEPARATE:
        # PE-US derives filing_status SEPARATE from a separated head with no
        # spouse in the unit (HEAD_OF_HOUSEHOLD instead when a qualifying
        # child lets IRC 7703(b) treat them as unmarried). TAXSIM taxes the
        # return as a spouse who did not live apart all year, so Social
        # Security uses the zero base amount of IRC 86(c)(1)(C), which PE-US
        # applies only when cohabitating_spouses is set. Mirrors the
        # Microsimulation path in PolicyEngineRunner.
        people["you"]["is_separated"] = {str(year): True}
        household_situation["tax_units"]["your tax unit"]["cohabitating_spouses"] = {
            str(year): True
        }

    if mstat == MSTAT_DEPENDENT_FILER:
        # Dependent taxpayer: PolicyEngine's dependent standard deduction
        # keys off this flag; the EITC (IRC § 32(c)(1)(A)(ii)(III)) and the
        # 2021 recovery rebate (IRC § 6428B(c)(2)) do not, so deny them here
        # as PolicyEngineRunner._apply_dependent_filer_rules does.
        people["you"]["claimed_as_dependent_on_another_return"] = {str(year): True}
        household_situation["tax_units"]["your tax unit"]["eitc_eligible"] = {
            str(year): False
        }
        household_situation["tax_units"]["your tax unit"]["rrc_arpa"] = {str(year): 0}

    if mstat == 2:
        people["your partner"] = {
            "age": {str(year): int(taxsim_vars.get("sage") or 40)},
            "employment_income": {str(year): float(taxsim_vars.get("swages", 0))},
            "is_tax_unit_spouse": {str(year): True},
        }

    for i in range(1, depx + 1):
        dep_name = f"your {get_ordinal(i)} dependent"
        people[dep_name] = {
            "age": {
                str(year): (
                    int(taxsim_vars.get(f"age{i}", 10))
                    if taxsim_vars.get(f"age{i}") is not None
                    else 10
                )
            },
            "employment_income": {str(year): 0},
            "is_tax_unit_dependent": {str(year): True},
            "is_tax_unit_spouse": {str(year): False},
            "is_tax_unit_head": {str(year): False},
        }

    household_situation = add_additional_units(
        state.lower(), year, household_situation, taxsim_vars
    )

    # TAXSIM runs a state-0 record with no state return, so it deducts no
    # state or local income or sales tax federally. PolicyEngine simulates
    # state 0 in Texas, so pin that deduction to zero rather than take Texas's
    # sales-tax deduction (property tax still flows through
    # real_estate_taxes). Being part of the situation, the pin carries into
    # the srebate twin and the marginal-rate perturbation.
    if validate_state_number(taxsim_vars.get("state")) == NO_STATE:
        household_situation["tax_units"]["your tax unit"][
            "state_and_local_sales_or_income_tax"
        ] = {str(year): 0}

    # Explicitly set SSI to 0 for all people to prevent PolicyEngine from imputing SSI benefits
    # TAXSIM does not model SSI, so we need to ensure it's not automatically calculated
    for person_name in household_situation["people"]:
        household_situation["people"][person_name]["ssi"] = {str(year): 0}

    # Explicitly set person-level benefit programs to 0 to prevent PolicyEngine from imputing these benefits
    # TAXSIM does not model these programs, so we need to ensure they're not automatically calculated
    for person_name in household_situation["people"]:
        household_situation["people"][person_name]["head_start"] = {str(year): 0}
        household_situation["people"][person_name]["early_head_start"] = {str(year): 0}
        household_situation["people"][person_name][
            "commodity_supplemental_food_program"
        ] = {str(year): 0}

    # Explicitly set imputed medical expenses to 0 for all people. TAXSIM has no
    # medical-expense input, so PE's imputed Medicare Part B premiums would
    # otherwise flow through the federal itemized medical deduction into state
    # medical exemptions/deductions (e.g. MA Schedule Y, OK Schedule 511-D, OH),
    # understating state tax relative to TAXSIM/TaxAct.
    for person_name in household_situation["people"]:
        household_situation["people"][person_name][
            "medical_expense_health_insurance_premiums"
        ] = {str(year): 0}

    # TAXSIM input has no student status, and the emulator does not default
    # anyone to being a student (taxsim #532). PE-US imputes is_in_k12_school
    # for ages 5 to 17, which made a spouse that age a full-time student with
    # the IRC 21(d)(2) deemed earned income for the CDCC, which TAXSIM-35 does
    # not give. Mirrors the Microsimulation path in PolicyEngineRunner.
    for person_name in household_situation["people"]:
        household_situation["people"][person_name]["is_full_time_student"] = {
            str(year): False
        }

    # QBID gate on rental_income (TAXSIM `otherprop`): TAXSIM only triggers
    # § 199A QBID via active business income (`pbusinc`) and never treats
    # `otherprop` (Schedule E passive rents/royalties) as qualified. PE-US's
    # `rental_income_would_be_qualified` defaults to True; force it False when
    # `otherprop` is nonzero so `generate_household` and `export_household`
    # match PolicyEngineRunner (#961) and TAXSIM (#1578).
    otherprop_raw = taxsim_vars.get("otherprop", 0)
    try:
        otherprop_val = float(otherprop_raw) if otherprop_raw not in (None, "") else 0.0
    except (TypeError, ValueError):
        otherprop_val = 0.0
    if not math.isnan(otherprop_val) and otherprop_val != 0:
        for person_name in household_situation["people"]:
            household_situation["people"][person_name][
                "rental_income_would_be_qualified"
            ] = {str(year): False}

    # Explicitly set SNAP to 0 for all SPM units to prevent PolicyEngine from imputing SNAP benefits
    # TAXSIM does not model SNAP, so we need to ensure it's not automatically calculated
    for spm_unit_name in household_situation["spm_units"]:
        household_situation["spm_units"][spm_unit_name]["snap"] = {str(year): 0}

    # Explicitly set TANF to 0 for all SPM units to prevent PolicyEngine from imputing TANF benefits
    # TAXSIM does not model TANF, so we need to ensure it's not automatically calculated
    for spm_unit_name in household_situation["spm_units"]:
        household_situation["spm_units"][spm_unit_name]["tanf"] = {str(year): 0}

    # Explicitly set free_school_meals to 0 for all SPM units to prevent PolicyEngine from imputing free school meal benefits
    # TAXSIM does not model free school meals, so we need to ensure it's not automatically calculated
    for spm_unit_name in household_situation["spm_units"]:
        household_situation["spm_units"][spm_unit_name]["free_school_meals"] = {
            str(year): 0
        }

    # Explicitly set reduced_price_school_meals to 0 for all SPM units to prevent PolicyEngine from imputing reduced price school meal benefits
    # TAXSIM does not model reduced price school meals, so we need to ensure it's not automatically calculated
    for spm_unit_name in household_situation["spm_units"]:
        household_situation["spm_units"][spm_unit_name][
            "reduced_price_school_meals"
        ] = {str(year): 0}

    return household_situation


def set_taxsim_defaults(taxsim_vars: dict, year: int = 2021) -> dict:
    """
    Set default values for TAXSIM variables if they don't exist or are falsy.

    Args:
        taxsim_vars (dict): Dictionary containing TAXSIM input variables
        year (int): Default year to use if not specified in taxsim_vars

    Returns:
        dict: Updated dictionary with default values set where needed

    Default values:
        - state: 0 (no state tax; invalid state codes raise ValueError)
        - depx: 0 (Number of dependents)
        - mstat: 1 (Marital status)
        - taxsimid: 0 (TAXSIM ID)
        - idtl: 0 (output flag)
        - year: 2021 (Tax year, can be overridden)
        - page: 40 (Primary taxpayer age)
        - sage: 40 (Age of secondary taxpayer)
    """
    DEFAULTS = {
        "depx": 0,  # Number of dependents
        "mstat": 1,  # Marital status
        "taxsimid": 0,  # TAXSIM ID
        "idtl": 0,  # output flag
        "year": year,  # Tax year
        "page": 40,  # Primary taxpayer age
        "sage": 40,  # Age of secondary taxpayer
    }

    for key, default_value in DEFAULTS.items():
        taxsim_vars[key] = int(taxsim_vars.get(key, default_value) or default_value)
    taxsim_vars["state"] = validate_state_number(taxsim_vars.get("state"))

    return taxsim_vars


def get_taxsim_defaults(year: int = 2021) -> dict:
    """
    Get a dictionary of all TAXSIM default values.

    Args:
        year (int): Tax year for defaults

    Returns:
        dict: Dictionary containing all default TAXSIM values
    """
    return {
        "taxsimid": 0,
        "year": year,
        "state": NO_STATE,  # No state tax, as when TAXSIM gets no state column
        "mstat": 1,  # Single
        "depx": 0,  # Number of dependents
        "idtl": 0,  # Output flag
        "page": 40,  # Primary age
        "sage": 40,  # Age of secondary taxpayer
    }


def generate_household(taxsim_vars, scorp_treatment=None):
    """
    Convert TAXSIM input variables to a PolicyEngine situation.

    Args:
        taxsim_vars (dict): Dictionary of TAXSIM input variables

    Returns:
        dict: PolicyEngine situation dictionary
    """

    scorp_treatment = validate_scorp_treatment(scorp_treatment)
    year = str(
        int(float(taxsim_vars.get("year", 2021)))
    )  # Ensure year is an integer string, handling decimals

    taxsim_vars = apply_statefip(taxsim_vars)

    # Convert TAXSIM32 dependent format if present
    taxsim_vars = convert_taxsim32_dependents(taxsim_vars)

    taxsim_vars = set_taxsim_defaults(taxsim_vars, int(year))

    state = get_calculation_state_code(taxsim_vars["state"])

    situation = form_household_situation(year, state, taxsim_vars)

    return classify_scorp(situation, scorp_treatment)
