"""Runner that stitches PolicyEngine (2021+) and TAXSIM (pre-2021) results."""

import logging
import re

import numpy as np
import pandas as pd

from ..core.output_dtypes import (
    IDENTIFIER_COLUMNS,
    identifiers_as_integers,
)
from ..core.utils import STATE_MAPPING, normalize_idtl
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

    @staticmethod
    def _taxsim_batches(records: pd.DataFrame) -> list[pd.DataFrame]:
        """Split TAXSIM's records into the files to send, one run for each.

        Without ``idtl`` 5 that is a single file in the caller's order.
        """
        if "idtl" not in records:
            return [records]
        report = records["idtl"].eq(5).to_numpy(dtype=bool)
        batches = [] if report.all() else [records[~report]]

        # For idtl 5 TAXSIM writes text. Ask for the same detail as CSV columns
        # (idtl 2): the caller writes the text from them, as it does for
        # PolicyEngine rows. The bundled build can carry amounts from one
        # record to the next, so each report gets a run of its own, also each
        # state of an all-state record.
        for position in np.flatnonzero(report):
            record = records.iloc[[position]].assign(idtl=2)
            if StitchedRunner._all_states(record).all():
                batches += [record.assign(state=state) for state in STATE_MAPPING]
            else:
                batches.append(record)
        return batches

    @staticmethod
    def _all_states(records: pd.DataFrame) -> np.ndarray:
        """Which records ask for every state (``state`` -1); a blank doesn't."""
        if "state" not in records:
            return np.zeros(len(records), dtype=bool)
        states = pd.to_numeric(records["state"], errors="coerce")
        return states.eq(-1).to_numpy(dtype=bool, na_value=False)

    def _run_taxsim_batch(
        self, batch: pd.DataFrame, show_progress: bool, report: bool = False
    ):
        """Run one file and check that it answers exactly its own records.

        The answer to a ``report`` (``idtl`` 5) must also name its state.
        """
        result = self._make_taxsim_runner(batch).run(show_progress=show_progress)
        rows = np.where(self._all_states(batch), len(STATE_MAPPING), 1)
        backend = "RemoteTaxsimRunner" if self.use_remote_taxsim else "TaxsimRunner"
        row_count = f"{backend} returned {len(result)} rows for {len(batch)} inputs"
        if len(result) != rows.sum():
            raise BackendRowCountError(f"{row_count}, expected {rows.sum()}")
        if "taxsimid" not in result:
            raise ValueError(f"{row_count} without positional record IDs")
        positions = pd.Index(batch["taxsimid"]).get_indexer(result["taxsimid"])
        if (positions < 0).any():
            raise ValueError(f"{row_count} with invalid positional record IDs")
        if not np.array_equal(np.bincount(positions, minlength=len(batch)), rows):
            raise BackendRowCountError(
                f"{row_count}, with an unexpected number of rows per record ID"
            )
        # The answer must be for the state asked for; a report without one is for 0.
        if len(batch) == 1 and (report or "state" in batch):
            asked = 0
            if "state" in batch:
                asked = pd.to_numeric(batch["state"], errors="coerce").iloc[0]
            if pd.notna(asked) and asked != -1 and (report or "state" in result):
                if "state" not in result:
                    raise ValueError(f"{row_count} without a state")
                answered = pd.to_numeric(result["state"], errors="coerce")
                if not answered.eq(asked).all():
                    raise ValueError(f"{row_count} for another state than {asked}")
        return result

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
        if "idtl" in input_df:
            input_df = input_df.assign(idtl=normalize_idtl(input_df["idtl"]))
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
            if "state" in taxsim_input:
                # A blank state is 0, as a blank idtl is; text stays as it is.
                taxsim_input = taxsim_input.assign(
                    state=normalize_idtl(taxsim_input["state"])
                )
            # The surrogate IDs restore the input order of the results.
            batches = self._taxsim_batches(taxsim_input)
            # Each report is a run of its own, after the other records.
            others = len(taxsim_input)
            if "idtl" in taxsim_input:
                others = int(taxsim_input["idtl"].ne(5).sum())
            results = [
                self._run_taxsim_batch(
                    batch,
                    show_progress and number == len(batches),
                    report=number > 1 or not others,
                )
                for number, batch in enumerate(batches, start=1)
            ]
            if len(results) == 1:
                taxsim_result = results[0]
            else:
                widest = max(results, key=lambda result: result.shape[1])
                taxsim_result = pd.concat(results, ignore_index=True)
                taxsim_result = taxsim_result[
                    [*widest.columns, *taxsim_result.columns.difference(widest.columns)]
                ]
            positions = surrogate_ids.get_indexer(taxsim_result["taxsimid"])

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
