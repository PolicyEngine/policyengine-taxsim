"""Runner that stitches PolicyEngine (2021+) and TAXSIM (pre-2021) results."""

import logging
import re
import pandas as pd

from ..core.output_dtypes import (
    IDENTIFIER_COLUMNS,
    RATE_COLUMNS,
    identifiers_as_integers,
    round_float64,
)
from .base_runner import BaseTaxRunner
from .policyengine_runner import PolicyEngineRunner

logger = logging.getLogger(__name__)


class StitchedRunner(BaseTaxRunner):
    """Routes rows to PolicyEngine or TAXSIM based on tax year.

    Years >= pe_min_year (default 2021) are processed by PolicyEngineRunner.
    Earlier years are processed by TaxsimRunner (local binary) or
    RemoteTaxsimRunner (NBER web service). Results are merged and
    returned in the original taxsimid order.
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

    def run(self, show_progress: bool = True, on_progress=None) -> pd.DataFrame:
        import numpy as np

        years = self.input_df["year"].astype(int)
        pe_mask = years >= self.pe_min_year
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
            frames.append(
                pe_runner.run(show_progress=show_progress, on_progress=on_progress)
            )
            # PolicyEngineRunner returns rows in the order of its input.
            frame_positions.append(pe_subset.index.to_numpy())

        if not taxsim_subset.empty:
            taxsim_runner = self._make_taxsim_runner(taxsim_subset)
            taxsim_result = taxsim_runner.run(show_progress=show_progress)
            for column in taxsim_result.columns:
                if column in IDENTIFIER_COLUMNS or column == "state_name":
                    continue
                if re.fullmatch(r"cdate-.+|cd\d{10}", column):
                    continue
                decimals = 4 if column in RATE_COLUMNS else 2
                taxsim_result[column] = round_float64(taxsim_result[column], decimals)
            frames.append(taxsim_result)
            frame_positions.append(taxsim_subset.index.to_numpy())

        if not frames:
            return pd.DataFrame(columns=self.input_df.columns)

        # TAXSIM echoes IDs with a trailing decimal point (e.g. "1.").
        # Use the source dtype in both frames so neither a binary echo nor
        # a float64 concat can round an input record ID.
        for frame, positions in zip(frames, frame_positions):
            frame["taxsimid"] = input_df["taxsimid"].iloc[positions].array

        result = pd.concat(frames, ignore_index=True)
        positions = np.concatenate(frame_positions)
        result = result.iloc[np.argsort(positions, kind="mergesort")].reset_index(
            drop=True
        )
        return identifiers_as_integers(result)
