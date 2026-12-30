"""Runner that stitches PolicyEngine (2021+) and TAXSIM (pre-2021) results."""

import logging
import re

import numpy as np
import pandas as pd

from ..core.output_dtypes import (
    IDENTIFIER_COLUMNS,
    identifiers_as_integers,
)
from ..core.utils import STATE_MAPPING
from .base_runner import BaseTaxRunner
from .policyengine_runner import PolicyEngineRunner

logger = logging.getLogger(__name__)


class BackendRowCountError(ValueError):
    """A backend returned the wrong number of rows for its inputs."""


class StitchedRunner(BaseTaxRunner):
    """Routes rows to PolicyEngine or TAXSIM based on tax year.

    Years >= pe_min_year (default 2021) are processed by PolicyEngineRunner.
    Earlier years are processed by TaxsimRunner (local binary) or
    RemoteTaxsimRunner (NBER web service). Results are merged and
    returned in input order. ``result_source_positions`` maps each result row
    to its input position, including rows from an all-state expansion.
    """

    PE_MIN_YEAR = 2021

    # kwargs that only PolicyEngineRunner understands
    _PE_ONLY_KWARGS = {"logs", "disable_salt", "assume_w2_wages", "scorp_treatment"}

    def __init__(
        self,
        input_df: pd.DataFrame,
        pe_min_year=None,
        use_remote_taxsim=False,
        **kwargs,
    ):
        from ..core.scorp import validate_scorp_treatment

        kwargs["scorp_treatment"] = validate_scorp_treatment(
            kwargs.get("scorp_treatment")
        )
        super().__init__(input_df)
        self.pe_min_year = pe_min_year if pe_min_year is not None else self.PE_MIN_YEAR
        self.use_remote_taxsim = use_remote_taxsim
        self._pe_kwargs = kwargs

    def _derive(self, input_df):
        return self.__class__(
            input_df,
            pe_min_year=self.pe_min_year,
            use_remote_taxsim=self.use_remote_taxsim,
            **self._pe_kwargs,
        )

    def _make_taxsim_runner(self, df):
        """Create the appropriate TAXSIM runner (local or remote)."""
        if self.use_remote_taxsim:
            from .remote_taxsim_runner import RemoteTaxsimRunner

            return RemoteTaxsimRunner(df)
        else:
            from .taxsim_runner import TaxsimRunner

            return TaxsimRunner(df)

    def _pe_mask(self) -> pd.Series:
        return self.input_df["year"].astype(int) >= self.pe_min_year

    def engine_counts(self) -> dict:
        """Number of result rows each engine computed in the last ``run()``.
        They sum to the rows it returned: one per input record, except that
        TAXSIM returns a row per state for a record whose state is -1."""
        by_policyengine = self._pe_mask().to_numpy()[self.result_source_positions]
        policyengine = int(by_policyengine.sum())
        return {
            "policyengine": policyengine,
            "taxsim": len(by_policyengine) - policyengine,
        }

    def run(self, show_progress: bool = True, on_progress=None) -> pd.DataFrame:
        self.result_source_positions = np.empty(0, dtype=np.intp)
        pe_mask = self._pe_mask()
        taxsim_mask = ~pe_mask

        # Warn if PE-only kwargs are set but some rows go to TAXSIM
        if taxsim_mask.any():
            # TAXSIM rows follow TAXSIM's own (passive) S-corp convention, so
            # only an active scorp_treatment is actually ignored there.
            active_pe_kwargs = {
                k
                for k, v in self._pe_kwargs.items()
                if k in self._PE_ONLY_KWARGS
                and v
                and not (k == "scorp_treatment" and v == "passive")
            }
            if active_pe_kwargs:
                logger.warning(
                    "%s only apply to PolicyEngine rows (year >= %d); "
                    "%d row(s) routed to TAXSIM will ignore these settings.",
                    ", ".join(sorted(active_pe_kwargs)),
                    self.pe_min_year,
                    taxsim_mask.sum(),
                )

        # Capture original positional indices so we can restore input order
        # without relying on taxsimid being unique (panel and multi-state
        # workflows legitimately reuse taxsimid).
        input_df = self.input_df.reset_index(drop=True)
        pe_subset = input_df[pe_mask.to_numpy()]
        taxsim_subset = input_df[taxsim_mask.to_numpy()]

        frames = []
        frame_positions = []

        if not pe_subset.empty:
            pe_runner = PolicyEngineRunner(pe_subset, **self._pe_kwargs)
            pe_result = pe_runner.run(
                show_progress=show_progress, on_progress=on_progress
            )
            if len(pe_result) != len(pe_subset):
                raise BackendRowCountError(
                    f"PolicyEngineRunner returned {len(pe_result)} rows "
                    f"for {len(pe_subset)} inputs"
                )
            frames.append(pe_result)
            frame_positions.append(pe_subset.index.to_numpy())

        if not taxsim_subset.empty:
            # TAXSIM echoes numbers, so send small integers that survive that echo.
            surrogate_ids = pd.RangeIndex(1, len(taxsim_subset) + 1)
            taxsim_input = taxsim_subset.assign(taxsimid=surrogate_ids)
            if "idtl" in taxsim_input:
                # For idtl 5 TAXSIM writes text, one report per record. Ask
                # for the same detail as CSV columns (idtl 2): the caller
                # writes the text from them, as it does for PolicyEngine rows.
                idtl = pd.to_numeric(taxsim_input["idtl"], errors="coerce")
                taxsim_input["idtl"] = taxsim_input["idtl"].mask(idtl.eq(5), 2)
                # TAXSIM writes the header its first record needs, so records
                # with detail go first. The surrogate IDs restore the order.
                short = ~idtl.isin([2, 5])
                taxsim_input = taxsim_input.iloc[np.argsort(short, kind="stable")]
            taxsim_runner = self._make_taxsim_runner(taxsim_input)
            taxsim_result = taxsim_runner.run(show_progress=show_progress)
            backend = "RemoteTaxsimRunner" if self.use_remote_taxsim else "TaxsimRunner"
            row_count = (
                f"{backend} returned {len(taxsim_result)} rows "
                f"for {len(taxsim_subset)} inputs"
            )
            expected_counts = np.ones(len(taxsim_subset), dtype=np.intp)
            if "state" in taxsim_subset:
                states = pd.to_numeric(taxsim_subset["state"], errors="coerce")
                expected_counts[states.eq(-1).to_numpy(dtype=bool, na_value=False)] = (
                    len(STATE_MAPPING)
                )
            if len(taxsim_result) != expected_counts.sum():
                raise BackendRowCountError(
                    f"{row_count}, expected {expected_counts.sum()}"
                )
            if "taxsimid" not in taxsim_result:
                raise ValueError(f"{row_count} without positional record IDs")
            positions = surrogate_ids.get_indexer(taxsim_result["taxsimid"])
            if (positions < 0).any():
                raise ValueError(f"{row_count} with invalid positional record IDs")
            if not np.array_equal(
                np.bincount(positions, minlength=len(taxsim_subset)), expected_counts
            ):
                raise BackendRowCountError(
                    f"{row_count}, with an unexpected number of rows per record ID"
                )

            for column in taxsim_result.columns:
                if column in IDENTIFIER_COLUMNS or column == "state_name":
                    continue
                if re.fullmatch(r"cdate-.+|cd\d{10}", column):
                    continue
                taxsim_result[column] = taxsim_result[column].astype("float64")
            frames.append(taxsim_result)
            frame_positions.append(taxsim_subset.index.to_numpy()[positions])

        if not frames:
            return pd.DataFrame(columns=self.input_df.columns)

        positions = np.concatenate(frame_positions)
        order = np.argsort(positions, kind="stable")
        self.result_source_positions = positions[order]
        result = pd.concat(frames, ignore_index=True).iloc[order].reset_index(drop=True)
        result["taxsimid"] = (
            input_df["taxsimid"].iloc[self.result_source_positions].array
        )
        return identifiers_as_integers(result)
