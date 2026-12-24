from decimal import Decimal
import pandas as pd
import numpy as np
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass

try:
    from ..core.utils import get_state_code
except ImportError:
    from policyengine_taxsim.core.utils import get_state_code


@dataclass
class ComparisonConfig:
    """Configuration for tax comparison"""

    federal_tax_col: str = "fiitax"
    state_tax_col: str = "siitax"
    federal_tolerance: float = 15.0  # $15 absolute tolerance
    state_tolerance: float = 15.0  # $15 absolute tolerance
    # Optional income-scaled tolerance: a row matches within the larger of the
    # absolute tolerance and relative_tolerance times the largest available |AGI|
    # for the pair. Default 0.0 uses absolute tolerance. v10 is federal AGI.
    relative_tolerance: float = 0.0
    agi_col: str = "v10"
    # Score state tax net of one-time rebates: compare siitax + srebate on
    # each side (missing/NaN srebate treated as 0). TAXSIM includes one-time
    # rebates in siitax in the payout year and reports them in `srebate`;
    # PE books them to the liability year inside state_income_tax. Adding
    # srebate back on both sides removes this timing-convention difference
    # without changing either engine (see taxsim #1068, convention #716).
    # Federal comparison is unaffected. Composable with relative_tolerance.
    net_of_rebates: bool = False
    rebate_col: str = "srebate"
    id_col: str = "taxsimid"


@dataclass
class MismatchRecord:
    """Record of a tax calculation mismatch"""

    taxsimid: int
    tax_type: str  # "federal" or "state"
    taxsim_value: float
    policyengine_value: float
    difference: float
    state: Optional[int] = None  # For state tax mismatches


class TaxComparator:
    """Compare results between TAXSIM and PolicyEngine"""

    def __init__(
        self,
        taxsim_results: pd.DataFrame,
        policyengine_results: pd.DataFrame,
        config: ComparisonConfig = None,
    ):
        self.taxsim_results = taxsim_results.copy()
        self.policyengine_results = policyengine_results.copy()
        self.config = config or ComparisonConfig()
        self._prepare_data()

    def _prepare_data(self):
        """Prepare data for comparison"""
        # Normalize column names
        self.taxsim_results.columns = self.taxsim_results.columns.str.lower()
        self.policyengine_results.columns = (
            self.policyengine_results.columns.str.lower()
        )

        # Remove any records with NaN taxsimid from TAXSIM results (these are often artifacts)
        if self.config.id_col in self.taxsim_results.columns:
            initial_taxsim_count = len(self.taxsim_results)
            self.taxsim_results = self.taxsim_results.dropna(
                subset=[self.config.id_col]
            )
            removed_count = initial_taxsim_count - len(self.taxsim_results)
            if removed_count > 0:
                print(
                    f"Warning: Removed {removed_count} TAXSIM records with NaN {self.config.id_col}"
                )

        # Sort both DataFrames by taxsimid
        self.taxsim_results = self.taxsim_results.sort_values(
            self.config.id_col
        ).reset_index(drop=True)
        self.policyengine_results = self.policyengine_results.sort_values(
            self.config.id_col
        ).reset_index(drop=True)

        # Ensure both datasets contain the same taxsimids
        taxsim_ids = set(self.taxsim_results[self.config.id_col])
        pe_ids = set(self.policyengine_results[self.config.id_col])

        common_ids = taxsim_ids.intersection(pe_ids)
        # Keep the IDs that only one model returned, in sorted order, to report
        # next to the match rates.
        self.taxsim_only_ids = [
            i
            for i in dict.fromkeys(self.taxsim_results[self.config.id_col])
            if i not in pe_ids
        ]
        self.policyengine_only_ids = [
            i
            for i in dict.fromkeys(self.policyengine_results[self.config.id_col])
            if i not in taxsim_ids
        ]

        if self.taxsim_only_ids:
            print(
                f"Warning: {len(self.taxsim_only_ids)} {self.config.id_col}s only in TAXSIM results"
            )
        if self.policyengine_only_ids:
            print(
                f"Warning: {len(self.policyengine_only_ids)} {self.config.id_col}s only in PolicyEngine results"
            )

        # Filter both datasets to only include common IDs
        self.taxsim_results = self.taxsim_results[
            self.taxsim_results[self.config.id_col].isin(common_ids)
        ].reset_index(drop=True)
        self.policyengine_results = self.policyengine_results[
            self.policyengine_results[self.config.id_col].isin(common_ids)
        ].reset_index(drop=True)

        for name, results in (
            ("TAXSIM", self.taxsim_results),
            ("PolicyEngine", self.policyengine_results),
        ):
            if results[self.config.id_col].duplicated().any():
                raise ValueError(
                    f"Duplicate {self.config.id_col} values in {name} results for shared IDs. "
                    "Use a unique ID for each row before comparing."
                )

        print(f"Comparing {len(common_ids)} records present in both datasets")

        # Convert numeric columns to float
        for df in [self.taxsim_results, self.policyengine_results]:
            numeric_columns = df.select_dtypes(include=["number"]).columns
            for col in numeric_columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

    def _compare_tax_column(
        self, col_name: str, tolerance: float, tax_type: str
    ) -> Tuple[np.ndarray, List[MismatchRecord]]:
        """Compare a specific tax column between datasets"""
        mismatches = []

        taxsim_values = self.taxsim_results.get(col_name)
        pe_values = self.policyengine_results.get(col_name)
        missing_column = taxsim_values is None or pe_values is None
        if taxsim_values is None:
            taxsim_values = pd.Series(np.nan, index=self.taxsim_results.index)
        if pe_values is None:
            pe_values = pd.Series(np.nan, index=self.policyengine_results.index)
        taxsim_values = pd.to_numeric(taxsim_values)
        pe_values = pd.to_numeric(pe_values)

        net_of_rebates = tax_type == "state" and getattr(
            self.config, "net_of_rebates", False
        )
        taxsim_cents = self._tax_cents(
            taxsim_values, self.taxsim_results, net_of_rebates
        )
        pe_cents = self._tax_cents(pe_values, self.policyengine_results, net_of_rebates)
        if net_of_rebates:
            taxsim_values = taxsim_cents / 100
            pe_values = pe_cents / 100

        # Subtract in cents before comparing to the dollar tolerance.
        cent_pairs = np.isfinite(taxsim_cents) & np.isfinite(pe_cents)
        cent_differences = (taxsim_cents - pe_cents) / 100

        if missing_column:
            # A missing column supplies no observations to compare.
            matches = np.zeros(len(taxsim_values), dtype=bool)
        else:
            # Use the largest available absolute AGI so swapping engines
            # preserves the effective tolerance.
            eff_tol = tolerance
            max_agi = None
            rel = float(getattr(self.config, "relative_tolerance", 0.0) or 0.0)
            if rel > 0:
                for results in (self.taxsim_results, self.policyengine_results):
                    if self.config.agi_col in results.columns:
                        reported_agi = pd.to_numeric(
                            results[self.config.agi_col], errors="coerce"
                        )
                        agi_cents = self._reported_cents(reported_agi)
                        agi = (agi_cents / 100).fillna(reported_agi).abs().fillna(0)
                        agi = agi.to_numpy()
                        max_agi = agi if max_agi is None else np.maximum(max_agi, agi)
                if max_agi is not None:
                    scaled_tolerance = rel * max_agi
                    eff_tol = np.maximum(tolerance, scaled_tolerance)

            # Leave non-finite and sub-cent pairs to the ordinary comparison.
            # Two missing values are not a match: neither model gave a tax.
            matches = np.isclose(
                np.where(cent_pairs, cent_differences, taxsim_values),
                np.where(cent_pairs, 0.0, pe_values),
                atol=eff_tol,
                rtol=0.0,
                equal_nan=False,
            )

            if max_agi is not None:
                # Float multiplication can move a cent-valued cutoff either way.
                # Recheck nearby cases without relaxing the configured tolerance.
                absolute_difference = cent_differences.abs()
                near_relative_cutoff = (
                    cent_pairs
                    & (absolute_difference > tolerance)
                    & np.isfinite(scaled_tolerance)
                    & np.isclose(
                        absolute_difference,
                        scaled_tolerance,
                        rtol=4 * np.finfo(float).eps,
                        atol=0.0,
                    )
                )
                relative_cents = Decimal(str(rel)) * 100
                for i in np.flatnonzero(near_relative_cutoff):
                    difference = abs(int(taxsim_cents.iat[i]) - int(pe_cents.iat[i]))
                    matches[i] = difference <= relative_cents * Decimal(str(max_agi[i]))

        # Collect mismatches
        for i, is_match in enumerate(matches):
            if not is_match:
                taxsim_val = taxsim_values.iloc[i]
                pe_val = pe_values.iloc[i]

                # A mixed numeric row can round integer IDs to float64.
                mismatch = MismatchRecord(
                    taxsimid=self.taxsim_results[self.config.id_col].iloc[i],
                    tax_type=tax_type,
                    taxsim_value=taxsim_val,
                    policyengine_value=pe_val,
                    difference=(
                        cent_differences.iat[i]
                        if cent_pairs.iat[i]
                        else taxsim_val - pe_val
                    ),
                )

                # Add state info for both federal and state tax mismatches
                if "state" in self.taxsim_results.columns:
                    state = self.taxsim_results["state"].iloc[i]
                    if pd.notna(state):
                        mismatch.state = state

                mismatches.append(mismatch)

        return matches, mismatches

    def _tax_cents(
        self, tax_values: pd.Series, df: pd.DataFrame, net_of_rebates: bool
    ) -> pd.Series:
        """Return cents where the comparison uses cent precision."""
        if net_of_rebates:
            dollars = tax_values.astype(float) + self._rebate_values(df)
            return (dollars * 100).round()
        return self._reported_cents(tax_values)

    @staticmethod
    def _reported_cents(values: pd.Series) -> pd.Series:
        """Recover cent amounts that round-trip through their reported dtype."""
        cents = (values.astype(float) * 100).round()
        reconstructed = cents / 100
        if pd.api.types.is_float_dtype(values.dtype):
            reconstructed = reconstructed.astype(values.dtype)
        return cents.where(reconstructed.eq(values))

    def _rebate_values(self, df: pd.DataFrame) -> pd.Series:
        """One-time rebate column as a numeric Series (missing/NaN -> 0)."""
        rebate_col = getattr(self.config, "rebate_col", "srebate")
        if rebate_col in df.columns:
            return pd.to_numeric(df[rebate_col], errors="coerce").fillna(0.0)
        return pd.Series(0.0, index=df.index)

    def compare(self) -> "ComparisonResults":
        """Perform full comparison between TAXSIM and PolicyEngine results"""
        print("Comparing TAXSIM and PolicyEngine results")

        # Compare federal taxes
        federal_matches, federal_mismatches = self._compare_tax_column(
            self.config.federal_tax_col, self.config.federal_tolerance, "federal"
        )

        # Compare state taxes
        state_matches, state_mismatches = self._compare_tax_column(
            self.config.state_tax_col, self.config.state_tolerance, "state"
        )

        return ComparisonResults(
            total_records=len(self.taxsim_results),
            federal_matches=federal_matches,
            federal_mismatches=federal_mismatches,
            state_matches=state_matches,
            state_mismatches=state_mismatches,
            config=self.config,
            taxsim_results=self.taxsim_results,
            policyengine_results=self.policyengine_results,
            taxsim_only_ids=self.taxsim_only_ids,
            policyengine_only_ids=self.policyengine_only_ids,
        )


class ComparisonResults:
    """Results of tax calculation comparison"""

    def __init__(
        self,
        total_records: int,
        federal_matches: np.ndarray,
        federal_mismatches: List[MismatchRecord],
        state_matches: np.ndarray,
        state_mismatches: List[MismatchRecord],
        config: ComparisonConfig,
        taxsim_results: pd.DataFrame = None,
        policyengine_results: pd.DataFrame = None,
        taxsim_only_ids: Optional[List] = None,
        policyengine_only_ids: Optional[List] = None,
    ):
        # Households that both models returned; the match rates' denominator.
        self.total_records = total_records
        self.federal_matches = federal_matches
        self.federal_mismatches = federal_mismatches
        self.state_matches = state_matches
        self.state_mismatches = state_mismatches
        self.config = config
        self.taxsim_results = taxsim_results
        self.policyengine_results = policyengine_results
        # Households that only one model returned; not in total_records.
        self.taxsim_only_ids = taxsim_only_ids or []
        self.policyengine_only_ids = policyengine_only_ids or []

    @property
    def federal_match_count(self) -> int:
        """Number of federal tax matches"""
        return int(self.federal_matches.sum()) if len(self.federal_matches) > 0 else 0

    @property
    def federal_match_percentage(self) -> float:
        """Percentage of federal tax matches"""
        if self.total_records == 0:
            return 0.0
        return (self.federal_match_count / self.total_records) * 100

    @property
    def state_match_count(self) -> int:
        """Number of state tax matches"""
        return int(self.state_matches.sum()) if len(self.state_matches) > 0 else 0

    @property
    def state_match_percentage(self) -> float:
        """Percentage of state tax matches"""
        if self.total_records == 0:
            return 0.0
        return (self.state_match_count / self.total_records) * 100

    def save_mismatches(
        self, output_dir: Path, input_data: pd.DataFrame = None, year: int = None
    ):
        """Save detailed mismatch information to CSV files"""
        output_dir = Path(output_dir)
        output_dir.mkdir(exist_ok=True)

        year_suffix = f"_{year}" if year else ""

        # Save federal mismatches
        if self.federal_mismatches:
            federal_df = self._create_mismatch_dataframe(
                self.federal_mismatches, input_data
            )
            federal_path = output_dir / f"federal_mismatches{year_suffix}.csv"
            federal_df.to_csv(federal_path, index=False)
            print(
                f"Saved {len(self.federal_mismatches)} federal tax mismatches to: {federal_path}"
            )

        # Save state mismatches
        if self.state_mismatches:
            state_df = self._create_mismatch_dataframe(
                self.state_mismatches, input_data
            )
            state_path = output_dir / f"state_mismatches{year_suffix}.csv"
            state_df.to_csv(state_path, index=False)
            print(
                f"Saved {len(self.state_mismatches)} state tax mismatches to: {state_path}"
            )

    def save_consolidated_results(
        self, output_dir: Path, input_data: pd.DataFrame = None, year: int = None
    ):
        """Save consolidated comparison results with both matches and mismatches in a single CSV"""
        output_dir = Path(output_dir)
        output_dir.mkdir(exist_ok=True)

        year_suffix = f"_{year}" if year else ""

        if self.taxsim_results is None or self.policyengine_results is None:
            print(
                "Error: Cannot save consolidated results without original result dataframes"
            )
            return

        # Create consolidated dataframe with 2 rows per record
        consolidated_rows = []

        # Get all taxsimids that we compared, in the order of taxsim_results
        # (TaxComparator sorts it by ID). A set would iterate in hash order.
        taxsim_ids = list(dict.fromkeys(self.taxsim_results[self.config.id_col]))

        # Create mismatch lookup sets for quick checking
        federal_mismatch_ids = {m.taxsimid for m in self.federal_mismatches}
        state_mismatch_ids = {m.taxsimid for m in self.state_mismatches}

        for taxsim_id in taxsim_ids:
            # Get the records for this ID
            taxsim_record = self.taxsim_results[
                self.taxsim_results[self.config.id_col] == taxsim_id
            ].iloc[0]
            pe_record = self.policyengine_results[
                self.policyengine_results[self.config.id_col] == taxsim_id
            ].iloc[0]

            # Get input data for this record if available
            input_record = None
            if input_data is not None:
                input_matches = input_data[input_data[self.config.id_col] == taxsim_id]
                if len(input_matches) > 0:
                    input_record = input_matches.iloc[0]

            # Determine match status
            federal_match = taxsim_id not in federal_mismatch_ids
            state_match = taxsim_id not in state_mismatch_ids

            for source, record in (
                ("taxsim", taxsim_record),
                ("policyengine", pe_record),
            ):
                row = self._create_consolidated_row(
                    record, input_record, source, federal_match, state_match
                )
                # Both input and result rows can contain rounded IDs.
                row[self.config.id_col] = taxsim_id
                consolidated_rows.append(row)

        # Create DataFrame and save
        consolidated_df = pd.DataFrame(consolidated_rows)
        consolidated_path = output_dir / f"comparison_results{year_suffix}.csv"
        consolidated_df.to_csv(consolidated_path, index=False)

        print(
            f"Saved consolidated comparison results ({len(consolidated_rows)} rows for {len(taxsim_ids)} records) to: {consolidated_path}"
        )

    def _create_consolidated_row(
        self,
        result_record: pd.Series,
        input_record: pd.Series = None,
        source: str = "taxsim",
        federal_match: bool = True,
        state_match: bool = True,
    ) -> dict:
        """Create a single row for the consolidated output with shared column names"""
        row = {}

        # Add input data columns if available (these should be identical for both rows)
        if input_record is not None:
            for col in input_record.index:
                row[col] = input_record[col]

        # Add state code column based on numeric state value; blank for state 0
        # (no state tax), which must not be counted under any real state.
        if "state" in row:
            row["state_code"] = get_state_code(row["state"])
        elif "state" in result_record.index:
            row["state_code"] = get_state_code(result_record["state"])

        # Add source identifier and match status
        row["source"] = source
        row["federal_match"] = federal_match
        row["state_match"] = state_match
        row["overall_match"] = federal_match and state_match

        # Add all result columns from the source (without prefixes)
        for col in result_record.index:
            # Only add columns that aren't already in the row (from input data)
            if col not in row:
                row[col] = result_record[col]

        return row

    def _create_mismatch_dataframe(
        self, mismatches: List[MismatchRecord], input_data: pd.DataFrame = None
    ) -> pd.DataFrame:
        """Create DataFrame from mismatch records with input data and comparison values at the end"""

        if not mismatches:
            return pd.DataFrame()

        # Start with input data if provided
        if input_data is not None:
            # Get taxsimids of mismatches
            mismatch_ids = [m.taxsimid for m in mismatches]

            # Filter input data to only mismatch records
            result_df = input_data[input_data["taxsimid"].isin(mismatch_ids)].copy()

            # Create a mapping from taxsimid to mismatch data
            mismatch_map = {m.taxsimid: m for m in mismatches}

            # Add comparison columns at the end
            tax_type = mismatches[0].tax_type  # All mismatches should be same type
            if tax_type == "federal":
                result_df["taxsim_federal_tax"] = result_df["taxsimid"].map(
                    lambda x: mismatch_map[x].taxsim_value
                )
                result_df["policyengine_federal_tax"] = result_df["taxsimid"].map(
                    lambda x: mismatch_map[x].policyengine_value
                )
                result_df["federal_difference"] = result_df["taxsimid"].map(
                    lambda x: mismatch_map[x].difference
                )
            else:  # state
                result_df["taxsim_state_tax"] = result_df["taxsimid"].map(
                    lambda x: mismatch_map[x].taxsim_value
                )
                result_df["policyengine_state_tax"] = result_df["taxsimid"].map(
                    lambda x: mismatch_map[x].policyengine_value
                )
                result_df["state_difference"] = result_df["taxsimid"].map(
                    lambda x: mismatch_map[x].difference
                )

        else:
            # Fallback to basic mismatch data if no input data provided
            mismatch_data = []
            for m in mismatches:
                record = {
                    "taxsimid": m.taxsimid,
                    "tax_type": m.tax_type,
                    "taxsim_value": m.taxsim_value,
                    "policyengine_value": m.policyengine_value,
                    "difference": m.difference,
                }
                if m.state is not None:
                    record["state"] = m.state
                mismatch_data.append(record)

            result_df = pd.DataFrame(mismatch_data)

        return result_df
