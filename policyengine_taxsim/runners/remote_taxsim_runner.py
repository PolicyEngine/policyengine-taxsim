"""Runner that submits CSV to NBER's hosted TAXSIM-35 web service."""

import csv
import logging
import re
from decimal import Decimal, InvalidOperation
import numpy as np
import pandas as pd
from io import StringIO

from .base_runner import BaseTaxRunner
from .taxsim_runner import (
    TaxsimRunner,
    _CsvRecordError,
    _align_mixed_idtl_row,
    _csv_field_limit,
    _normalize_header_col,
    _parse_csv_record,
    _stamp_column_index,
    _trim_unquoted_trailing_blanks,
)
from ..core.utils import convert_taxsim32_dependent_rows

logger = logging.getLogger(__name__)

TAXSIM_URL = "https://taxsim.nber.org/taxsim35/redirect.cgi"

# Max records per HTTP request (NBER recommends ~2000)
BATCH_SIZE = 2000


class RemoteTaxsimRunner(BaseTaxRunner):
    """Submits CSV to NBER's TAXSIM-35 web service via HTTP POST."""

    REQUIRED_COLUMNS = [
        "taxsimid",
        "year",
        "state",
        "mstat",
        "page",
        "sage",
        "depx",
    ]

    DEPENDENT_AGE_COLUMNS = [f"age{i}" for i in range(1, 12)]

    INCOME_COLUMNS = [
        "pwages",
        "swages",
        "psemp",
        "ssemp",
        "dividends",
        "intrec",
        "stcg",
        "ltcg",
        "otherprop",
        "nonprop",
        "pensions",
        "gssi",
        "pui",
        "sui",
        "transfers",
        "rentpaid",
        "proptax",
        "otheritem",
        "childcare",
        "mortgage",
        "scorp",
        "idtl",
    ]

    # TAXSIM-35 option columns. Pass-through to the hosted service so callers
    # can set options such as opt1=30, opt1v=1.
    OPTION_COLUMNS = [
        "opt1",
        "opt1v",
    ]

    ALL_COLUMNS = (
        REQUIRED_COLUMNS + DEPENDENT_AGE_COLUMNS + INCOME_COLUMNS + OPTION_COLUMNS
    )

    def __init__(self, input_df: pd.DataFrame):
        super().__init__(input_df)

    def _format_input(self, df: pd.DataFrame) -> str:
        """Format DataFrame as CSV text for TAXSIM submission."""
        formatted_df = df.copy()

        convert_taxsim32_dependent_rows(formatted_df)

        # Ensure all columns exist with default values
        for col in self.ALL_COLUMNS:
            if col not in formatted_df.columns:
                formatted_df[col] = 0

        # Determine max dependents across all rows to set consistent columns
        max_depx = (
            int(formatted_df["depx"].max()) if "depx" in formatted_df.columns else 0
        )
        max_depx = min(max_depx, 11)

        # Build consistent column list
        columns = list(self.REQUIRED_COLUMNS)
        for i in range(max_depx):
            columns.append(f"age{i + 1}")
        columns.extend(self.INCOME_COLUMNS)
        columns.extend(self.OPTION_COLUMNS)

        # Build CSV
        lines = [",".join(columns)]

        depx_column = columns.index("depx")
        for row in formatted_df[columns].itertuples(index=False, name=None):
            depx = int(row[depx_column])
            values = []
            for col, val in zip(columns, row):
                if pd.isna(val):
                    val = 0
                # For age columns: set to 10 only if this row has that dependent
                if col.startswith("age") and col[3:].isdigit():
                    age_idx = int(col[3:])
                    if age_idx > depx:
                        # This row doesn't have this dependent — must be 0
                        val = 0
                    elif float(val) <= 0:
                        # Has dependent but no age specified — default to 10
                        val = 10
                values.append(str(val))
            lines.append(",".join(values))

        return "\n".join(lines) + "\n"

    def _submit_to_taxsim(self, csv_text: str) -> str:
        """POST CSV to NBER's TAXSIM-35 endpoint, return response text."""
        import urllib.request

        # Multipart form data with field name "txpydata.raw"
        boundary = "----TaxsimBoundary"
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="txpydata.raw"; '
            f'filename="txpydata.raw"\r\n'
            f"Content-Type: text/plain\r\n"
            f"\r\n"
            f"{csv_text}"
            f"\r\n--{boundary}--\r\n"
        )

        req = urllib.request.Request(
            TAXSIM_URL,
            data=body.encode("utf-8"),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )

        resp = urllib.request.urlopen(req, timeout=300)
        return resp.read().decode("utf-8")

    def _parse_response(self, response_text: str) -> pd.DataFrame:
        """Parse TAXSIM response CSV into a DataFrame."""
        text = response_text.removeprefix("\ufeff")
        lines = StringIO(text, newline="").readlines()

        header = None
        has_stamp = False
        records = []
        errors = []
        idx = 0
        n_lines = len(lines)

        with _csv_field_limit(len(text)):
            # Filter diagnostics at logical record boundaries before CSV parsing
            # so quotes inside diagnostic banners never swallow real rows, while
            # multiline quoted fields and all-asterisk Fortran overflow IDs stay
            # intact.
            while idx < n_lines:
                line = lines[idx]
                if header is None and line.startswith("\ufeff"):
                    lines[idx] = line.removeprefix("\ufeff")
                    line = lines[idx]
                stripped = line.strip()
                if not stripped:
                    idx += 1
                    continue
                if stripped.startswith("TAXSIM:"):
                    if "Abandoning" in stripped or "error" in stripped.lower():
                        errors.append(stripped)
                    idx += 1
                    continue
                if stripped.startswith("STOP"):
                    idx += 1
                    continue
                if TaxsimRunner._DEBUG_LINE.fullmatch(line):
                    idx += 1
                    continue
                if header is None:
                    if stripped.startswith("*") or "," not in stripped:
                        idx += 1
                        continue
                    try:
                        header, _, idx = _parse_csv_record(lines, idx)
                    except _CsvRecordError as error:
                        raise ValueError(
                            f"TAXSIM-35 response line {error.line_num}: {error.message}"
                        ) from error
                    has_stamp = _stamp_column_index(header) is not None
                    continue
                if stripped.startswith("*") and not re.match(r"\*+\s*,", stripped):
                    idx += 1
                    continue
                first_line = idx + 1
                try:
                    fields, quoted, next_idx = _parse_csv_record(lines, idx)
                except _CsvRecordError as error:
                    raise ValueError(
                        f"TAXSIM-35 response line {error.line_num}: {error.message}"
                    ) from error
                raw = "".join(lines[idx:next_idx])
                idx = next_idx
                if "," not in raw:
                    continue
                trimmed_fields, trimmed_quoted = fields, quoted
                if len(fields) > len(header):
                    if has_stamp:
                        trimmed_fields, trimmed_quoted = _trim_unquoted_trailing_blanks(
                            fields, quoted, len(header)
                        )
                        too_wide = len(trimmed_fields) > len(header)
                    else:
                        too_wide = any(fields[len(header) :])
                        trimmed_fields = fields[: len(header)]
                        trimmed_quoted = quoted[: len(header)]
                    if too_wide:
                        raise ValueError(
                            f"The TAXSIM record on line {first_line} has "
                            f"{len(fields)} fields, more than the header's "
                            f"{len(header)}: {raw.strip()[:200]!r}"
                        )
                records.append((raw, trimmed_fields, trimmed_quoted))

        if errors and header is None:
            raise ValueError(f"TAXSIM-35 returned errors: {'; '.join(errors)}")

        if header is None:
            raise ValueError(
                f"TAXSIM-35 returned no usable data. Response: {response_text[:500]}"
            )

        normalized_header = [
            _normalize_header_col(col).replace(".", "_") for col in header
        ]
        nonempty_names = [col for col in normalized_header if col != ""]
        if len(nonempty_names) != len(set(nonempty_names)):
            seen = set()
            duplicates = sorted(
                {col for col in nonempty_names if col in seen or seen.add(col)}
            )
            raise ValueError(
                "TAXSIM-35 response has duplicate column names after "
                f"normalization: {duplicates}"
            )

        kept = StringIO()
        writer = csv.writer(kept, lineterminator="\n", quoting=csv.QUOTE_ALL)
        writer.writerow(normalized_header)
        writer.writerows(
            _align_mixed_idtl_row(header, fields, quoted)
            for _, fields, quoted in records
        )
        kept.seek(0)
        df = pd.read_csv(kept, index_col=False, skip_blank_lines=False)
        if "taxsimid" in df.columns:
            id_idx = df.columns.get_loc("taxsimid")
            id_records = [
                (raw, [fields[id_idx] if id_idx < len(fields) else ""])
                for raw, fields, _ in records
            ]
            df["taxsimid"] = self._recover_remote_ids(df["taxsimid"], id_records)
        return df

    @staticmethod
    def _recover_remote_ids(ids: pd.Series, id_records: list) -> pd.Series:
        """Preserve exact int64 IDs whenever float parsing loses integer precision."""
        recovered = TaxsimRunner._numeric_ids(ids, id_records)
        if not pd.api.types.is_float_dtype(recovered.dtype) or recovered.empty:
            return recovered

        exact = []
        has_missing = False
        lost_precision = False
        for value, is_missing, (_, fields) in zip(
            recovered, recovered.isna(), id_records, strict=True
        ):
            if is_missing:
                has_missing = True
                exact.append(pd.NA)
                continue
            try:
                number = Decimal(fields[0])
            except InvalidOperation:
                return recovered
            if (
                not number.is_finite()
                or not -(2**63) <= number < 2**63
                or number != number.to_integral_value()
            ):
                return recovered
            if Decimal.from_float(float(value)) != number:
                lost_precision = True
            exact.append(int(number))
        if not lost_precision:
            return recovered
        dtype = "Int64" if has_missing else "int64"
        return pd.Series(exact, index=ids.index, dtype=dtype)

    @staticmethod
    def _preserve_exact_int_ids(frames: list[pd.DataFrame]) -> list[pd.DataFrame]:
        """Avoid float64 promotion when concatenating Int64 and integral-float IDs."""
        id_series = [f["taxsimid"] for f in frames if "taxsimid" in f.columns]
        has_int = any(pd.api.types.is_integer_dtype(s.dtype) for s in id_series)
        has_float = any(pd.api.types.is_float_dtype(s.dtype) for s in id_series)
        if not (has_int and has_float):
            return frames

        def _is_int64_convertible(series: pd.Series) -> bool:
            if pd.api.types.is_integer_dtype(series.dtype):
                return True
            if not pd.api.types.is_float_dtype(series.dtype):
                return False
            non_null = series.dropna().to_numpy(dtype=np.float64)
            if non_null.size == 0:
                return True
            return bool(
                np.isfinite(non_null).all()
                and np.equal(np.trunc(non_null), non_null).all()
                and (non_null >= -(2**63)).all()
                and (non_null < float(2**63)).all()
            )

        if not all(_is_int64_convertible(s) for s in id_series):
            return frames

        promoted = []
        for frame in frames:
            if "taxsimid" in frame.columns and pd.api.types.is_float_dtype(
                frame["taxsimid"].dtype
            ):
                frame = frame.copy()
                frame["taxsimid"] = frame["taxsimid"].astype("Int64")
            promoted.append(frame)
        return promoted

    @staticmethod
    def _concat_frames(frames: list[pd.DataFrame]) -> pd.DataFrame:
        """Concatenate batch responses using a deterministic widest-header order."""
        if not frames:
            return pd.DataFrame()
        for frame in frames:
            if frame.columns.has_duplicates:
                duplicates = sorted(
                    set(frame.columns[frame.columns.duplicated()].tolist())
                )
                raise ValueError(
                    f"TAXSIM-35 batch has duplicate column names: {duplicates}"
                )
        if len(frames) == 1:
            return frames[0]

        combined = pd.concat(
            RemoteTaxsimRunner._preserve_exact_int_ids(frames), ignore_index=True
        )
        widest = max(
            frames, key=lambda frame: (len(frame.columns), tuple(frame.columns))
        )
        ordered = list(widest.columns)
        seen = set(ordered)
        extras = sorted(col for col in combined.columns if col not in seen)
        return combined.loc[:, ordered + extras]

    def run(self, show_progress: bool = True, on_progress=None) -> pd.DataFrame:
        """Submit input to NBER TAXSIM-35 and return results."""
        n_records = len(self.input_df)
        logger.info("Submitting %d records to NBER TAXSIM-35", n_records)

        # Batch if needed (NBER recommends ~2000 per request)
        if n_records <= BATCH_SIZE:
            csv_text = self._format_input(self.input_df)
            response = self._submit_to_taxsim(csv_text)
            return self._parse_response(response)

        # Process in batches
        frames = []
        for i in range(0, n_records, BATCH_SIZE):
            batch = self.input_df.iloc[i : i + BATCH_SIZE]
            csv_text = self._format_input(batch)
            response = self._submit_to_taxsim(csv_text)
            frames.append(self._parse_response(response))

            if on_progress:
                on_progress(
                    len(frames),
                    (n_records + BATCH_SIZE - 1) // BATCH_SIZE,
                    min(i + BATCH_SIZE, n_records),
                    n_records,
                )

        return self._concat_frames(frames)
