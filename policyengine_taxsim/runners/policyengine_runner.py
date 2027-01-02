import contextlib
import gc
import sys

import pandas as pd
import numpy as np
import tempfile
from pathlib import Path
from typing import Dict, Any
from tqdm import tqdm
from .base_runner import BaseTaxRunner, DEFAULT_CHUNK_SIZE

# Import core functions needed for microsimulation
from policyengine_taxsim.core.utils import (
    load_variable_mappings,
    NONPROP_SOURCE,
    NONPROP_VARIABLES,
    get_calculation_fips,
    get_calculation_state_code,
    nonprop_parts,
    to_roundedup_number,
    convert_taxsim32_dependents,
    DEP6_AGE,
    DEPENDENT_AGE_COLUMNS,
    TAXSIM32_COUNT_COLUMNS,
    validate_state_number,
    NO_STATE,
)
from policyengine_taxsim.core.output_dtypes import (
    IDENTIFIER_COLUMNS,
    identifiers_as_integers,
    round_float64,
)
from policyengine_taxsim.core.state_output_resolver import (
    NY_SEPARATE_PAYMENT_VARIABLES,
    ONE_TIME_REBATE_VARIABLES,
    calculate_output_adapter,
    calculate_state_mapped_output,
    get_state_specific_variable_name,
    has_state_variable_mapping,
    is_output_adapter,
)
from policyengine_taxsim.core.input_mapper import (
    MSTAT_DEPENDENT_FILER,
    MSTAT_MARRIED_SEPARATE,
    set_taxsim_defaults,
    get_taxsim_defaults,
)

from policyengine_us import Microsimulation

try:
    from policyengine_us.tools import pinned_tbs as _pinned_tbs
except ImportError:  # policyengine-us releases without the pinned-policy cache
    _pinned_tbs = None
from ..core.scorp import validate_scorp_treatment
from ..core.scorp_reform import scorp_tax_benefit_system
from policyengine_core.data import Dataset

# PolicyEngine-US routes each variable calculation through several wrapper
# calls, so one record's computation can reach about 950 Python frames
# (policyengine-us 2.181, a 2025 record with idtl=2 in a chunked run). That is
# just under Python's default limit of 1,000, so a caller with a deeper stack
# (pytest, Jupyter, R through reticulate) gets a RecursionError. run() raises
# the limit to at least this value and restores it afterwards.
MIN_RECURSION_LIMIT = 3000


@contextlib.contextmanager
def _recursion_limit_at_least(limit):
    previous = sys.getrecursionlimit()
    sys.setrecursionlimit(max(previous, limit))
    try:
        yield
    finally:
        sys.setrecursionlimit(previous)


# Means-tested transfers that PE imputes but TAXSIM has no input column for.
# They must be forced to 0 (via set_input, after the sim is built — the
# dataset-level zeroing of these formula-based variables is silently
# recomputed by the Microsimulation) so PE's imputed benefits do not leak
# into state calculations that count cash public assistance as income
# (e.g. the MA Senior Circuit Breaker; taxsim #1031). Includes the federal
# programs and every state SSI supplement PE models.
_ZERO_IMPUTED_TRANSFERS = frozenset(
    {
        "ssi",
        "snap",
        "tanf",
        "wic",
        "ma_state_supplement",
        "ca_state_supplement",
        "co_state_supplement",
        "nm_ssi_state_supplement",
        "sc_ssi_state_supplement",
        "tx_ssi_state_supplement",
    }
)

# Federal Schedule A deduction for state and local income or sales tax
# (property tax is separate, in real_estate_taxes). Zeroed for state-0
# records, which TAXSIM runs with no state return (see
# PolicyEngineRunner._run_chunk), and for every record under --disable-salt.
_SALT_VARIABLE = "state_and_local_sales_or_income_tax"


def _pin_input(sim, variable_name, value, period):
    """Hold ``variable_name`` at ``value`` as an input on ``sim``.

    ``sim.set_input`` alone does not survive a branch for an override applied
    after the Microsimulation is built. policyengine-core computes
    ``Simulation.input_variables`` once, in ``__init__``, from the dataset's
    known periods, so a later ``set_input`` leaves the variable off that
    list. Branches that clear every array not in ``input_variables`` before
    re-running (``_wage_perturbation_branch`` here, core's
    ``Simulation.derivative``, PE-US's ``marginal_tax_rate`` formulas) would
    then delete the override from the branch, so the variable reverted to its
    formula or default. That is how MD srate picked up the county tax this
    runner zeroes: 2253.01 instead of 4.75 on $80k single (2024).
    Registering the name keeps the override in every such branch.
    """
    sim.set_input(variable_name=variable_name, value=value, period=period)
    if variable_name not in sim.input_variables:
        # Rebind rather than append: an existing branch shares the list.
        sim.input_variables = [*sim.input_variables, variable_name]


class TaxsimMicrosimDataset(Dataset):
    """Custom dataset for TAXSIM data using PolicyEngine Microsimulation."""

    name = "taxsim_microsim_dataset"
    label = "TAXSIM Microsimulation Dataset"
    data_format = Dataset.TIME_PERIOD_ARRAYS

    def __init__(self, input_df: pd.DataFrame):
        # The dataset uses positional entity IDs. The runner echoes record IDs.
        self.input_df = input_df.drop(columns="taxsimid", errors="ignore")
        self.tmp_file = tempfile.NamedTemporaryFile(suffix=".h5", delete=False)
        self.file_path = Path(self.tmp_file.name)
        super().__init__()

    def _extract_policyengine_variables_from_mappings(self) -> set:
        """
        Extract all PolicyEngine variables from the variable mappings.

        Returns:
            set: Set of all PolicyEngine variable names found in mappings
        """
        pe_variables = set()

        # Get variable mappings
        mappings = load_variable_mappings()

        # Extract from policyengine_to_taxsim mappings
        pe_to_taxsim = mappings.get("policyengine_to_taxsim", {})
        for taxsim_var, mapping in pe_to_taxsim.items():
            if isinstance(mapping, dict):
                if has_state_variable_mapping(mapping):
                    continue

                # Single variable mapping
                pe_var = mapping.get("variable")
                if pe_var and pe_var not in [
                    "taxsimid",
                    "get_year",
                    "get_state_code",
                    "na_pe",
                ]:
                    pe_variables.add(pe_var)

                # Multiple variables mapping
                variables = mapping.get("variables", [])
                for var in variables:
                    if (
                        var and "state" not in var
                    ):  # Skip state-specific variables for now
                        pe_variables.add(var)

        # Extract from taxsim_to_policyengine additional units
        taxsim_to_pe = mappings.get("taxsim_to_policyengine", {})
        household_situation = taxsim_to_pe.get("household_situation", {})

        # Additional income units (person-level variables)
        additional_income_units = household_situation.get("additional_income_units", [])
        for item in additional_income_units:
            if isinstance(item, dict):
                for field, values in item.items():
                    pe_variables.add(field)

        # Additional tax units (tax-unit-level variables)
        additional_tax_units = household_situation.get("additional_tax_units", [])
        for item in additional_tax_units:
            if isinstance(item, dict):
                for field, values in item.items():
                    if field not in ["state_use_tax"]:  # Skip state-specific variables
                        pe_variables.add(field)

        return pe_variables

    def _initialize_dataset_structure(self) -> dict:
        """
        Initialize the dataset structure with all required PolicyEngine variables.
        Uses variable mappings to automatically discover PolicyEngine variables.

        Returns:
            dict: Dictionary with all required variables initialized as empty dicts
        """
        # Extract PolicyEngine variables from mappings
        pe_variables = self._extract_policyengine_variables_from_mappings()

        # Define required entity structure variables (these are always needed)
        entity_variables = {
            "person_id",
            "person_household_id",
            "person_tax_unit_id",
            "person_family_id",
            "person_spm_unit_id",
            "person_marital_unit_id",
            "person_weight",
            "age",
            "household_id",
            "household_weight",
            "state_fips",
            "tax_unit_id",
            "tax_unit_weight",
            "family_id",
            "family_weight",
            "spm_unit_id",
            "spm_unit_weight",
            "marital_unit_id",
            "marital_unit_weight",
        }

        # Essential person-level variables that might not be in mappings
        essential_person_variables = {
            "employment_income",  # Core income variable used directly
            "charitable_cash_donations",  # Used in dataset creation
            "is_tax_unit_head",  # Tax unit role - must be explicit to avoid misclassification
            "is_tax_unit_spouse",  # Tax unit role - must be explicit to avoid misclassification
            "is_tax_unit_dependent",  # Tax unit role - must be explicit to avoid misclassification
            "is_separated",  # Set for TAXSIM mstat 6 (married filing separately) primaries
            "claimed_as_dependent_on_another_return",  # TAXSIM mstat 8 filer
        }

        # Essential tax-unit-level variables that might not be in mappings
        essential_tax_unit_variables = {
            "cohabitating_spouses",  # Set for TAXSIM mstat 6 (married filing separately)
        }

        # Variables that can cause circular dependencies
        problematic_variables = {
            "co_child_care_subsidies",
            "il_use_tax",
            "pa_use_tax",
            "ca_use_tax",
            "nc_use_tax",
            "ok_use_tax",
            "id_grocery_credit_qualified_months",
            "ak_energy_relief",
            "ak_permanent_fund_dividend",
            "ssi",  # SSI should be 0 to match TAXSIM (which doesn't model SSI)
            "wic",  # WIC should be 0 to match TAXSIM (which doesn't model WIC)
            "snap",  # SNAP should be 0 to match TAXSIM (which doesn't model SNAP)
            "tanf",  # TANF should be 0 to match TAXSIM (which doesn't model TANF)
            "free_school_meals",  # Free school meals should be 0 to match TAXSIM (which doesn't model free school meals)
            "reduced_price_school_meals",  # Reduced price school meals should be 0 to match TAXSIM (which doesn't model reduced price school meals)
            "head_start",  # Head Start should be 0 to match TAXSIM (which doesn't model Head Start)
            "early_head_start",  # Early Head Start should be 0 to match TAXSIM (which doesn't model Early Head Start)
            "commodity_supplemental_food_program",  # Commodity supplemental food program should be 0 to match TAXSIM (which doesn't model this program)
            "medical_expense_health_insurance_premiums",  # TAXSIM has no medical-expense input; zero PE's imputed Medicare Part B premiums so they don't flow into state medical exemptions/deductions via the federal itemized medical deduction
            "ma_covid_19_essential_employee_premium_pay_program",  # MA premium pay (Ch. 102, Acts of 2021) is $500/worker mailed by check in 2022, not a Form 1 line; PE models it as a 2021 refundable credit, which lands in siitax and shrinks the 62F rebate base
        }

        # Combine all variables
        all_variables = (
            pe_variables
            | entity_variables
            | essential_person_variables
            | essential_tax_unit_variables
            | problematic_variables
        )

        # Initialize all variables as empty dictionaries
        data = {}
        for var in all_variables:
            data[var] = {}

        return data

    # Household aggregate inputs allocated evenly between spouses for MFJ.
    _SPLITTABLE_VARIABLES = frozenset(
        {
            "taxable_interest_income",
            "qualified_dividend_income",
            "long_term_capital_gains",
            "partnership_s_corp_income",
            "short_term_capital_gains",
        }
    )

    # Pension and Social Security income are split 50/50 between spouses when
    # both are on the same side of the relevant state's exclusion-eligibility
    # age (both qualify OR both do not); in mixed-age households straddling
    # that age the income stays with the older spouse so the age-based state
    # exclusion reaches the qualifying filer.
    #
    # A single global threshold cannot match every state: CO's pension
    # subtraction qualifies at 55 but GA at 62, MD at 65, etc.
    # _PENSION_SPLIT_AGE_BY_STATE holds the age at/above which a filer
    # qualifies for a state's *pension/retirement* exclusion where it differs
    # from the default. States absent from the table use the default (55).
    # The override applies to the pension field ONLY — Social Security is
    # governed by separate state rules (often a full exemption regardless of
    # age, e.g. GA), so gssi always uses the default age; routing it on the
    # higher pension age over-allocates SS to the older spouse and diverges
    # from TAXSIM (eCPS record #27269: GA 68/60, SS over-excluded at a 62 gate).
    _AGE_GATED_FIELDS = frozenset(
        {"taxable_private_pension_income", "social_security_retirement_reported"}
    )
    _DEFAULT_PENSION_SPLIT_AGE = 55
    _PENSION_SPLIT_AGE_BY_STATE = {
        # O.C.G.A. §48-7-27: $0 exclusion under 62, $35k at 62-64, $65k at
        # 65+. A 65/61 couple must route the pension to the 65-year-old or
        # the 61-year-old's half is stranded (taxsim #1027).
        "GA": 62,
        # KRS §141.019: Kentucky exempts up to $31,110 of retirement income
        # per person with no age requirement (Schedule P). TAXSIM's kytax caps
        # the combined pension at $31,110*nret, which equals a 50/50 split with
        # the per-person cap — so KY must split 50/50 at every age rather than
        # route to the older spouse (taxsim #1026). Age 0 = always same-side.
        "KY": 0,
        # Montana 2021-2023 taxes a joint return as two separate returns on
        # one form (Columns A and B). TAXSIM's mttax gives each spouse their
        # own wages and business income and splits all other income,
        # pensions included, 50/50 between the columns at every age
        # (27mt.for: agih = yh+un/2d0, agiw = yw+un/2d0), so MT splits
        # pensions 50/50 at every age (census record 41313, ages 51/56).
        # This does not depend on the partial pension exemption: PE-US does
        # not model it, and mttax computes it for the household before the
        # column split. From 2024 Montana taxes joint returns jointly, so
        # the split no longer matters.
        "MT": 0,
    }
    # TAXSIM source column for pension income (the per-state age applies here
    # only; gssi and any other age-gated field use the default).
    _PENSION_SOURCE_FIELD = "pensions"

    @classmethod
    def _split_age_for_field(cls, row, source_field):
        """Age at/above which a filer qualifies, for allocating ``source_field``
        (the TAXSIM column name). Per-state pension-exclusion age for the
        pension column; the default elderly-eligibility age (55) otherwise."""
        if source_field != cls._PENSION_SOURCE_FIELD:
            return cls._DEFAULT_PENSION_SPLIT_AGE
        try:
            state = get_calculation_state_code(row.get("state"))
        except ValueError:
            state = None
        return cls._PENSION_SPLIT_AGE_BY_STATE.get(
            state, cls._DEFAULT_PENSION_SPLIT_AGE
        )

    @staticmethod
    def _make_primary_split(source_field, amount=None):
        """Return a callable yielding the primary share of a household input.

        ``amount`` (row -> float), when given, supplies the household amount
        in place of the ``source_field`` column."""

        def accessor(row):
            value = amount(row) if amount else float(row.get(source_field, 0))
            return value / 2 if int(row.get("mstat", 1)) == 2 else value

        return accessor

    @staticmethod
    def _make_spouse_split(source_field, amount=None):
        """Return a callable yielding the spouse share of a household input.

        ``amount`` (row -> float), when given, supplies the household amount
        in place of the ``source_field`` column."""

        def accessor(row):
            value = amount(row) if amount else float(row.get(source_field, 0))
            return value / 2 if int(row.get("mstat", 1)) == 2 else 0.0

        return accessor

    @staticmethod
    def _make_nonprop_amount(pe_var):
        """Return a callable yielding the household amount of ``pe_var``, one
        of the variables TAXSIM nonprop feeds (see ``nonprop_parts``)."""

        def amount(row):
            try:
                state = get_calculation_state_code(row.get("state"))
            except ValueError:
                state = None
            return nonprop_parts(row.get(NONPROP_SOURCE, 0), state)[pe_var]

        return amount

    @staticmethod
    def _make_sum(*source_fields):
        """Return a callable summing several TAXSIM columns for one person.

        Used where two per-person TAXSIM inputs feed a single PolicyEngine
        variable — e.g. psemp (self-employment) + pbusinc (active QBI) both
        populate the primary's self_employment_income. Each column is already
        per-person in TAXSIM-35, so no MFJ splitting is applied here."""

        def accessor(row):
            return sum(float(row.get(f, 0)) for f in source_fields)

        return accessor

    @classmethod
    def _make_age_gated_primary(cls, source_field):
        """Allocate age-gated income (pension, gssi) to the primary filer's
        share. The income is split 50/50 whenever both spouses fall on the
        same side of the elderly-eligibility line (both qualify OR both do
        not); only in mixed-age couples is it assigned entirely to the older
        spouse, so age-based state exclusions reach the qualifying filer.
        See taxsim #774 (pensions) and #924 (gssi) for the mixed-age ->
        older rule, and #965 (KY) / #966 (OK) confirming both-young couples
        must still split 50/50 (TAXSIM does, and per-person exclusions like
        KY/OK are age-independent)."""

        def accessor(row):
            value = float(row.get(source_field, 0))
            if int(row.get("mstat", 1)) != 2:
                return value
            page = int(row.get("page", 0))
            sage = int(row.get("sage", 0))
            threshold = cls._split_age_for_field(row, source_field)
            primary_eligible = page >= threshold
            spouse_eligible = sage >= threshold
            if primary_eligible == spouse_eligible:
                return value / 2
            primary_is_older_or_equal = page >= sage
            return value if primary_is_older_or_equal else 0.0

        return accessor

    @classmethod
    def _make_age_gated_spouse(cls, source_field):
        """Spouse's share of age-gated income. Mirror of `_make_age_gated_primary`:
        50/50 when both spouses are on the same side of the elderly-eligibility
        line; in mixed-age couples the full amount goes to the spouse only when
        the spouse is strictly older than the primary."""

        def accessor(row):
            value = float(row.get(source_field, 0))
            if int(row.get("mstat", 1)) != 2:
                return 0.0
            page = int(row.get("page", 0))
            sage = int(row.get("sage", 0))
            threshold = cls._split_age_for_field(row, source_field)
            primary_eligible = page >= threshold
            spouse_eligible = sage >= threshold
            if primary_eligible == spouse_eligible:
                return value / 2
            spouse_is_strictly_older = sage > page
            return value if spouse_is_strictly_older else 0.0

        return accessor

    def _get_taxsim_to_pe_variable_mapping(self) -> dict:
        """
        Get TAXSIM to PolicyEngine variable mappings from existing configuration.
        Leverages the variable_mappings.yaml to avoid duplication.

        Returns:
            dict: Mapping of PolicyEngine variables to their TAXSIM sources and rules
        """
        mappings = load_variable_mappings()

        # Get basic age mapping from defaults
        age_mapping = {
            "primary": "page",
            "spouse": "sage",
            "dependent": lambda dep_num: f"age{dep_num}",
            "default": {"primary": 40, "spouse": 40, "dependent": 10},
        }

        # Extract TAXSIM input definitions to understand primary/spouse pairs
        taxsim_input_def = mappings.get("taxsim_input_definition", [])
        paired_vars = {}  # Maps primary var to spouse var

        for item in taxsim_input_def:
            if isinstance(item, dict):
                for var_name, definition in item.items():
                    if isinstance(definition, dict) and "pair" in definition:
                        paired_vars[var_name] = definition["pair"]

        # Build variable mapping from additional_income_units
        taxsim_to_pe = mappings.get("taxsim_to_policyengine", {})
        household_situation = taxsim_to_pe.get("household_situation", {})
        additional_income_units = household_situation.get("additional_income_units", [])

        variable_mapping = {"age": age_mapping}  # Start with age

        # Process additional income units to create mappings
        for item in additional_income_units:
            if isinstance(item, dict):
                for pe_var, taxsim_vars in item.items():
                    if not taxsim_vars:  # Skip empty mappings
                        continue

                    if pe_var == "self_employment_income":
                        # psemp + pbusinc feed the primary's self_employment_income;
                        # ssemp + sbusinc feed the spouse's. Both are per-person
                        # TAXSIM columns (no household splitting), so sum each
                        # spouse's own pair. Handled explicitly because the
                        # generic length-based branches below only read the first
                        # one or two columns of the list.
                        variable_mapping[pe_var] = {
                            "primary": self._make_sum("psemp", "pbusinc"),
                            "spouse": self._make_sum("ssemp", "sbusinc"),
                            "dependent": 0.0,
                            "default": 0.0,
                        }
                        continue

                    if pe_var in NONPROP_VARIABLES:
                        # One part of signed TAXSIM nonprop (income when
                        # positive, an adjustment when negative), allocated
                        # evenly between spouses for MFJ like the other
                        # household aggregates.
                        amount = self._make_nonprop_amount(pe_var)
                        variable_mapping[pe_var] = {
                            "primary": self._make_primary_split(NONPROP_SOURCE, amount),
                            "spouse": self._make_spouse_split(NONPROP_SOURCE, amount),
                            "dependent": 0.0,
                            "default": 0.0,
                        }
                        continue

                    if len(taxsim_vars) == 1:
                        # Single variable - check if it has a spouse pair
                        taxsim_var = taxsim_vars[0]
                        spouse_var = paired_vars.get(taxsim_var)

                        if spouse_var:
                            # Has spouse pair (like pwages/swages)
                            variable_mapping[pe_var] = {
                                "primary": taxsim_var,
                                "spouse": spouse_var,
                                "dependent": 0.0,
                                "default": 0.0,
                            }
                        elif pe_var in self._AGE_GATED_FIELDS:
                            # Pension and Social Security require the
                            # age-aware split (both spouses must be 60+
                            # to share, otherwise it stays with the primary
                            # filer so age-based exclusions aren't lost).
                            variable_mapping[pe_var] = {
                                "primary": self._make_age_gated_primary(taxsim_var),
                                "spouse": self._make_age_gated_spouse(taxsim_var),
                                "dependent": 0.0,
                                "default": 0.0,
                            }
                        elif pe_var in self._SPLITTABLE_VARIABLES:
                            # Household aggregate: allocate evenly between
                            # spouses for MFJ, otherwise keep on primary.
                            variable_mapping[pe_var] = {
                                "primary": self._make_primary_split(taxsim_var),
                                "spouse": self._make_spouse_split(taxsim_var),
                                "dependent": 0.0,
                                "default": 0.0,
                            }
                        else:
                            # No spouse pair - primary gets all, others get 0
                            variable_mapping[pe_var] = {
                                "primary": taxsim_var,
                                "spouse": 0.0,
                                "dependent": 0.0,
                                "default": 0.0,
                            }

                    elif len(taxsim_vars) == 2:
                        # Two variables - check if they're a primary/spouse pair
                        var1, var2 = taxsim_vars
                        if var2 == paired_vars.get(var1):
                            # They're a primary/spouse pair
                            variable_mapping[pe_var] = {
                                "primary": var1,
                                "spouse": var2,
                                "dependent": 0.0,
                                "default": 0.0,
                            }
                        elif var1 == paired_vars.get(var2):
                            # Reverse order - var2 is primary, var1 is spouse
                            variable_mapping[pe_var] = {
                                "primary": var2,
                                "spouse": var1,
                                "dependent": 0.0,
                                "default": 0.0,
                            }
                        else:
                            # Not a pair - combine them (like pui + sui)
                            variable_mapping[pe_var] = {
                                "primary": lambda row, vars=taxsim_vars: sum(
                                    float(row.get(v, 0)) for v in vars
                                ),
                                "spouse": 0.0,
                                "dependent": 0.0,
                                "default": 0.0,
                            }

                    else:
                        # Multiple variables - primary gets all, others get 0
                        variable_mapping[pe_var] = {
                            "primary": taxsim_vars[0],  # Use first one for now
                            "spouse": 0.0,
                            "dependent": 0.0,
                            "default": 0.0,
                        }

        # Add employment_income manually since it's not in additional_income_units
        variable_mapping["employment_income"] = {
            "primary": "pwages",
            "spouse": "swages",
            "dependent": 0.0,
            "default": 0.0,
        }

        return variable_mapping

    def _get_tax_unit_variable_mapping(self) -> dict:
        """
        Get TAXSIM to PolicyEngine variable mappings for tax unit level variables.

        Returns:
            dict: Mapping of PolicyEngine tax unit variables to their TAXSIM sources
        """
        mappings = load_variable_mappings()
        taxsim_to_pe = mappings.get("taxsim_to_policyengine", {})
        household_situation = taxsim_to_pe.get("household_situation", {})
        additional_tax_units = household_situation.get("additional_tax_units", [])

        tax_unit_mapping = {}

        # Process additional tax units to create mappings
        for item in additional_tax_units:
            if isinstance(item, dict):
                for pe_var, taxsim_vars in item.items():
                    if not taxsim_vars:  # Skip empty mappings
                        continue

                    # For tax unit variables, use the first TAXSIM variable as the source
                    # (most tax unit variables map to a single TAXSIM input)
                    if isinstance(taxsim_vars, list) and len(taxsim_vars) > 0:
                        tax_unit_mapping[pe_var] = taxsim_vars[0]
                    elif isinstance(taxsim_vars, str):
                        tax_unit_mapping[pe_var] = taxsim_vars

        return tax_unit_mapping

    def _process_tax_unit_data_for_year(
        self, year_data: pd.DataFrame, year: int
    ) -> dict:
        """
        Process tax unit level data for a specific year (vectorized).

        Args:
            year_data: DataFrame containing TAXSIM data for one year
            year: The year being processed

        Returns:
            dict: Processed tax unit level data arrays
        """
        tax_unit_mapping = self._get_tax_unit_variable_mapping()

        result = {}
        for pe_var, taxsim_var in tax_unit_mapping.items():
            if taxsim_var in year_data.columns:
                result[pe_var] = year_data[taxsim_var].fillna(0).astype(float).values

        return result

    def _process_person_data_for_year(self, year_data: pd.DataFrame, year: int) -> dict:
        """
        Process person-level data for a specific year (vectorized).

        Expands household-level rows into person-level arrays using
        np.repeat and boolean masks instead of iterrows.
        """
        n = len(year_data)

        # Vectorized household structure
        mstat = year_data["mstat"].values.astype(int)
        depx = year_data["depx"].values.astype(int)
        # Only a joint return (mstat 2) puts a spouse in the tax unit.
        # TAXSIM mstat 6 is one spouse's married-filing-separately return
        # (swages must be zero and sage must be zero), so it is a
        # single-person tax unit whose primary is flagged is_separated.
        has_spouse = mstat == 2
        is_married_separate = mstat == MSTAT_MARRIED_SEPARATE
        people_per_hh = 1 + has_spouse.astype(int) + depx
        total_people = int(people_per_hh.sum())

        # Entity IDs: each person maps to their household index
        household_ids = np.repeat(np.arange(n), people_per_hh)

        # Person IDs: sequential
        person_ids = np.arange(total_people)

        # Determine person type for each person in the expanded array
        # Build position_in_household: 0-based index within each household
        position_in_hh = np.zeros(total_people, dtype=int)
        offsets = np.cumsum(people_per_hh)
        starts = np.concatenate([[0], offsets[:-1]])
        for i in range(n):
            s, e = starts[i], offsets[i]
            position_in_hh[s:e] = np.arange(e - s)

        # Expand has_spouse to person level
        has_spouse_expanded = np.repeat(has_spouse, people_per_hh)

        is_primary = position_in_hh == 0
        is_spouse = (position_in_hh == 1) & has_spouse_expanded
        is_dependent = ~is_primary & ~is_spouse

        # Get variable mapping
        var_mapping = self._get_taxsim_to_pe_variable_mapping()

        # Filter mapping
        filtered_mapping = {}
        for pe_var, mapping in var_mapping.items():
            if pe_var == "age":
                filtered_mapping[pe_var] = mapping
                continue
            for person_type in ["primary", "spouse"]:
                source = mapping.get(person_type)
                if isinstance(source, str) and source in year_data.columns:
                    filtered_mapping[pe_var] = mapping
                    break
                elif callable(source):
                    filtered_mapping[pe_var] = mapping
                    break

        result = {
            "person_id": person_ids,
            "person_household_id": household_ids,
            "person_tax_unit_id": household_ids,
            "person_family_id": household_ids,
            "person_spm_unit_id": household_ids,
            "person_marital_unit_id": household_ids,
            "is_tax_unit_head": is_primary,
            "is_tax_unit_spouse": is_spouse,
            "is_tax_unit_dependent": is_dependent,
            # PE-US derives filing_status SEPARATE from a separated head
            # with no spouse in the unit (HEAD_OF_HOUSEHOLD instead when a
            # qualifying child lets IRC 7703(b) treat them as unmarried).
            "is_separated": is_primary & np.repeat(is_married_separate, people_per_hh),
            # TAXSIM mstat 8: the filer is a dependent on another return
            # (typically a child with income).
            "claimed_as_dependent_on_another_return": is_primary
            & np.repeat(mstat == MSTAT_DEPENDENT_FILER, people_per_hh),
            "person_weight": np.ones(total_people),
        }

        # nonprop is rarely supplied. Its accessors run row by row, so when
        # no record carries it the variables it feeds are written as zeros
        # directly.
        has_nonprop = (
            NONPROP_SOURCE in year_data.columns
            and (year_data[NONPROP_SOURCE].fillna(0) != 0).any()
        )

        # Process each variable
        for pe_var, mapping in filtered_mapping.items():
            values = np.zeros(total_people, dtype=float)

            if pe_var in NONPROP_VARIABLES and not has_nonprop:
                result[pe_var] = values
                continue

            if pe_var == "age":
                # Primary ages
                primary_ages = year_data["page"].values.astype(float)
                primary_ages = np.where(primary_ages > 0, primary_ages, 40)
                values[is_primary] = np.repeat(primary_ages, people_per_hh)[is_primary]

                # Spouse ages: use sage if > 0, else use page
                sage_vals = year_data["sage"].values.astype(float)
                spouse_ages = np.where(sage_vals > 0, sage_vals, primary_ages)
                values[is_spouse] = np.repeat(spouse_ages, people_per_hh)[is_spouse]

                # Dependent ages: need to map position → age column
                dep_mask_indices = np.where(is_dependent)[0]
                if len(dep_mask_indices) > 0:
                    # For each dependent, figure out which dep number they are
                    dep_position = position_in_hh[dep_mask_indices]
                    dep_has_spouse = has_spouse_expanded[dep_mask_indices]
                    dep_num = (
                        dep_position - np.where(dep_has_spouse, 2, 1) + 1
                    )  # 1-indexed

                    dep_hh_idx = household_ids[dep_mask_indices]
                    for dep_slot in range(1, 12):
                        age_col = f"age{dep_slot}"
                        if age_col in year_data.columns:
                            age_vals = year_data[age_col].values.astype(float)
                            slot_mask = dep_num == dep_slot
                            if slot_mask.any():
                                ages = age_vals[dep_hh_idx[slot_mask]]
                                ages = np.where(ages > 0, ages, 10)
                                values[dep_mask_indices[slot_mask]] = ages

                result[pe_var] = values.astype(int)
            else:
                # Standard variable mapping
                primary_source = mapping.get("primary")
                spouse_source = mapping.get("spouse")
                default_val = mapping.get("default", 0.0)

                # Primary values
                if (
                    isinstance(primary_source, str)
                    and primary_source in year_data.columns
                ):
                    prim_vals = year_data[primary_source].fillna(0).values.astype(float)
                    values[is_primary] = np.repeat(prim_vals, people_per_hh)[is_primary]
                elif callable(primary_source):
                    # Callable sources need per-row evaluation (rare)
                    prim_vals = np.array(
                        [primary_source(row) for _, row in year_data.iterrows()],
                        dtype=float,
                    )
                    values[is_primary] = np.repeat(prim_vals, people_per_hh)[is_primary]
                elif isinstance(primary_source, (int, float)):
                    values[is_primary] = primary_source

                # Spouse values
                if (
                    isinstance(spouse_source, str)
                    and spouse_source in year_data.columns
                ):
                    sp_vals = year_data[spouse_source].fillna(0).values.astype(float)
                    values[is_spouse] = np.repeat(sp_vals, people_per_hh)[is_spouse]
                elif callable(spouse_source):
                    sp_vals = np.array(
                        [spouse_source(row) for _, row in year_data.iterrows()],
                        dtype=float,
                    )
                    values[is_spouse] = np.repeat(sp_vals, people_per_hh)[is_spouse]
                elif isinstance(spouse_source, (int, float)):
                    values[is_spouse] = spouse_source

                # Dependents get default value (already 0 from initialization)
                dep_default = mapping.get("dependent", 0.0)
                if isinstance(dep_default, (int, float)) and dep_default != 0.0:
                    values[is_dependent] = dep_default

                result[pe_var] = values

        return result

    def _ensure_required_columns(self, df):
        """
        Ensure all required columns exist in the DataFrame with default values.
        Uses the existing column definitions from TaxsimRunner.

        Args:
            df: The DataFrame to check and modify

        Returns:
            DataFrame with all required columns present
        """
        from .taxsim_runner import TaxsimRunner

        # Use the existing column definitions from TaxsimRunner
        all_columns = [col for col in TaxsimRunner.ALL_COLUMNS if col != "taxsimid"]

        # Get default values from shared function
        default_values = get_taxsim_defaults(2021)

        # Add missing columns with default values
        for col in all_columns:
            if col not in df.columns:
                # Use specific default if defined, otherwise 0
                default_value = default_values.get(col, 0)
                df[col] = default_value

        return df

    def _apply_defaults_vectorized(
        self, df: pd.DataFrame, supplied_columns=None
    ) -> pd.DataFrame:
        """Apply TAXSIM defaults and TAXSIM32 dependent conversion vectorized.

        ``supplied_columns`` are the columns the caller actually provided.
        ``generate`` pads the frame with zero-filled ``age1..age10`` and
        ``dep13/dep17/dep18`` before calling this, so the padded frame cannot
        say which dependent format the caller used. Defaults to ``df.columns``.
        """
        # Vectorized set_taxsim_defaults: fill falsy values with defaults.
        # State 0 stays 0 (no state tax); the FIPS mapping applies the proxy.
        defaults = {
            "depx": 0,
            "mstat": 1,
            "idtl": 0,
            "page": 40,
            "sage": 40,
        }

        def _blank_to_nan(series: pd.Series) -> pd.Series:
            if series.dtype == object or pd.api.types.is_string_dtype(series.dtype):
                return series.replace(r"^\s*$", np.nan, regex=True)
            return series

        if "depx" in df.columns:
            df["depx"] = pd.to_numeric(_blank_to_nan(df["depx"]))
        for col, default_val in defaults.items():
            if col in df.columns:
                df[col] = df[col].fillna(default_val)
                df[col] = df[col].where(df[col] != 0, default_val).astype(int)
            else:
                df[col] = default_val

        if "year" in df.columns:
            df["year"] = df["year"].fillna(2021).astype(int)
        else:
            df["year"] = 2021

        # Like the scalar converter, infer ages from counts only on rows
        # with a non-missing count and no positive dependent age.
        supplied = set(df.columns if supplied_columns is None else supplied_columns)
        supplied_ages = [
            col
            for col in DEPENDENT_AGE_COLUMNS
            if col in supplied and col in df.columns
        ]
        for col in supplied_ages:
            df[col] = pd.to_numeric(_blank_to_nan(df[col]))
        if supplied_ages:
            no_ages = ~(df[supplied_ages].fillna(0) > 0).any(axis=1).to_numpy()
        else:
            no_ages = np.ones(len(df), dtype=bool)

        if "dep6" in supplied and "dep6" in df.columns:
            dep6 = (
                pd.to_numeric(_blank_to_nan(df["dep6"]), errors="coerce")
                .fillna(0)
                .astype(int)
                .clip(lower=0)
            )
        else:
            dep6 = pd.Series(0, index=df.index, dtype=int)

        supplied_counts = [
            col
            for col in TAXSIM32_COUNT_COLUMNS
            if col in supplied and col in df.columns
        ]
        if supplied_counts:
            counts = df[supplied_counts].apply(_blank_to_nan)
            has_counts = counts.notna().any(axis=1).to_numpy()
            convert = has_counts & no_ages

            def count(col, previous):
                if col not in counts:
                    return previous
                return (
                    pd.to_numeric(counts[col].where(convert))
                    .fillna(previous)
                    .astype(int)
                )

            # Enforce cumulative monotonicity (dep6 <= dep13 <= dep17 <= dep18),
            # matching convert_taxsim32_dependents and TAXSIM's numlt.
            dep13 = count("dep13", dep6).clip(lower=dep6)
            dep17 = count("dep17", dep13).clip(lower=dep13)
            dep18 = count("dep18", dep17).clip(lower=dep17)
            dep6_arr = dep6.to_numpy()
            dep13_arr = dep13.to_numpy()
            dep17_arr = dep17.to_numpy()
            dep18_arr = dep18.to_numpy()
            depx = df["depx"].astype(int).to_numpy()

            last_under_6 = dep6_arr
            last_under_13 = dep13_arr
            last_13_to_16 = dep17_arr
            last_17 = dep18_arr
            last_adult = np.maximum(depx, dep18_arr)

            df["depx"] = np.where(convert, last_adult, depx)
            for slot, col in enumerate(DEPENDENT_AGE_COLUMNS, start=1):
                age = np.select(
                    [
                        slot <= last_under_6,
                        slot <= last_under_13,
                        slot <= last_13_to_16,
                        slot <= last_17,
                        slot <= last_adult,
                    ],
                    [DEP6_AGE, 10, 15, 17, 21],
                    default=0,
                )
                if col not in df.columns:
                    df[col] = 0
                df[col] = np.where(convert, age, df[col])

            dep6_only = ~has_counts & no_ages & (dep6_arr > 0)
            if dep6_only.any():
                depx_now = df["depx"].astype(int).to_numpy()
                df["depx"] = np.where(
                    dep6_only, np.maximum(depx_now, dep6_arr), depx_now
                )
                for slot, col in enumerate(DEPENDENT_AGE_COLUMNS, start=1):
                    df[col] = np.where(
                        dep6_only & (slot <= dep6_arr), DEP6_AGE, df[col]
                    )
        elif "dep6" in supplied and "dep6" in df.columns:
            # dep6 without the other counts: the first dep6 dependents are
            # under 6; the others keep the default child age (depx alone).
            dep6_arr = dep6.to_numpy()
            convert = no_ages & (dep6_arr > 0)
            depx = df["depx"].astype(int).to_numpy()
            df["depx"] = np.where(convert, np.maximum(depx, dep6_arr), depx)
            for slot, col in enumerate(DEPENDENT_AGE_COLUMNS, start=1):
                if col not in df.columns:
                    df[col] = 0
                df[col] = np.where(convert & (slot <= dep6_arr), DEP6_AGE, df[col])

        for col in DEPENDENT_AGE_COLUMNS:
            if col not in df.columns:
                df[col] = 10
            else:
                ages = df[col].fillna(10)
                df[col] = ages.where(ages != 0, 10)

        return df

    def generate(self) -> None:
        """Generate the dataset with all TAXSIM records."""
        n_records = len(self.input_df)
        supplied_columns = set(self.input_df.columns)

        # Ensure all required columns exist with default values
        self.input_df = self._ensure_required_columns(self.input_df)

        # Set defaults and convert TAXSIM32 format (vectorized)
        print("Setting defaults for TAXSIM records...", file=sys.stderr)
        self.input_df = self._apply_defaults_vectorized(self.input_df, supplied_columns)

        # Extract years (assuming all records might have different years)
        # Years should already be converted to integers in the run() method
        years = self.input_df["year"].values
        unique_years = sorted(self.input_df["year"].unique())

        # Use SOI to FIPS mapping from core utils

        # Proper approach: Check mstat to determine household structure
        # mstat 2 = joint return → head + spouse + dependents
        # mstat 6 = married filing separately → head (is_separated) + dependents
        # any other mstat = no spouse → head + dependents
        data = self._initialize_dataset_structure()

        # Process each year separately
        print("Processing years for dataset generation...", file=sys.stderr)
        for year in tqdm(unique_years, desc="Dataset generation by year"):
            year_mask = self.input_df["year"] == year
            year_data = self.input_df[year_mask].copy()
            n_year_records = len(year_data)

            if n_year_records == 0:
                continue

            # Fill NaN values with defaults
            year_data = year_data.fillna(0)

            # Process person-level data using consolidated approach
            # Ensure year is an integer for proper period handling
            year_int = int(year) if isinstance(year, (float, np.floating)) else year
            person_data = self._process_person_data_for_year(year_data, year_int)

            # Assign person-level data to dataset
            for var_name, values in person_data.items():
                data[var_name][year_int] = values

            # Process tax unit level data
            tax_unit_data = self._process_tax_unit_data_for_year(year_data, year_int)

            # Assign tax unit level data to dataset
            for var_name, values in tax_unit_data.items():
                data[var_name][year_int] = values

            # Create entity ID arrays for household-level data
            year_household_ids = np.arange(n_year_records)
            year_tax_unit_ids = np.arange(n_year_records)
            year_family_ids = np.arange(n_year_records)
            year_spm_unit_ids = np.arange(n_year_records)
            year_marital_unit_ids = np.arange(n_year_records)

            # Set problematic variables to 0 directly in dataset to prevent circular dependency calculations
            data["co_child_care_subsidies"][year_int] = np.zeros(
                n_year_records
            )  # Prevent Colorado subsidy calculations

            data["il_use_tax"][year_int] = np.zeros(
                n_year_records
            )  # Prevent Illinois use tax calculations
            data["pa_use_tax"][year_int] = np.zeros(
                n_year_records
            )  # Prevent Pennsylvania use tax calculations
            data["ca_use_tax"][year_int] = np.zeros(
                n_year_records
            )  # Prevent California use tax calculations
            data["nc_use_tax"][year_int] = np.zeros(
                n_year_records
            )  # Prevent North Carolina use tax calculations
            data["ok_use_tax"][year_int] = np.zeros(
                n_year_records
            )  # Prevent Oklahoma use tax calculations

            # Set person-level variables that need to be set per person, not per tax unit
            total_people_for_year = len(person_data.get("person_id", []))
            if total_people_for_year > 0:
                data["ak_energy_relief"][year_int] = np.zeros(
                    total_people_for_year
                )  # Prevent Alaska energy relief calculations
                data["ak_permanent_fund_dividend"][year_int] = np.zeros(
                    total_people_for_year
                )  # Prevent Alaska permanent fund dividend calculations
                data["id_grocery_credit_qualified_months"][year_int] = np.full(
                    total_people_for_year, 12
                )  # Set qualified months to 12 for full year eligibility
                data["ssi"][year_int] = np.zeros(
                    total_people_for_year
                )  # Set SSI to 0 to match TAXSIM (which doesn't model SSI)
                data["wic"][year_int] = np.zeros(
                    total_people_for_year
                )  # Set WIC to 0 to match TAXSIM (which doesn't model WIC)
                data["head_start"][year_int] = np.zeros(
                    total_people_for_year
                )  # Set Head Start to 0 to match TAXSIM (which doesn't model Head Start)
                data["early_head_start"][year_int] = np.zeros(
                    total_people_for_year
                )  # Set Early Head Start to 0 to match TAXSIM (which doesn't model Early Head Start)
                data["commodity_supplemental_food_program"][year_int] = np.zeros(
                    total_people_for_year
                )  # Set commodity supplemental food program to 0 to match TAXSIM (which doesn't model this program)
                data["medical_expense_health_insurance_premiums"][year_int] = np.zeros(
                    total_people_for_year
                )  # TAXSIM has no medical-expense input; zero PE's imputed Medicare Part B premiums so they don't flow into state medical exemptions/deductions via the federal itemized medical deduction
                data["ma_covid_19_essential_employee_premium_pay_program"][year_int] = (
                    np.zeros(total_people_for_year)
                )  # MA premium pay (Ch. 102, Acts of 2021, $500/worker) was mailed by check in 2022 and never appears on Form 1; TAXSIM/TaxAct don't report it, and leaving it in also shrinks the 62F rebate base

            # Household data
            data["household_id"][year_int] = year_household_ids
            data["household_weight"][year_int] = np.ones(n_year_records)
            # Convert SOI codes to FIPS codes for PolicyEngine
            data["state_fips"][year_int] = np.array(
                [get_calculation_fips(s) for s in year_data["state"].values]
            )

            # Tax unit data
            data["tax_unit_id"][year_int] = year_tax_unit_ids
            data["tax_unit_weight"][year_int] = np.ones(n_year_records)

            # No explicit filing status mapping - let PolicyEngine auto-calculate based on:
            # - Household structure (spouse presence from mstat 2)
            # - Dependents (depx > 0)
            # - is_separated (mstat 6), which yields SEPARATE, or
            #   HEAD_OF_HOUSEHOLD when a qualifying child is present
            # This should correctly handle SINGLE vs HEAD_OF_HOUSEHOLD vs JOINT vs SEPARATE

            # TAXSIM taxes an mstat 6 return as a spouse who did not live
            # apart all year: Social Security uses the zero base amount of
            # IRC 86(c)(1)(C). PE-US applies that base to SEPARATE units only
            # when cohabitating_spouses is set.
            data["cohabitating_spouses"][year_int] = (
                year_data["mstat"].values.astype(int) == MSTAT_MARRIED_SEPARATE
            )

            # Family data
            data["family_id"][year_int] = year_family_ids
            data["family_weight"][year_int] = np.ones(n_year_records)

            # SPM unit data
            data["spm_unit_id"][year_int] = year_spm_unit_ids
            data["spm_unit_weight"][year_int] = np.ones(n_year_records)
            data["snap"][year_int] = np.zeros(
                n_year_records
            )  # Set SNAP to 0 to match TAXSIM (which doesn't model SNAP)
            data["tanf"][year_int] = np.zeros(
                n_year_records
            )  # Set TANF to 0 to match TAXSIM (which doesn't model TANF)
            data["free_school_meals"][year_int] = np.zeros(
                n_year_records
            )  # Set free school meals to 0 to match TAXSIM (which doesn't model free school meals)
            data["reduced_price_school_meals"][year_int] = np.zeros(
                n_year_records
            )  # Set reduced price school meals to 0 to match TAXSIM (which doesn't model reduced price school meals)

            # Marital unit data
            data["marital_unit_id"][year_int] = year_marital_unit_ids
            data["marital_unit_weight"][year_int] = np.ones(n_year_records)

        self.save_dataset(data)

    def cleanup(self) -> None:
        """Clean up temporary file."""
        if hasattr(self, "tmp_file"):
            try:
                self.file_path.unlink()
            except Exception:
                pass


def _release_finished_simulations():
    """Clear the references that long-lived policies keep to the simulations
    of passes the runner has finished.

    policyengine-core links a simulation, its populations and their holders
    in reference cycles, so dropping the runner's last reference leaves them
    for Python's cyclic garbage collector. A long-lived policy can also keep
    a finished simulation alive through its ``simulation`` attribute, which
    policyengine-core sets to the simulation built on it, and then no
    collection frees it:

    - policyengine-us caches pinned policies as clones of a simulation's
      policy (``policyengine_us.tools.pinned_tbs``; in 2.75.0, for New York's
      child credit in 2018-2024 and from 2028, New York's EITC in 2021 and
      Alabama's federal tax deduction in 2021), and a clone keeps that
      attribute.
    - With policyengine-us 1.x (Python 3.10), every simulation the runner
      builds from a dataset uses the one policy that
      ``scorp_tax_benefit_system()`` caches, so that policy kept the latest
      of them.

    Clearing the attribute releases them and leaves the cached policies and
    their parameters in place. policyengine-core only writes it, and
    policyengine-us reads it once, for a traced simulation, to check whether
    the policy belongs to that simulation; the runner never traces, and a
    cleared attribute fails that check as a finished simulation's would.
    The release only saves memory, so it skips a policy that refuses the
    assignment, and it doesn't build the shared policy when no simulation
    has used it yet (a chunk can fail before building one).
    """
    cache_info = getattr(scorp_tax_benefit_system, "cache_info", None)
    unbuilt = cache_info is not None and not cache_info().currsize
    policies = [] if unbuilt else [scorp_tax_benefit_system()]
    for entry in list(getattr(_pinned_tbs, "_PINNED_TBS_CACHE", {}).values()):
        policies.extend(entry if isinstance(entry, tuple) else (entry,))
    for policy in policies:
        if getattr(policy, "simulation", None) is not None:
            try:
                policy.simulation = None
            except (AttributeError, TypeError):
                pass


def _free_finished_simulations():
    """Release the finished simulations and collect them now.

    The runner calls this only before it builds more simulations. A full
    collection walks every object the collector tracks, about 3 million once
    policyengine-us has loaded, so it took about 0.5 s on an Apple M5 Max
    even with little garbage, while a one-record run took about 0.64 s
    without one.
    """
    _release_finished_simulations()
    gc.collect()


class PolicyEngineRunner(BaseTaxRunner):
    """
    High-performance PolicyEngine runner using Microsimulation.

    Processes multiple TAXSIM records simultaneously through PolicyEngine's
    vectorized microsimulation engine. Creates proper household structures
    with multiple people based on marital status and dependents.
    """

    # PolicyEngine US has federal and state tax rules from this tax year on.
    FIRST_YEAR = 2015

    def __init__(
        self,
        input_df: pd.DataFrame,
        logs: bool = False,
        disable_salt: bool = False,
        assume_w2_wages: bool = False,
        scorp_treatment: str = None,
        chunk_size: int = None,
    ):
        super().__init__(input_df)
        self.logs = logs
        self.disable_salt = disable_salt
        self.assume_w2_wages = assume_w2_wages
        self.scorp_treatment = validate_scorp_treatment(scorp_treatment)
        self.mappings = load_variable_mappings()
        if chunk_size is not None:
            # Records per simulation for this runner only; the class
            # attribute stays the default for every other runner.
            if (
                isinstance(chunk_size, bool)
                or not isinstance(chunk_size, (int, np.integer))
                or chunk_size < 1
            ):
                raise ValueError(
                    f"chunk_size must be a positive integer, got {chunk_size!r}"
                )
            self.CHUNK_SIZE = int(chunk_size)

    def _derive(self, input_df: pd.DataFrame) -> "PolicyEngineRunner":
        return self.__class__(
            input_df,
            logs=self.logs,
            disable_salt=self.disable_salt,
            assume_w2_wages=self.assume_w2_wages,
            scorp_treatment=self.scorp_treatment,
            # Only a per-runner chunk size; otherwise the class default.
            chunk_size=self.__dict__.get("CHUNK_SIZE"),
        )

    def _validate_input(self):
        """Reject invalid state codes before any simulation.

        TAXSIM stops at the first invalid state code. A missing state is 0 (no
        state tax). TaxsimRunner skips this check because TAXSIM itself accepts
        -1 (compute every state), which this runner does not support.
        """
        super()._validate_input()
        if "state" not in self.input_df.columns:
            self.input_df["state"] = NO_STATE
            return
        states = []
        for taxsimid, state in zip(self.input_df["taxsimid"], self.input_df["state"]):
            try:
                states.append(validate_state_number(state))
            except ValueError as error:
                raise ValueError(f"Record {taxsimid}: {error}") from None
        self.input_df["state"] = states

    def _reject_early_years(self):
        """Name the first record whose tax year PolicyEngine does not cover.

        run() checks this, not the constructor, so that a caller can still drop
        early years with filter_by_year(). Years are read as the run reads them,
        and a blank or unreadable year keeps its own message from there.
        """
        for position, value in enumerate(self.input_df["year"]):
            try:
                year = int(float(value))
            except (TypeError, ValueError, OverflowError):
                continue
            if year < self.FIRST_YEAR:
                raise ValueError(
                    f"Record {self.input_df['taxsimid'].iloc[position]}: "
                    f"PolicyEngine does not cover tax year {year}. It covers "
                    f"{self.FIRST_YEAR} and later. TAXSIM computes earlier years, "
                    "from 1960 for federal tax and from 1977 for state tax: run "
                    "`policyengine-taxsim < input.csv` or use StitchedRunner, "
                    "which send every year before 2021 to TAXSIM. Set state to "
                    "0 before 1977."
                )

    def _ensure_required_columns(self, df):
        """
        Ensure all required columns exist in the DataFrame with default values.
        Uses the existing column definitions from TaxsimRunner.

        Args:
            df: The DataFrame to check and modify

        Returns:
            DataFrame with all required columns present
        """
        from .taxsim_runner import TaxsimRunner

        # Use the existing column definitions from TaxsimRunner
        all_columns = TaxsimRunner.ALL_COLUMNS

        # Get default values from shared function
        default_values = get_taxsim_defaults(2021)

        # Add missing columns with default values
        for col in all_columns:
            if col not in df.columns:
                # Use specific default if defined, otherwise 0
                default_value = default_values.get(col, 0)
                df[col] = default_value

        return df

    CHUNK_SIZE = DEFAULT_CHUNK_SIZE

    def _run_chunk(self, chunk_df: pd.DataFrame) -> pd.DataFrame:
        """
        Run PolicyEngine Microsimulation on a single chunk of records.
        Each chunk must contain only one year.

        TAXSIM runs a state-0 record with no state return, so it deducts no
        state or local income or sales tax federally. PolicyEngine simulates
        state 0 in Texas (NO_STATE_TAX_PROXY), which would otherwise take
        Texas's sales-tax deduction; taxsimtest build cd2026081819 shows the
        difference (a 2024 joint itemizer with $300,000 of wages, $3,000 of
        property tax and $30,000 of mortgage interest owes 50,165.00 at state
        0 but 49,618.30 at state 44).

        A set_input override covers every record in a simulation, so a chunk
        that mixes state-0 and other records is simulated twice from one
        dataset, as is and with that deduction zeroed, and each record takes
        its row from the matching run. Every other record therefore gets
        exactly the computation it would get without state-0 batch-mates;
        splitting the chunk would instead rebuild the dataset from a subset,
        and dataset generation has made chunk-wide decisions (before #1217,
        whether any record supplied a dependent age switched TAXSIM-32
        dependent-count conversion off for the whole chunk).

        A finished simulation outlives the runner's last reference to it
        (see ``_release_finished_simulations``). Without an explicit release,
        a pass's main simulation, marginal-rate branch and (for srebate)
        rebate twin, with every array they cached, stayed alive while the
        next pass or chunk built its own. So the runner frees them after the
        first pass of a mixed chunk and after every chunk but the last
        (``_run_once``). After the last chunk the run builds nothing more, so
        it only releases them; a long-lived process holds them until its next
        automatic collection, as before.

        Returns:
            DataFrame with TAXSIM-formatted output variables
        """
        no_state = (chunk_df["state"] == NO_STATE).to_numpy()
        dataset = TaxsimMicrosimDataset(chunk_df)

        try:
            dataset.generate()
            if self.disable_salt or no_state.all():
                return self._simulate(dataset, chunk_df, zero_salt=True)
            results = self._simulate(dataset, chunk_df, zero_salt=False)
            if no_state.any():
                # Free the first pass's simulations before the second builds.
                _free_finished_simulations()
                no_salt = self._simulate(dataset, chunk_df, zero_salt=True)
                no_salt = no_salt.reindex(columns=results.columns)
                for column in results.columns:
                    if column in IDENTIFIER_COLUMNS:
                        continue
                    results[column] = np.where(
                        no_state, no_salt[column].to_numpy(), results[column]
                    )
            return results

        finally:
            dataset.cleanup()

    def _simulate(self, dataset, chunk_df: pd.DataFrame, zero_salt: bool):
        """Simulate the chunk dataset and format the results as TAXSIM
        output; ``zero_salt`` zeroes the state and local income or sales tax
        deduction for every record."""
        sim = self._build_configured_sim(dataset, chunk_df, zero_salt)

        def rebate_free_sim_factory():
            # Twin sim, identically configured, with the one-time state
            # rebate variables forced to zero (set_input before any
            # calculate). state_income_tax(twin) - state_income_tax(sim)
            # is exactly the rebate amount PE netted into siitax.
            twin = self._build_configured_sim(dataset, chunk_df, zero_salt)
            self._zero_one_time_rebates(twin, chunk_df)
            return twin

        return self._extract_vectorized_results(sim, chunk_df, rebate_free_sim_factory)

    def _build_configured_sim(
        self, dataset, chunk_df: pd.DataFrame, zero_salt: bool = False
    ):
        """Build a Microsimulation from the chunk dataset and apply all
        emulator overrides (student status, SALT, QBID W-2 wages, rental QBID
        gate, MN CRP, imputed-transfer zeroing, MD local tax zeroing, NY separate
        payments, ACA take-up, dependent-filer credit rules).

        ``zero_salt`` zeroes the federal deduction for state and local income
        or sales tax for every record in the chunk: state-0 records and
        --disable-salt runs.

        Every override goes through ``_pin_input`` so it stays fixed in the
        marginal-rate branch as well as in the base simulation."""
        sim = Microsimulation(
            dataset=dataset, tax_benefit_system=scorp_tax_benefit_system()
        )
        # Student status: TAXSIM input has none, and the emulator does not
        # default anyone to being a student (taxsim #532). PE-US imputes
        # is_in_k12_school for ages 5 to 17, which made a spouse that age a
        # full-time student and gave them the IRC 21(d)(2) deemed earned
        # income for the CDCC, which TAXSIM-35 does not give. Pinned before
        # any calculate so no cached value depends on the imputation.
        n_persons = sim.get_variable_population("is_full_time_student").count
        for year in sorted(set(chunk_df["year"].astype(int))):
            _pin_input(
                sim,
                variable_name="is_full_time_student",
                value=np.zeros(n_persons, dtype=bool),
                period=str(year),
            )
        for year in sorted(set(chunk_df["year"].astype(int))):
            period = str(year)
            income = sim.calculate("partnership_s_corp_income", period=period)
            _pin_input(
                sim,
                variable_name="passive_partnership_s_corp_income",
                value=(
                    income
                    if self.scorp_treatment == "passive"
                    else np.zeros_like(income)
                ),
                period=period,
            )

        if zero_salt:
            years = sorted(set(chunk_df["year"].unique()))
            for year in years:
                year_mask = chunk_df["year"] == year
                _pin_input(
                    sim,
                    variable_name=_SALT_VARIABLE,
                    value=np.zeros(int(year_mask.sum())),
                    period=str(
                        int(year) if isinstance(year, (float, np.floating)) else year
                    ),
                )

        if self.assume_w2_wages:
            n_persons = sim.get_variable_population(
                "w2_wages_from_qualified_business"
            ).count
            years = sorted(set(chunk_df["year"].unique()))
            # A person with both specified service (SSTB) and other business
            # income has a wage limit on each. policyengine-us subtracts the
            # SSTB wages from the total to get the other businesses' wages,
            # so the total leaves $1 billion on each side.
            wages = {
                "w2_wages_from_qualified_business": 2e9,
                "sstb_w2_wages_from_qualified_business": 1e9,
            }
            for year in years:
                for variable_name, amount in wages.items():
                    _pin_input(
                        sim,
                        variable_name=variable_name,
                        value=np.full(n_persons, amount),
                        period=str(
                            int(year)
                            if isinstance(year, (float, np.floating))
                            else year
                        ),
                    )

        # QBID gate on rental_income (TAXSIM `otherprop`): TAXSIM only
        # triggers § 199A QBID via the explicit `pbusinc` input and never
        # treats `otherprop` (Schedule E passive rents/royalties) as
        # qualified. PE-US's `rental_income_would_be_qualified` defaults
        # to True, which would generate a 20% QBID on emulator-routed
        # rental income that TAXSIM does not produce. § 199A(c)(3)(A)
        # requires the activity to rise to a § 162 trade or business;
        # passive individual rentals generally do not qualify absent the
        # § 1.199A-1(b)(14) safe harbor, which TAXSIM input never
        # signals. We force the gate off for the whole chunk: every
        # rental_income value in PE here originated as `otherprop` from
        # TAXSIM, so the override has no side effect on non-emulated
        # rental income.
        if "otherprop" in chunk_df.columns and (chunk_df["otherprop"] != 0).any():
            n_persons = sim.get_variable_population(
                "rental_income_would_be_qualified"
            ).count
            years = sorted(set(chunk_df["year"].unique()))
            for year in years:
                _pin_input(
                    sim,
                    variable_name="rental_income_would_be_qualified",
                    value=np.zeros(n_persons, dtype=bool),
                    period=str(
                        int(year) if isinstance(year, (float, np.floating)) else year
                    ),
                )

        # MN Renter's Credit: PE-US gates the credit on a Certificate
        # of Rent Paid (CRP) input variable that defaults to False. Per
        # Minn. Stat. § 290.0693, the credit is allowed for renters who
        # paid rent and meet income criteria; subd. 4 places the CRP
        # issuance obligation on the landlord (not the renter), and
        # subd. 9 accepts proof "including but not limited to" the CRP.
        # TAXSIM input never carries CRP info, so we assume any MN
        # tax unit with rent > 0 has the supporting documentation.
        if "rentpaid" in chunk_df.columns and "state" in chunk_df.columns:
            mn_mask = (chunk_df["state"] == 24) & (chunk_df["rentpaid"] > 0)
            if mn_mask.any():
                years = sorted(set(chunk_df["year"].unique()))
                for year in years:
                    year_mask = (chunk_df["year"] == year) & mn_mask
                    if year_mask.any():
                        # qualifying_crp is on TaxUnit; vector aligns
                        # with the chunk's tax-unit order, one row per
                        # tax unit.
                        _pin_input(
                            sim,
                            variable_name="mn_renters_credit_qualifying_crp",
                            value=mn_mask[chunk_df["year"] == year].values,
                            period=str(
                                int(year)
                                if isinstance(year, (float, np.floating))
                                else year
                            ),
                        )

        # TAXSIM has no health coverage input, so no record buys marketplace
        # coverage. PE-US's ACA take-up defaults to True and assigns a premium
        # tax credit to every eligible tax unit; Oregon's federal tax liability
        # subtraction nets it out (PE-US #10093). Turn take-up off for every
        # record. Mirrors input_mapper.add_additional_units.
        var = "takes_up_aca_if_eligible"
        if var in sim.tax_benefit_system.variables:
            n_units = sim.get_variable_population(var).count
            for year in sorted(set(chunk_df["year"].unique())):
                _pin_input(
                    sim,
                    variable_name=var,
                    value=np.zeros(n_units, dtype=bool),
                    period=str(
                        int(year) if isinstance(year, (float, np.floating)) else year
                    ),
                )

        # PE imputes means-tested transfers (SSI, SNAP, TANF, WIC, and
        # state SSI supplements) from the microsimulation's low-income
        # records. TAXSIM has no input columns for any of these, so they
        # must be zeroed to match TAXSIM's transfer-free world — otherwise
        # PE's imputed benefits leak into state calculations that count
        # cash public assistance as income (e.g. the MA Senior Circuit
        # Breaker base, MGL c.62 §6(k); taxsim #1031). These are
        # formula-based benefit variables, so the dataset-level zeroing is
        # silently recomputed by the Microsimulation; they must be forced
        # off with _pin_input after the sim is built (same mechanism as the
        # overrides above), which holds them as fixed inputs.
        years = sorted(set(chunk_df["year"].unique()))
        for var in _ZERO_IMPUTED_TRANSFERS:
            if var not in sim.tax_benefit_system.variables:
                continue
            n_entities = sim.get_variable_population(var).count
            for year in years:
                _pin_input(
                    sim,
                    variable_name=var,
                    value=np.zeros(n_entities),
                    period=str(
                        int(year) if isinstance(year, (float, np.floating)) else year
                    ),
                )

        # Maryland county/local income tax: TAXSIM's MD `siitax` is
        # state-only, so zero the MD local component of PE's state_income_tax
        # to match. Maryland counties and Baltimore City tax Maryland taxable
        # net income at the rate of the county of residence (Form 502
        # Instruction 19: .0225 to .0320 in 2021-2024, up to .0330 in 2025,
        # with income-tiered rates in Anne Arundel and Frederick from 2023).
        # TAXSIM input has no county; with none, PE-US falls back to the first
        # county in the state (Allegany, .0303-.0305) and applies that rate
        # less the local EITC and poverty credits.
        #
        # TAXSIM's 2022+ MD routine (`mdtax22`) has a county block, a flat
        # 3.2% of taxable income less 3.2% of the federal EITC, which the
        # published source (build 2026092316) switches off; builds 20260521
        # and cd2026090910 return state-only siitax. The August 2026 builds
        # bundled in #1150 (cd2026081819 on macOS and Linux, cd2026081318 on
        # Windows) ran the block, adding about $3,000 to MD siitax at $100k.
        # tests/test_md_local_tax_parity.py pins the state-only values and
        # flags any bundled build that turns the block back on.
        #
        # Zero the net local tax, not just the tax before credits: with
        # negative earnings PE-US's local poverty credit goes negative, which
        # would leave a positive local tax. Of the local taxes in PE's
        # state_income_tax, only NYC's remains, and it needs a county the
        # emulator never sets. See #1062.
        if "state" in chunk_df.columns and (chunk_df["state"] == 21).any():
            var = "md_local_income_tax_before_refundable_credits"
            if var in sim.tax_benefit_system.variables:
                n_md = sim.get_variable_population(var).count
                for year in years:
                    _pin_input(
                        sim,
                        variable_name=var,
                        value=np.zeros(n_md),
                        period=str(
                            int(year)
                            if isinstance(year, (float, np.floating))
                            else year
                        ),
                    )

        # New York separate-payment programs (Additional Empire State child
        # credit payment, supplemental earned income payment): not on Form
        # IT-201, excluded from TAXSIM's siitax. NY is state code 33.
        if "state" in chunk_df.columns and (chunk_df["state"] == 33).any():
            for var in NY_SEPARATE_PAYMENT_VARIABLES:
                if var not in sim.tax_benefit_system.variables:
                    continue
                n_entities = sim.get_variable_population(var).count
                for year in years:
                    _pin_input(
                        sim,
                        variable_name=var,
                        value=np.zeros(n_entities),
                        period=str(
                            int(year)
                            if isinstance(year, (float, np.floating))
                            else year
                        ),
                    )

        self._apply_dependent_filer_rules(sim, chunk_df)

        return sim

    # Tax-unit demographic inputs that gate credits a dependent filer (TAXSIM
    # mstat 8) cannot claim, where PolicyEngine's formulas do not yet check
    # head_is_dependent_elsewhere:
    # - eitc_demographic_eligible: gates eitc_eligible / eitc under IRC §
    #   32(c)(1)(A)(ii)(III) & (c)(1)(B).
    # - rrc_adult_count_with_valid_ssn, rrc_arpa_dependents_with_valid_ssn:
    #   gate rrc_arpa (IRC § 6428B(c)(2)), rrc_cares and rrc_caa.
    # Pinning these income-independent prerequisites (rather than rrc_arpa
    # itself) keeps every override in sim.input_variables for the MTR branch
    # without freezing income-dependent phaseouts for non-dependent records in
    # the same chunk.
    _DEPENDENT_FILER_INELIGIBLE = (
        "eitc_demographic_eligible",
        "rrc_adult_count_with_valid_ssn",
        "rrc_arpa_dependents_with_valid_ssn",
    )

    def _apply_dependent_filer_rules(self, sim, chunk_df: pd.DataFrame) -> None:
        """Deny dependent filers (mstat 8) the credits gated by
        ``_DEPENDENT_FILER_INELIGIBLE``. The dataset already flags their
        heads with ``claimed_as_dependent_on_another_return``, which drives
        PolicyEngine's dependent standard deduction (IRC § 63(c)(5)). Pinning
        these demographic prerequisites with ``_pin_input`` keeps the rule
        active in marginal-rate branches without interfering with income-
        dependent credit phaseouts on non-dependent rows in the same chunk."""
        if "mstat" not in chunk_df.columns:
            return
        dependent_filer = (
            chunk_df["mstat"].fillna(1).astype(int).values == MSTAT_DEPENDENT_FILER
        )
        if not dependent_filer.any():
            return
        years = sorted(set(chunk_df["year"].unique()))
        for var in self._DEPENDENT_FILER_INELIGIBLE:
            if var not in sim.tax_benefit_system.variables:
                continue
            for year in years:
                period = str(
                    int(year) if isinstance(year, (float, np.floating)) else year
                )
                in_year = (chunk_df["year"] == year).values
                values = np.array(sim.calculate(var, period=period))
                _pin_input(
                    sim,
                    variable_name=var,
                    value=np.where(dependent_filer[in_year], 0, values).astype(
                        values.dtype
                    ),
                    period=period,
                )

    def _zero_one_time_rebates(self, sim, chunk_df: pd.DataFrame) -> None:
        """Force the one-time state rebate variables to zero. These are
        formula variables, so they are pinned (with _pin_input, like every
        other override) before any calculate on the sim."""
        years = sorted(set(chunk_df["year"].unique()))
        for var in ONE_TIME_REBATE_VARIABLES:
            if var not in sim.tax_benefit_system.variables:
                continue
            n_entities = sim.get_variable_population(var).count
            for year in years:
                _pin_input(
                    sim,
                    variable_name=var,
                    value=np.zeros(n_entities),
                    period=str(
                        int(year) if isinstance(year, (float, np.floating)) else year
                    ),
                )

    # Columns whose semantics belong to the state-side of PE-US. Nothing reads
    # this set: --disable-salt runs a single pass (see ``run``).
    _STATE_OUTPUT_COLUMNS = frozenset(
        {
            "siitax",
            "srate",
            "v32",
            "v33",
            "v34",
            "v35",
            "v36",
            "v37",
            "v38",
            "v39",
            "v40",
            "v41",
            "v42",
            "v43",
            "v44",
            "staxbc",
            "srebate",
            "senergy",
            "sctc",
            "sptcr",
            "samt",
        }
    )

    def _run_once(self, show_progress: bool, on_progress) -> pd.DataFrame:
        """Single PE pass with the current self.disable_salt setting."""
        if show_progress:
            print(
                f"Running PolicyEngine Microsimulation on {len(self.input_df)} records",
                file=sys.stderr,
            )

        # Ensure years are integers to handle decimal values like 2021.0
        self.input_df["year"] = self.input_df["year"].apply(lambda x: int(float(x)))

        # Chunks hold one year each, so rows are simulated year by year. Keep
        # each chunk's input positions to return the rows in input order, as
        # TAXSIM does (taxsimid can repeat, so positions rather than ids).
        frames = []
        frame_positions = []
        years = sorted(self.input_df["year"].unique())
        year_values = self.input_df["year"].to_numpy()
        total_chunks = sum(
            (len(self.input_df[self.input_df["year"] == y]) + self.CHUNK_SIZE - 1)
            // self.CHUNK_SIZE
            for y in years
        )
        total_rows = len(self.input_df)
        chunks_done = 0
        rows_done = 0

        with tqdm(
            total=total_chunks,
            desc="Processing chunks",
            disable=not show_progress,
        ) as pbar:
            for year in years:
                year_positions = np.flatnonzero(year_values == year)
                for start in range(0, len(year_positions), self.CHUNK_SIZE):
                    positions = year_positions[start : start + self.CHUNK_SIZE]
                    chunk_df = self.input_df.iloc[positions].copy()
                    try:
                        frames.append(self._run_chunk(chunk_df))
                    except BaseException:
                        # Release a failed chunk's simulations too, so a
                        # long-lived process (the local or Modal API) can
                        # collect them once it drops the error. The release
                        # must not replace the chunk's error.
                        with contextlib.suppress(Exception):
                            _release_finished_simulations()
                        raise
                    frame_positions.append(positions)
                    chunks_done += 1
                    if chunks_done < total_chunks:
                        # Free this chunk's simulations before the next
                        # chunk builds its own (see _run_chunk).
                        _free_finished_simulations()
                    else:
                        _release_finished_simulations()
                    rows_done += len(chunk_df)
                    pbar.update(1)
                    if on_progress:
                        on_progress(chunks_done, total_chunks, rows_done, total_rows)

        results_df = pd.concat(frames, ignore_index=True)
        order = np.argsort(np.concatenate(frame_positions), kind="mergesort")
        results_df = results_df.iloc[order].reset_index(drop=True)
        if show_progress:
            print("PolicyEngine Microsimulation completed", file=sys.stderr)
        return results_df

    def run(self, show_progress: bool = True, on_progress=None) -> pd.DataFrame:
        """
        Run PolicyEngine Microsimulation on all records.

        When ``disable_salt`` is set, runs a single SALT-disabled pass:
        ``state_and_local_sales_or_income_tax`` is zeroed for both the state
        and federal computation, so PE's federal Schedule A excludes state
        income/sales tax (property tax via ``real_estate_taxes`` still flows
        through). This does not match the bundled TAXSIM-35 build
        (cd2026120313), which deducts state income tax federally: for NY
        single 2023 with $84K wages + $37K mortgage it itemizes $39,420, the
        mortgage plus $2,420 of state income tax.

        Without ``disable_salt``, runs a single PE pass with PE-US's native
        (iterative, statutorily-correct) SALT handling, except that state-0
        records (no state tax) deduct no state or local income or sales tax,
        as in TAXSIM. A chunk that mixes state-0 and other records is
        therefore simulated twice (see ``_run_chunk``), so an input file with
        state-0 records spread through every chunk costs about twice the
        simulation work.
        """
        self._reject_early_years()
        with _recursion_limit_at_least(MIN_RECURSION_LIMIT):
            return identifiers_as_integers(
                self._order_columns(self._run_once(show_progress, on_progress))
            )

    def _canonical_output_columns(self) -> list:
        """Every output column, in the one order the runner emits them.

        A batch's output holds the columns its rows need, in this relative
        order. It is the layout a batch already had when all its chunks
        carried the same columns: the three identifiers, then the implemented
        columns in the order of the ``policyengine_to_taxsim`` mapping, then
        the marginal rates, which are computed after everything else.
        """
        identifiers = ["taxsimid", "year", "state"]
        mapped = []
        marginal_rates = []
        for taxsim_var, mapping in self.mappings["policyengine_to_taxsim"].items():
            if taxsim_var in identifiers or not mapping.get("implemented", False):
                continue
            if mapping.get("variable", "") == "marginal_rate_computed":
                marginal_rates.append(taxsim_var)
            else:
                mapped.append(taxsim_var)
        return identifiers + mapped + marginal_rates

    def _order_columns(self, results_df: pd.DataFrame) -> pd.DataFrame:
        """Put the output columns in canonical order.

        Each chunk carries only the columns its rows' idtl levels ask for,
        and drops any column that is empty for all its rows; pd.concat keeps
        columns in order of first appearance. Left alone, the order depended
        on which chunk first carried a column: a 2021 idtl=0 record followed
        by a 2022 idtl=2 record put frate in column 8, and the reverse put it
        in column 40 (taxsim #1426). Which columns appear still depends on
        what the batch asks for; their relative order no longer does.
        """
        canonical = self._canonical_output_columns()
        present = set(results_df.columns)
        known = [column for column in canonical if column in present]
        other = [column for column in results_df.columns if column not in canonical]
        return results_df[known + other]

    def _is_year_restricted_variable(self, variable_name: str, year: int) -> bool:
        """
        Check if a variable has year restrictions and should not be computed for the given year.

        Args:
            variable_name: Name of the PolicyEngine variable
            year: Tax year

        Returns:
            True if the variable should be skipped for this year, False otherwise
        """
        # Dictionary of variables and their minimum effective years
        year_restricted_variables = {
            # Georgia programs starting in 2025
            "ga_ctc": 2025,
            "la_standard_deduction": 2025,
            # Add other state programs as needed
            # Format: "variable_name": minimum_year
        }

        return (
            variable_name in year_restricted_variables
            and year < year_restricted_variables[variable_name]
        )

    def _apply_de_staxbc_elected_path(self, result, state_codes, sim, year_str):
        """Report Delaware tax before credits on the elected filing path.

        `de_income_tax_before_non_refundable_credits_unit` (the variable
        `staxbc` maps to for DE) always reflects the joint single-column
        computation -- it must, to cap non-refundable credits and drive the
        combined-separate election without a circular dependency. When a
        married couple elects combined separate (Filing Status 4), the tax
        before credits is instead the sum of the two per-column liabilities,
        so report that for DE rows. Other states and DE joint filers are
        unchanged.
        """
        de_mask = np.array(
            [str(code).upper() == "DE" for code in np.atleast_1d(state_codes)]
        )
        if not de_mask.any():
            return result
        separately = self._calc_tax_unit(sim, "de_files_separately", year_str).astype(
            bool
        )
        per_column = self._calc_tax_unit(
            sim, "de_income_tax_before_non_refundable_credits_indv", year_str
        )
        return np.where(de_mask & separately, per_column, result)

    def _calc_tax_unit(self, sim, var_name, period):
        """Calculate a variable and ensure result is at tax_unit level.

        Person-level variables are summed to tax_unit via map_result.
        Tax_unit level variables are returned directly.
        """
        var_obj = sim.tax_benefit_system.variables.get(var_name)
        if var_obj is None:
            raise ValueError(f"Variable {var_name} does not exist")
        values = np.array(sim.calculate(var_name, period=period))
        entity_key = var_obj.entity.key
        if entity_key == "person":
            return np.array(sim.map_result(values, "person", "tax_unit", how="sum"))
        elif entity_key != "tax_unit":
            # For household/spm_unit etc., project to person then sum to tax_unit
            return np.array(sim.map_result(values, entity_key, "tax_unit"))
        return values

    _MTR_BRANCH = "mtr_wage_perturbation"

    def _wage_perturbation_branch(self, sim, year_str, perturbed_wages):
        """Branch ``sim`` with ``employment_income`` set to ``perturbed_wages``.

        Every cached array is cleared except the simulation's inputs, so the
        branch recomputes each wage-dependent variable. The inputs include
        every emulator override pinned with ``_pin_input`` (SALT, QBID W-2
        wages, transfer zeroing, MD local tax, ...), so the branch keeps the
        assumptions the base simulation ran under.
        """
        branch = sim.get_branch(self._MTR_BRANCH)
        inputs = set(sim.input_variables)
        for variable in sim.tax_benefit_system.variables:
            if variable not in inputs or variable == "employment_income":
                branch.delete_arrays(variable)
        branch.set_input("employment_income", year_str, perturbed_wages)
        return branch

    def _compute_marginal_rates(self, sim, year_str, year_data):
        """Compute TAXSIM-compatible marginal tax rates via wage perturbation.

        Matches TAXSIM-35 methodology:
        - Perturbs employment_income (wages) only, not self-employment
        - Splits perturbation between primary and spouse proportionally
          to their share of total wages (weighted average earnings)
        - Uses a $100 delta (TAXSIM batch mode uses $0.01; PE's float32
          arrays need the larger step)
        - Returns rates as percentages (22.0 for 22%)

        Returns:
            dict with 'frate', 'srate' arrays at tax_unit level
        """
        delta = (
            100.0  # $100: large enough for float32 precision, small for bracket safety
        )
        # Get base tax values from the main simulation.
        # frate is the marginal rate of fiitax, so it uses the same
        # definition: income_tax without the Additional Medicare Tax
        # (see the fiitax note in _extract_vectorized_results). The
        # bundled taxsimtest cd2026081819 returned frate = 0 for every
        # record and mtr code probed, so there is no binary frate to
        # compare against.
        base_federal = self._calc_tax_unit(sim, "income_tax", year_str)
        base_state = self._calc_tax_unit(sim, "state_income_tax", year_str)

        # Get current employment_income at person level
        emp_income = np.array(sim.calculate("employment_income", period=year_str))

        # Compute proportional wage split per person
        # Map person-level income to tax_unit totals, then compute share
        tu_total_wages = np.array(
            sim.map_result(emp_income, "person", "tax_unit", how="sum")
        )
        # Expand tax_unit totals back to person level
        person_tu_id = np.array(sim.populations["tax_unit"].members_entity_id)
        tu_total_expanded = tu_total_wages[person_tu_id]

        # Each person's share of total wages (0.5/0.5 if both zero)
        with np.errstate(divide="ignore", invalid="ignore"):
            wage_share = np.where(
                tu_total_expanded > 0,
                emp_income / tu_total_expanded,
                0.0,
            )
        # Zero-wage tax units: split 50/50 between head and spouse, or give
        # the whole delta to a head with no spouse. Every unit's shares must
        # sum to 1 because the rate divides by the full delta; a lone head
        # at 0.5 halved the rate (OH single, $50k interest: frate 6 vs
        # TAXSIM's 12).
        is_head = np.array(sim.calculate("is_tax_unit_head", period=year_str))
        is_spouse = np.array(sim.calculate("is_tax_unit_spouse", period=year_str))
        tu_has_spouse = np.array(
            sim.map_result(is_spouse.astype(float), "person", "tax_unit", how="sum")
        )
        head_share = np.where(tu_has_spouse[person_tu_id] > 0, 0.5, 1.0)
        zero_wage_mask = tu_total_expanded == 0
        wage_share = np.where(zero_wage_mask & is_head, head_share, wage_share)
        wage_share = np.where(zero_wage_mask & is_spouse, 0.5, wage_share)

        # Create perturbation: delta * wage_share for each person
        perturbation = delta * wage_share

        # Create branch simulation with perturbed wages
        branch = self._wage_perturbation_branch(
            sim, year_str, emp_income + perturbation
        )

        # Compute perturbed tax values (match base_federal: no AddMed)
        new_federal = self._calc_tax_unit(branch, "income_tax", year_str)
        new_state = self._calc_tax_unit(branch, "state_income_tax", year_str)
        # Compute rates as percentages: 100 * (new - base) / delta
        frate = 100.0 * (new_federal - base_federal) / delta
        srate = 100.0 * (new_state - base_state) / delta

        # Clean up branch
        del sim.branches[self._MTR_BRANCH]

        return {
            "frate": round_float64(frate, 4),
            "srate": round_float64(srate, 4),
        }

    def _extract_vectorized_results(
        self,
        sim: Microsimulation,
        input_df: pd.DataFrame,
        rebate_free_sim_factory=None,
    ) -> pd.DataFrame:
        """Extract results from Microsimulation and format as TAXSIM output.

        Uses vectorized sim.calculate() calls (one per variable, not per row)
        and builds the output DataFrame from arrays directly.

        ``rebate_free_sim_factory`` lazily builds a twin sim with the
        one-time state rebate variables zeroed; the srebate output is the
        state_income_tax difference between the twin and the actual sim.
        """
        input_df = self._ensure_required_columns(input_df)
        pe_to_taxsim = self.mappings["policyengine_to_taxsim"]
        years = sorted(set(input_df["year"].unique()))
        year_frames = []
        rebate_free_sim = None

        for year in tqdm(years, desc="Processing years"):
            year_str = str(year)
            year_int = int(year)
            year_mask = input_df["year"] == year
            year_data = input_df[year_mask]
            n = len(year_data)

            if n == 0:
                continue

            # Pre-compute state codes for all rows in this year (vectorized).
            # state_codes are the simulated states (Texas for state 0); the
            # output echoes the input number, so state 0 stays 0 as in TAXSIM.
            state_numbers = year_data["state"].values
            state_codes = np.array(
                [get_calculation_state_code(s) for s in state_numbers]
            )
            state_initials = np.char.lower(state_codes)
            output_state_numbers = np.array(
                [validate_state_number(s) for s in state_numbers]
            )

            # Start building the result columns
            columns: Dict[str, np.ndarray] = {
                "taxsimid": year_data["taxsimid"].values,
                "year": np.full(n, year_int),
                "state": output_state_numbers,
            }

            # Determine which taxsim vars to compute based on idtl values
            idtl_values = year_data["idtl"].values
            unique_idtls = set(idtl_values)

            # Pre-compute which taxsim vars are needed for any row in this year
            vars_to_compute = {}
            for taxsim_var, mapping in pe_to_taxsim.items():
                if not mapping.get("implemented", False):
                    continue
                if taxsim_var in ["taxsimid", "year", "state"]:
                    continue

                pe_var = mapping.get("variable", "")
                if pe_var in ["taxsimid", "get_year", "get_state_code"]:
                    continue

                # Check if any idtl level in this year needs this variable
                idtl_entries = mapping.get("idtl", [])
                needed_for_idtls = set()
                for entry in idtl_entries:
                    for idtl_val in entry.values():
                        if idtl_val in unique_idtls:
                            needed_for_idtls.add(idtl_val)

                if not needed_for_idtls:
                    continue

                vars_to_compute[taxsim_var] = {
                    "mapping": mapping,
                    "needed_for_idtls": needed_for_idtls,
                }

            # Compute all needed variables vectorized
            for taxsim_var, info in vars_to_compute.items():
                mapping = info["mapping"]
                pe_var = mapping.get("variable", "")
                variables_list = mapping.get("variables", [])
                has_state = pe_var.startswith("state_") or any(
                    v.startswith("state_") for v in variables_list
                )

                if pe_var == "na_pe":
                    # na_pe variables get 0
                    columns[taxsim_var] = np.zeros(n)
                    continue

                if pe_var == "marginal_rate_computed":
                    # Marginal rates are computed specially after this loop
                    continue

                if pe_var == "srebate_computed":
                    # srebate = state_income_tax with one-time rebates
                    # zeroed minus actual state_income_tax — exactly the
                    # amount PE netted into siitax this year (handles
                    # non-refundable caps, pooling, and floors).
                    if rebate_free_sim_factory is None:
                        columns[taxsim_var] = np.zeros(n)
                        continue
                    if rebate_free_sim is None:
                        rebate_free_sim = rebate_free_sim_factory()
                    actual_tax = self._calc_tax_unit(sim, "state_income_tax", year_str)
                    rebate_free_tax = self._calc_tax_unit(
                        rebate_free_sim, "state_income_tax", year_str
                    )
                    columns[taxsim_var] = round_float64(rebate_free_tax - actual_tax, 2)
                    continue

                try:
                    if is_output_adapter(pe_var):
                        adapter_result = calculate_output_adapter(
                            mapping,
                            state_codes,
                            lambda variable: self._calc_tax_unit(
                                sim, variable, year_str
                            ),
                            sim.tax_benefit_system.parameters(year_str),
                        )
                        if taxsim_var == "staxbc":
                            adapter_result = self._apply_de_staxbc_elected_path(
                                adapter_result, state_codes, sim, year_str
                            )
                        columns[taxsim_var] = round_float64(adapter_result, 2)
                        continue

                    if has_state_variable_mapping(mapping):
                        columns[taxsim_var] = round_float64(
                            calculate_state_mapped_output(
                                mapping,
                                state_codes,
                                lambda variable: self._calc_tax_unit(
                                    sim, variable, year_str
                                ),
                                sim.tax_benefit_system.parameters(year_str),
                            ),
                            2,
                        )
                        continue

                    if has_state:
                        # Check if unified PE variable exists (e.g., state_agi,
                        # state_eitc). These use defined_for internally so a
                        # single calculate() call returns correct per-state
                        # values without iterating over states.
                        unified_var = (
                            sim.tax_benefit_system.variables.get(pe_var)
                            if pe_var and not variables_list
                            else None
                        )
                        unified_vars_list = (
                            all(
                                sim.tax_benefit_system.variables.get(v) is not None
                                for v in variables_list
                            )
                            if variables_list
                            else False
                        )

                        if unified_var and not variables_list:
                            # Single unified state variable — one call
                            arr = self._calc_tax_unit(sim, pe_var, year_str)
                            columns[taxsim_var] = round_float64(arr, 2)

                        elif unified_vars_list:
                            # Multi-variable sum with unified state vars
                            var_sum = np.zeros(n)
                            for var in variables_list:
                                arr = self._calc_tax_unit(sim, var, year_str)
                                var_sum += arr
                            columns[taxsim_var] = round_float64(var_sum, 2)

                        else:
                            # Fallback: per-state iteration for vars without
                            # a unified PE equivalent
                            result_array = np.zeros(n)
                            unique_states = np.unique(state_initials)

                            for st in unique_states:
                                state_mask = state_initials == st

                                if variables_list:
                                    var_sum = np.zeros(n)
                                    for var_template in variables_list:
                                        resolved = get_state_specific_variable_name(
                                            var_template, st
                                        )
                                        if self._is_year_restricted_variable(
                                            resolved, year_int
                                        ):
                                            continue
                                        try:
                                            arr = self._calc_tax_unit(
                                                sim, resolved, year_str
                                            )
                                            var_sum += arr
                                        except Exception as e:
                                            if "does not exist" in str(
                                                e
                                            ) or "was not found" in str(e):
                                                if self.logs:
                                                    print(
                                                        f"Variable {resolved} not implemented, setting to 0",
                                                        file=sys.stderr,
                                                    )
                                            else:
                                                raise
                                    result_array[state_mask] = var_sum[state_mask]
                                else:
                                    resolved = get_state_specific_variable_name(
                                        pe_var, st
                                    )
                                    if self._is_year_restricted_variable(
                                        resolved, year_int
                                    ):
                                        continue
                                    try:
                                        arr = self._calc_tax_unit(
                                            sim, resolved, year_str
                                        )
                                        result_array[state_mask] = arr[state_mask]
                                    except Exception as e:
                                        if "does not exist" in str(
                                            e
                                        ) or "was not found" in str(e):
                                            if self.logs:
                                                print(
                                                    f"Variable {resolved} not implemented, setting to 0",
                                                    file=sys.stderr,
                                                )
                                        else:
                                            raise

                            columns[taxsim_var] = round_float64(result_array, 2)

                    elif variables_list:
                        # Multi-variable sum (non-state)
                        var_sum = np.zeros(n)
                        for var in variables_list:
                            arr = self._calc_tax_unit(sim, var, year_str)
                            var_sum += arr
                        columns[taxsim_var] = round_float64(var_sum, 2)

                    else:
                        # Single non-state variable
                        arr = self._calc_tax_unit(sim, pe_var, year_str)
                        columns[taxsim_var] = round_float64(arr, 2)

                except Exception as e:
                    err_msg = str(e)
                    if "does not exist" in err_msg or "was not found" in err_msg:
                        if self.logs:
                            print(
                                f"Variable {pe_var} not available for {taxsim_var}, setting to 0",
                                file=sys.stderr,
                            )
                        columns[taxsim_var] = np.zeros(n)
                    else:
                        raise RuntimeError(
                            f"Error calculating {pe_var} for {taxsim_var}: {e}"
                        ) from e

            # v40 "Total Credits" reports credits actually applied. The raw
            # sum of the state credit lists includes one-time rebates at
            # their uncapped list values (e.g. MT 2021: the full $1,250
            # rebate inflated v40 to 2,291.45 while TAXSIM reports 1,041.45
            # — taxsim #1122). TAXSIM keeps those rebates out of v40 and
            # reports them in `srebate`, so recompute v40 on the rebate-free
            # twin (which zeroes ONE_TIME_REBATE_VARIABLES) whenever it
            # exists; `srebate` continues to carry the netted rebate amount.
            if "v40" in columns and rebate_free_sim is not None:
                v40_variables = vars_to_compute["v40"]["mapping"].get("variables", [])
                rebate_free_total = np.zeros(n)
                for var in v40_variables:
                    rebate_free_total += self._calc_tax_unit(
                        rebate_free_sim, var, year_str
                    )
                columns["v40"] = round_float64(rebate_free_total, 2)

            # fiitax = income_tax, which includes NIIT (through
            # income_tax_before_refundable_credits) but not the
            # Additional Medicare Tax. AddMed is a FICA/SECA tax
            # (IRC § 3101(b)(2) / § 1401(b)(2)) and TAXSIM puts it in
            # fica and tfica, not fiitax (taxsim #416, #1225), so it is
            # reported in tfica, fica and `addmed` in every year. taxsimtest
            # builds from cd2026100817 (the bundled macOS/Linux
            # cd2026110817 among them) have the correction reported on
            # #1225; the Windows cd2026081318 still adds it to 2013-2023
            # fiitax, which is not copied
            # (tests/test_addmed_excluded_from_fiitax.py).
            if "fiitax" not in columns:
                columns["fiitax"] = round_float64(
                    self._calc_tax_unit(sim, "income_tax", year_str), 2
                )

            # Apply v22 CTC split: TAXSIM v22 reports only the
            # non-refundable CTC (capped at tax liability) for years
            # where the CTC is not fully refundable. For fully-refundable
            # years (e.g. 2021 ARPA), v22 reports the total CTC.
            if "v22" in columns:
                p = sim.tax_benefit_system.parameters(year_str)
                if not p.gov.irs.credits.ctc.refundable.fully_refundable:
                    ctc_arr = self._calc_tax_unit(sim, "ctc", year_str)
                    limiting_tax = self._calc_tax_unit(
                        sim, "ctc_limiting_tax_liability", year_str
                    )
                    columns["v22"] = round_float64(np.minimum(ctc_arr, limiting_tax), 2)

            # Compute marginal rates if any idtl level requests them
            mtr_vars = ("frate", "srate")  # ordered: stable output columns
            needs_mtr = any(v in vars_to_compute for v in mtr_vars)
            if needs_mtr:
                try:
                    mtr_results = self._compute_marginal_rates(sim, year_str, year_data)
                    for mtr_var in mtr_vars:
                        if mtr_var in vars_to_compute:
                            columns[mtr_var] = mtr_results[mtr_var]
                except Exception as e:
                    if self.logs:
                        print(
                            f"Warning: marginal rate computation failed: {e}",
                            file=sys.stderr,
                        )
                    for mtr_var in mtr_vars:
                        if mtr_var in vars_to_compute:
                            columns[mtr_var] = np.zeros(n)

            # Apply idtl filtering: mask out columns not requested by each row's idtl
            if len(unique_idtls) > 1 or 0 in unique_idtls:
                for taxsim_var, info in vars_to_compute.items():
                    if taxsim_var in columns:
                        needed_for_idtls = info["needed_for_idtls"]
                        # Zero out values for rows whose idtl doesn't need this var
                        mask = np.zeros(n, dtype=bool)
                        for idtl_val in needed_for_idtls:
                            mask |= idtl_values == idtl_val
                        if not mask.all():
                            columns[taxsim_var] = np.where(
                                mask, columns[taxsim_var], np.nan
                            )

            year_frames.append(pd.DataFrame(columns))

        if not year_frames:
            return pd.DataFrame()

        result_df = pd.concat(year_frames, ignore_index=True)

        # Drop unrequested outputs and keep identifiers even if all are missing.
        keep = result_df.notna().any() | result_df.columns.isin(IDENTIFIER_COLUMNS)
        return result_df.loc[:, keep]
