from __future__ import annotations

import numpy as np

OUTPUT_ADAPTER_BASE_VARIABLES = {
    "taxsim_v32_state_agi": "state_agi",
    "taxsim_v38_cdcc": "state_cdcc",
    "taxsim_v39_eitc": "state_eitc",
    "taxsim_sctc": "state_ctc",
}
DIRECT_STATE_MAPPING_ADAPTERS = {
    "taxsim_staxbc",
    "taxsim_v36_taxable_income",
    "taxsim_v37_property_tax_credit",
}
# PE-US state rebate variables that TAXSIM reports in `srebate` (included in
# siitax) in a different year than PE, which books them inside
# state_income_tax. Mostly tax_unit level; mt_income_tax_rebate is
# person-level. The emulator's srebate is computed as a difference —
# state_income_tax with these zeroed minus actual state_income_tax — so it
# equals exactly the amount PE netted into siitax (wiring, non-refundable
# caps, and floors are handled automatically), and v40 is summed with these
# zeroed. The list is one-time rebates plus Oregon's kicker, which recurs
# only when revenue exceeds forecast: PE credits it on the return year, while
# taxsimtest builds since cd2026081819 with option 27 or 30 set to 1 report
# it in `srebate` for the base year (e.g. 2024; taxsim #1241). Builds that do
# not model it (such as TAXSIM-35 2025Aug23) report no kicker, which the
# rebate-neutral comparison also matches. Recurring annual rebates (e.g.
# nm_low_income_comprehensive_tax_rebate, nm_property_tax_rebate,
# pa_property_tax_or_rent_rebate, mt_property_tax_rebate) are excluded.
# See taxsim #1068 / convention #716.
ONE_TIME_REBATE_VARIABLES = (
    "az_families_tax_rebate",
    "co_tabor_cash_back",
    "ct_child_tax_rebate",
    "de_relief_rebate",
    "ga_surplus_tax_rebate",
    "hi_act_115_rebate",
    "id_2022_rebate",
    "id_special_season_rebate",
    "il_income_tax_rebate",
    "il_property_tax_rebate",
    "in_automatic_refund_rebate",
    "ma_taxpayer_refund_rebate",
    "me_affordability_payment",
    "me_relief_rebate",
    "mt_income_tax_rebate",
    "nm_2021_income_rebate",
    "nm_additional_2021_income_rebate",
    "nm_supplemental_2021_income_rebate",
    # New York inflation refund: TAXSIM computes it for 2023 only and passes
    # it through rebatef(rebate,law,2023,2025). With option 27 = 1 (set by
    # option 30) it is booked to 2023 in siitax and srebate; without it
    # TAXSIM reports no refund in any year. PE-US books it to 2023.
    "ny_inflation_refund_credit",
    "or_kicker",
    "ri_child_tax_rebate",
    "sc_2022_rebate",
    "va_rebate",
)
# New York payments PE books to the return year but that are not lines on Form
# IT-201: the Additional Empire State child credit payment and the supplemental
# earned income payment (both separate checks, tax.ny.gov/pit/child-earned-
# payments). TAXSIM's siitax excludes both. (The 2023 inflation refund, also a
# separate check, is in ONE_TIME_REBATE_VARIABLES instead: TAXSIM includes it
# in siitax and srebate for 2023 when option 30 is set.) They are forced to zero in
# BOTH emulator execution paths so the exclusion is consistent: the batch
# PolicyEngineRunner zeroes them on its Microsimulation, and the single-household
# path zeroes them in the situation (input_mapper) — see taxsim #1154 / #1185.
NY_SEPARATE_PAYMENT_VARIABLES = (
    "ny_additional_ctc",
    "ny_supplemental_eitc",
)
OUTPUT_ADAPTER_OVERRIDES = {
    # MT: state_agi reads `gov.states.household.state_agis` which lists
    # `mt_agi_indiv` (Person, defined only for MFS-on-same-return). For all
    # other MT filing statuses that returns 0; use the tax-unit-level
    # `mt_agi_joint` instead (PE-US naming, but applies to joint, single, HoH).
    "taxsim_v32_state_agi": {"MT": ["mt_agi_joint"]},
    "taxsim_v38_cdcc": {"OK": ["adapter:ok_child_care_credit_component"]},
    # MN: TAXSIM (every taxsimtest build since cd2026081819) reports the whole
    # Child and Working Family Credit in v39 and nothing in sctc; before 2023
    # Minnesota had only the Working Family Credit.
    "taxsim_v39_eitc": {"MN": ["adapter:mn_working_family_credit_component"]},
    "taxsim_sctc": {
        "MN": [],
        "OK": ["adapter:ok_child_tax_credit_component"],
    },
}
COMPONENT_ADAPTERS = {
    "adapter:mn_renters_credit_component",
    "adapter:mn_working_family_credit_component",
    "adapter:mt_income_tax_before_non_refundable_credits",
    "adapter:ok_child_care_credit_component",
    "adapter:ok_child_tax_credit_component",
}
OUTPUT_ADAPTERS = set(OUTPUT_ADAPTER_BASE_VARIABLES) | DIRECT_STATE_MAPPING_ADAPTERS
MISSING_VARIABLE_MESSAGES = ("does not exist", "was not found")


def get_state_specific_variable_name(variable: str, state_code: str) -> str:
    if not variable.startswith("state_"):
        return variable

    return variable.replace("state_", f"{state_code.lower()}_", 1)


def has_state_variable_mapping(mapping: dict) -> bool:
    return bool(mapping.get("state_variables"))


def get_state_mapped_variables(mapping: dict, state_code: str) -> list[str]:
    state_variables = mapping.get("state_variables", {})
    mapped = state_variables.get(state_code.upper())
    return _normalize_mapping_value(mapped)


def is_output_adapter(variable: str) -> bool:
    return variable in OUTPUT_ADAPTERS


def calculate_output_adapter(
    mapping: dict,
    state_codes,
    calculate,
    parameter_values,
) -> np.ndarray:
    adapter_name = mapping.get("variable")
    normalized_state_codes = _normalize_state_codes(state_codes)

    if adapter_name in DIRECT_STATE_MAPPING_ADAPTERS:
        return calculate_state_mapped_output(
            mapping,
            normalized_state_codes,
            calculate,
            parameter_values,
        )

    if adapter_name not in OUTPUT_ADAPTER_BASE_VARIABLES:
        raise KeyError(f"Unsupported TAXSIM output adapter: {adapter_name}")

    base_variable = OUTPUT_ADAPTER_BASE_VARIABLES[adapter_name]
    result = _try_calculate_variable(
        base_variable,
        normalized_state_codes,
        calculate,
    )
    if result is None:
        return calculate_state_mapped_output(
            mapping,
            normalized_state_codes,
            calculate,
            parameter_values,
        )

    result = result.copy()
    for state_code, override_variables in OUTPUT_ADAPTER_OVERRIDES.get(
        adapter_name, {}
    ).items():
        state_mask = normalized_state_codes == state_code
        if not state_mask.any():
            continue

        override_value = np.zeros(len(normalized_state_codes), dtype=float)
        for variable in override_variables:
            override_value += calculate_named_output(
                variable,
                normalized_state_codes,
                calculate,
                parameter_values,
            )

        result[state_mask] = override_value[state_mask]

    return result


def calculate_state_mapped_output(
    mapping: dict,
    state_codes,
    calculate,
    parameter_values,
) -> np.ndarray:
    normalized_state_codes = _normalize_state_codes(state_codes)
    result = np.zeros(len(normalized_state_codes), dtype=float)
    cache = {}

    for state_code, mapped in mapping.get("state_variables", {}).items():
        variables = _normalize_mapping_value(mapped)
        if not variables:
            continue

        state_mask = normalized_state_codes == state_code.upper()
        if not state_mask.any():
            continue

        state_value = np.zeros(len(normalized_state_codes), dtype=float)
        for variable in variables:
            if variable not in cache:
                cache[variable] = calculate_named_output(
                    variable,
                    normalized_state_codes,
                    calculate,
                    parameter_values,
                )
            state_value += cache[variable]

        result[state_mask] = state_value[state_mask]

    return result


def calculate_named_output(
    variable: str,
    state_codes,
    calculate,
    parameter_values,
) -> np.ndarray:
    normalized_state_codes = _normalize_state_codes(state_codes)

    if variable in COMPONENT_ADAPTERS:
        return _calculate_component_adapter(
            variable,
            normalized_state_codes,
            calculate,
            parameter_values,
        )

    result = _try_calculate_variable(
        variable,
        normalized_state_codes,
        calculate,
    )
    if result is None:
        return np.zeros(len(normalized_state_codes), dtype=float)

    return result


def _calculate_component_adapter(
    variable: str,
    state_codes: np.ndarray,
    calculate,
    parameter_values,
) -> np.ndarray:
    if variable in {
        "adapter:ok_child_care_credit_component",
        "adapter:ok_child_tax_credit_component",
    }:
        child_care_credit, child_tax_credit = _calculate_ok_child_credit_components(
            state_codes,
            calculate,
            parameter_values,
        )
        if variable == "adapter:ok_child_care_credit_component":
            return child_care_credit
        return child_tax_credit

    if variable == "adapter:mt_income_tax_before_non_refundable_credits":
        # PE-US has no unit-level MT "before non-refundable credits"
        # variable — only _indiv (Person, MFS-on-same-return recombination)
        # and _joint (TaxUnit). PE's mt_income_tax_before_refundable_credits
        # _unit picks min(indiv, joint) AFTER non-refundable credits, which
        # nets the 2021 income tax rebate and made MT `staxbc` print 0.00
        # (taxsim #1122). Report the before-credit tax of the filing mode PE
        # actually chose: argmin of the after-credit amounts when
        # MFS-on-same-return is allowed, joint otherwise.
        joint_before = calculate_named_output(
            "mt_income_tax_before_non_refundable_credits_joint",
            state_codes,
            calculate,
            parameter_values,
        )
        mfs_on_same_return_allowed = parameter_values.gov.states.mt.tax.income.married_filing_separately_on_same_return_allowed
        if not mfs_on_same_return_allowed:
            return joint_before
        indiv_before = calculate_named_output(
            "mt_income_tax_before_non_refundable_credits_indiv",
            state_codes,
            calculate,
            parameter_values,
        )
        indiv_after = calculate_named_output(
            "mt_income_tax_before_refundable_credits_indiv",
            state_codes,
            calculate,
            parameter_values,
        )
        joint_after = calculate_named_output(
            "mt_income_tax_before_refundable_credits_joint",
            state_codes,
            calculate,
            parameter_values,
        )
        return np.where(indiv_after < joint_after, indiv_before, joint_before)

    if variable in {
        "adapter:mn_renters_credit_component",
        "adapter:mn_working_family_credit_component",
    }:
        # PE-US computes these credits in years they did not exist (its
        # parameters are backdated), so report only the ones on Minnesota's
        # refundable credit list for the year: the Working Family Credit
        # (mn_wfc) before 2023, the combined Child and Working Family Credit
        # from 2023, and the renter's credit from 2024 (Schedule M1REF).
        refundable = parameter_values.gov.states.mn.tax.income.credits.refundable
        if variable == "adapter:mn_renters_credit_component":
            source = "mn_renters_credit" if "mn_renters_credit" in refundable else None
        elif "mn_child_and_working_families_credits" in refundable:
            source = "mn_child_and_working_families_credits"
        else:
            source = "mn_wfc"
        if source is None:
            return np.zeros(len(state_codes), dtype=float)
        return calculate_named_output(source, state_codes, calculate, parameter_values)

    raise KeyError(f"Unsupported component adapter: {variable}")


def _calculate_ok_child_credit_components(
    state_codes: np.ndarray,
    calculate,
    parameter_values,
) -> tuple[np.ndarray, np.ndarray]:
    ok_parameters = parameter_values.gov.states.ok.tax.income.credits.child
    adjusted_gross_income = calculate_named_output(
        "adjusted_gross_income",
        state_codes,
        calculate,
        parameter_values,
    )
    ok_agi = calculate_named_output(
        "ok_agi",
        state_codes,
        calculate,
        parameter_values,
    )
    cdcc_potential = calculate_named_output(
        "cdcc_potential",
        state_codes,
        calculate,
        parameter_values,
    )
    ctc_value = calculate_named_output(
        "ctc_value",
        state_codes,
        calculate,
        parameter_values,
    )

    agi_ratio = np.divide(
        ok_agi,
        adjusted_gross_income,
        out=np.zeros(len(state_codes), dtype=float),
        where=adjusted_gross_income != 0,
    )
    prorate = np.clip(agi_ratio, 0, 1)
    agi_eligible = adjusted_gross_income <= ok_parameters.agi_limit

    child_care_credit = (
        agi_eligible * prorate * cdcc_potential * ok_parameters.cdcc_fraction
    )
    child_tax_credit = agi_eligible * prorate * ctc_value * ok_parameters.ctc_fraction

    return (
        np.where(child_care_credit >= child_tax_credit, child_care_credit, 0),
        np.where(child_tax_credit > child_care_credit, child_tax_credit, 0),
    )


def _normalize_mapping_value(mapped) -> list[str]:
    if mapped is None:
        return []

    if isinstance(mapped, str):
        return [mapped]

    return [variable for variable in mapped if variable]


def _normalize_state_codes(state_codes) -> np.ndarray:
    if isinstance(state_codes, str):
        return np.array([state_codes.upper()])

    return np.asarray(state_codes, dtype=str)


def _try_calculate_variable(
    variable: str,
    state_codes: np.ndarray,
    calculate,
) -> np.ndarray | None:
    if not variable:
        return None

    try:
        value = calculate(variable)
    except Exception as error:
        if _is_missing_variable_error(error):
            return None
        raise

    array = np.asarray(value, dtype=float)
    if array.ndim == 0:
        return np.full(len(state_codes), float(array), dtype=float)

    expected_len = len(state_codes)
    if len(array) > expected_len:
        # Person-level variable: sum to tax-unit level.
        # Each household is processed with a single tax unit,
        # so all person values belong to that one unit.
        return np.array([float(array.sum())])

    return array.astype(float, copy=False)


def _is_missing_variable_error(error: Exception) -> bool:
    return any(message in str(error) for message in MISSING_VARIABLE_MESSAGES)
