import csv
import ctypes
import errno
import io
import os
import platform
import re
import stat
import subprocess
import sys
import tempfile
import warnings
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Lock
from typing import ClassVar

import pandas as pd

from ..core.utils import convert_taxsim32_dependents
from .base_runner import BaseTaxRunner

_CSV_FIELD_LIMIT_LOCK = Lock()


@contextmanager
def _csv_field_limit(min_size: int):
    """Hold _CSV_FIELD_LIMIT_LOCK while raising csv.field_size_limit for a parse."""
    with _CSV_FIELD_LIMIT_LOCK:
        limit = csv.field_size_limit()
        try:
            csv.field_size_limit(max(limit, min_size))
            yield
        finally:
            csv.field_size_limit(limit)


_BASIC_OUTPUT_COLUMNS = (
    "taxsimid",
    "year",
    "state",
    "fiitax",
    "siitax",
    "fica",
    "frate",
    "srate",
    "ficar",
    "tfica",
)


def _normalize_header_col(column: str) -> str:
    """Strip outer whitespace and a matching pair of double quotes."""
    col = column.strip()
    if len(col) >= 2 and col[0] == '"' and col[-1] == '"':
        col = col[1:-1].strip()
    return col


def _build_stamp_date(column: str) -> str | None:
    """Return the build date or release name from a TAXSIM stamp column.

    Recognizes ``cdate-<date>``, ``cdYYYYMMDDHH`` and release names such
    as ``taxsim_75_0_0`` and ``taxsim_75_0_0_rc_1``,
    including trailing TAXSIM parameter suffixes appended by ``out.for``
    (for example ``cd2026120313$params ratmul=1  `` or
    ``cdate-2025Aug23&params saltlim=10000  ``).
    """
    col = _normalize_header_col(column)
    cdate_match = re.match(r"cdate-([0-9A-Za-z._-]+)(?:$|[^0-9A-Za-z._-].*)", col)
    if cdate_match:
        return cdate_match.group(1)
    cd_match = re.match(r"(cd\d{10})(?:$|[^\d].*)", col)
    if cd_match:
        return cd_match.group(1)
    number = r"(?:0|[1-9][0-9]*)"
    release = re.match(rf"taxsim_{number}_{number}_{number}(?:_[a-z0-9_]+)?(?!\w)", col)
    return release.group() if release else None


class _CsvRecordError(Exception):
    """CSV syntax error carrying the exact 1-based line number where it occurred."""

    def __init__(self, line_num: int, message: str):
        super().__init__(message)
        self.line_num = line_num
        self.message = message


def _parse_csv_record(
    lines: list[str], start_idx: int
) -> tuple[list[str], list[bool], int]:
    """Parse one logical CSV record starting at ``lines[start_idx]``.

    Returns ``(fields, quoted, next_idx)``, where ``quoted[i]`` records whether
    field ``i`` was enclosed in double quotes. Handles multiline quoted fields
    as well as horizontal whitespace (spaces or tabs) immediately outside
    quoted fields at delimiter or line boundaries (for example
    ``,\\t"cd2026120313$params a=1,b=2"``, ``,"cd2026120313"  ,``, or
    ``  "3.",300``). Raises ``_CsvRecordError`` with the offending 1-based line
    number on malformed quotes.
    """
    fields: list[str] = []
    quoted: list[bool] = []
    idx = start_idx
    n = len(lines)
    line = lines[idx]
    pos = 0
    length = len(line)
    while length > 0 and line[length - 1] in "\r\n":
        length -= 1

    while True:
        probe = pos
        while probe < length and line[probe] in " \t":
            probe += 1

        if probe < length and line[probe] == '"':
            pos = probe + 1
            chars: list[str] = []
            while True:
                if pos >= len(line):
                    idx += 1
                    if idx >= n:
                        raise _CsvRecordError(n, "unexpected end of data")
                    line = lines[idx]
                    pos = 0
                    length = len(line)
                    while length > 0 and line[length - 1] in "\r\n":
                        length -= 1
                ch = line[pos]
                if ch == '"':
                    if pos + 1 < len(line) and line[pos + 1] == '"':
                        chars.append('"')
                        pos += 2
                    else:
                        pos += 1
                        break
                else:
                    chars.append(ch)
                    pos += 1
            fields.append("".join(chars))
            quoted.append(True)
            while pos < length and line[pos] in " \t":
                pos += 1
            if pos >= length:
                return fields, quoted, idx + 1
            if line[pos] == ",":
                pos += 1
                continue
            raise _CsvRecordError(idx + 1, "',' expected after '\"'")
        else:
            start = pos
            while pos < length and line[pos] != ",":
                pos += 1
            fields.append(line[start:pos])
            quoted.append(False)
            if pos >= length:
                return fields, quoted, idx + 1
            pos += 1


def _trim_unquoted_trailing_blanks(
    fields: list[str], quoted: list[bool], min_width: int
) -> tuple[list[str], list[bool]]:
    """Drop trailing empty fields (any quoting) or unquoted whitespace down to ``min_width``."""
    end = len(fields)
    while end > min_width and (
        fields[end - 1] == "" or (not quoted[end - 1] and fields[end - 1].strip() == "")
    ):
        end -= 1
    return fields[:end], quoted[:end]


def _field_quoted_flags(raw: str, expected_len: int) -> list[bool]:
    """Return per-field quotedness using csv.reader's exact quoting rule.

    Unlike ``_parse_csv_record`` (which skips leading spaces before quotes for
    padded remote headers), ``csv.reader(strict=True)`` treats a field as
    quoted only when its first character is ``"`` immediately at the start of
    the record or after a comma.
    """
    if '"' not in raw:
        return [False] * expected_len
    if raw.endswith("\r\n"):
        text = raw[:-2]
    elif raw.endswith(("\n", "\r")):
        text = raw[:-1]
    else:
        text = raw
    if not text:
        return [False] * expected_len

    fields: list[str] = []
    quoted: list[bool] = []
    pos = 0
    length = len(text)
    while True:
        if pos < length and text[pos] == '"':
            pos += 1
            chars: list[str] = []
            closed = False
            while pos < length:
                ch = text[pos]
                if ch == '"':
                    if pos + 1 < length and text[pos + 1] == '"':
                        chars.append('"')
                        pos += 2
                    else:
                        pos += 1
                        closed = True
                        break
                else:
                    chars.append(ch)
                    pos += 1
            if not closed:
                return [True] * expected_len
            fields.append("".join(chars))
            quoted.append(True)
            if pos == length:
                break
            if text[pos] == ",":
                pos += 1
                if pos == length:
                    fields.append("")
                    quoted.append(False)
                    break
                continue
            return [True] * expected_len
        comma = text.find(",", pos)
        if comma == -1:
            fields.append(text[pos:])
            quoted.append(False)
            break
        fields.append(text[pos:comma])
        quoted.append(False)
        pos = comma + 1
        if pos == length:
            fields.append("")
            quoted.append(False)
            break

    if len(fields) > expected_len:
        fields, quoted = _trim_unquoted_trailing_blanks(fields, quoted, expected_len)
    if len(fields) == expected_len:
        return quoted
    return [True] * expected_len


def _stamp_column_index(header: list[str]) -> int | None:
    """Return the stamp column index when header is a stamped extended header.

    Ignores trailing empty header fields produced by a trailing comma.
    """
    end = len(header)
    while end > 0 and header[end - 1].strip() == "":
        end -= 1
    basic_width = len(_BASIC_OUTPUT_COLUMNS)
    if (
        end > basic_width + 1
        and tuple(_normalize_header_col(col) for col in header[:basic_width])
        == _BASIC_OUTPUT_COLUMNS
        and _build_stamp_date(header[end - 1]) is not None
    ):
        return end - 1
    return None


def _align_mixed_idtl_row(
    header: list[str], fields: list[str], quoted: list[bool] | None = None
) -> list[str]:
    """Keep an idtl=0 row's trailing build-stamp value under the stamp column.

    When a batch starts with a full-detail record (idtl=2), TAXSIM sizes the
    CSV header to full width ending in its build stamp, while later basic
    records (idtl=0, or builds that emit 11-field idtl=3 rows) write only the
    10 basic values followed by the stamp value (11 fields total, possibly with
    empty or unquoted whitespace trailing fields after a trailing comma).
    Padding between fields 10 and 11 leaves the absent detail columns (v10..)
    empty instead of shifting the stamp value into v10, while preserving
    explicitly quoted whitespace fields.
    """
    stamp_index = _stamp_column_index(header)
    if stamp_index is None:
        return fields
    basic_width = len(_BASIC_OUTPUT_COLUMNS)
    flags = quoted if quoted is not None else [False] * len(fields)
    trimmed, _ = _trim_unquoted_trailing_blanks(fields, flags, basic_width + 1)
    if len(trimmed) == basic_width + 1:
        trailing = [""] * (len(header) - stamp_index - 1)
        return (
            trimmed[:basic_width]
            + [""] * (stamp_index - basic_width)
            + [trimmed[-1]]
            + trailing
        )
    return fields


def _windows_directory(get_directory) -> Path:
    size = get_directory(None, 0)
    if not size:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_unicode_buffer(size)
    length = get_directory(buffer, size)
    if not length:
        raise ctypes.WinError(ctypes.get_last_error())
    if length >= size:
        raise OSError(f"{get_directory.__name__} returned a larger directory path")
    return Path(buffer.value)


class TaxsimRunner(BaseTaxRunner):
    """Clean TAXSIMTEST executable runner"""

    # Last tax year sent to the TAXSIM executable. PolicyEngine covers later
    # years (PolicyEngine/taxsim#46): TAXSIM applies 2025 law to them, and the
    # December 2026 builds stop the whole run on a 2026 record with a
    # dependent. run() leaves later records out of the TAXSIM results.
    LAST_TAXSIM_YEAR = 2025

    # TAXSIM column definitions based on official NBER documentation
    # https://taxsim.nber.org/taxsimtest/
    REQUIRED_COLUMNS: ClassVar[list[str]] = [
        "taxsimid",  # 1. Record ID (auto-assigned if not present)
        "year",  # 2. Tax year
        "state",  # 3. State code
        "mstat",  # 4. Marital status
        "page",  # 5. Primary taxpayer age
        "sage",  # 5. Age of secondary taxpayer
        "depx",  # 6. Number of dependents
    ]

    # Dependent ages come after depx according to official docs.
    # TAXSIM-35 (taxsimtest) only recognizes age1..age10; age11 is rejected
    # with STOP 901 ("not a taxsimtest input variable").
    DEPENDENT_AGE_COLUMNS: ClassVar[list[str]] = [
        "age1",
        "age2",
        "age3",
        "age4",
        "age5",
        "age6",
        "age7",
        "age8",
        "age9",
        "age10",
    ]

    # TAXSIM32 format columns for dependent counts by age bracket
    TAXSIM32_COLUMNS: ClassVar[list[str]] = [
        "dep6",  # Number of dependents under 6
        "dep13",  # Number of dependents under 13
        "dep17",  # Number of dependents under 17 (includes under 13)
        "dep18",  # Number of dependents under 18 (includes under 17 and 13)
    ]

    # Income and deduction columns
    INCOME_COLUMNS: ClassVar[list[str]] = [
        "pwages",  # Primary wages
        "swages",  # Wage and salary income of secondary taxpayer
        "psemp",  # Primary self-employment
        "ssemp",  # Spouse self-employment
        "dividends",  # Dividend income
        "intrec",  # Interest received
        "stcg",  # Short-term capital gains
        "ltcg",  # Long-term capital gains
        "otherprop",  # Other property income
        "nonprop",  # Other non-property income
        "pensions",  # Taxable pensions
        "gssi",  # Gross social security
        "pui",  # Primary unemployment insurance
        "sui",  # Spouse unemployment insurance
        "transfers",  # Non-taxable transfers
        "rentpaid",  # Rent paid
        "proptax",  # Property taxes
        "otheritem",  # Other itemized deductions
        "childcare",  # Child care expenses
        "mortgage",  # Mortgage interest
        "scorp",  # S-Corp profits
        "pbusinc",  # Primary taxpayer's active QBI (QBID, no SSTB phaseout)
        "sbusinc",  # Spouse's active QBI
        "pprofinc",  # Primary taxpayer's SSTB self-employment income
        "sprofinc",  # Spouse's SSTB self-employment income
        "idtl",  # Output control
    ]

    # TAXSIM-35 option columns. Pass-through to the binary so callers can
    # toggle TAXSIM behaviors (e.g., opt1=30, opt1v=1 switches one-time
    # rebate timing to the liability-year convention PE uses).
    # See https://taxsim.nber.org/taxsimtest/options.html
    OPTION_COLUMNS: ClassVar[list[str]] = [
        "opt1",  # Option selector (e.g., 27 = rebate timing, 30 = PE-aligned umbrella)
        "opt1v",  # Option value
    ]

    ALL_COLUMNS = (
        REQUIRED_COLUMNS
        + DEPENDENT_AGE_COLUMNS
        + TAXSIM32_COLUMNS
        + INCOME_COLUMNS
        + OPTION_COLUMNS
    )

    def __init__(self, input_df: pd.DataFrame, taxsim_path: str | Path | None = None):
        super().__init__(input_df)
        auto_detected = taxsim_path is None or taxsim_path == ""
        if auto_detected:
            self.taxsim_path = self._detect_taxsim_executable()
        else:
            # Anchor explicit paths to the working directory at construction.
            # Windows also needs abspath to resolve drive-relative paths.
            self.taxsim_path = (
                Path(os.path.abspath(taxsim_path))
                if os.name == "nt"
                else Path(taxsim_path).absolute()
            )
        self._validate_executable(repair_permissions=auto_detected)

    def _detect_taxsim_executable(self) -> Path:
        """Detect correct TAXSIM executable based on OS"""
        system = platform.system().lower()

        if system == "darwin":
            exe_name = "taxsimtest-osx.exe"
        elif system == "windows":
            exe_name = "taxsimtest-windows.exe"
        elif system == "linux":
            exe_name = "taxsimtest-linux.exe"
        else:
            raise OSError(f"Unsupported operating system: {system}")

        # Try multiple locations in order of preference:
        search_paths = [
            # 1. Source tree (for running from a checkout)
            Path(__file__).resolve().parents[2] / "resources" / "taxsimtest" / exe_name,
            # 2. Shared data location (for pip-installed packages)
            Path(sys.prefix)
            / "share"
            / "policyengine_taxsim"
            / "taxsimtest"
            / exe_name,
            # 3. User site-packages shared data
            Path(sys.base_prefix)
            / "share"
            / "policyengine_taxsim"
            / "taxsimtest"
            / exe_name,
        ]

        # Also check virtualenv locations
        if hasattr(sys, "real_prefix"):  # virtualenv
            search_paths.append(
                Path(sys.real_prefix)
                / "share"
                / "policyengine_taxsim"
                / "taxsimtest"
                / exe_name
            )

        for taxsim_path in search_paths:
            try:
                lstat_mode = taxsim_path.lstat().st_mode
            except OSError:
                continue
            if stat.S_ISREG(lstat_mode):
                return taxsim_path
            if stat.S_ISLNK(lstat_mode):
                try:
                    resolved = taxsim_path.resolve(strict=True)
                    bundle_dir = taxsim_path.parent.resolve(strict=True)
                    if resolved.is_file() and resolved.is_relative_to(bundle_dir):
                        return taxsim_path
                except OSError:
                    continue

        # If not found, return the first path (will fail in _validate_executable with clear error)
        return search_paths[0]

    def _validate_executable(self, *, repair_permissions: bool):
        """Require a regular file and Unix execute access, repairing only the bundle."""
        try:
            mode = self.taxsim_path.stat().st_mode
        except (FileNotFoundError, NotADirectoryError):
            raise FileNotFoundError(
                f"TAXSIM executable not found at: {self.taxsim_path}"
            ) from None

        if stat.S_ISDIR(mode):
            raise IsADirectoryError(f"TAXSIM path is a directory: {self.taxsim_path}")
        if not stat.S_ISREG(mode):
            raise ValueError(f"TAXSIM path is not a regular file: {self.taxsim_path}")

        if os.name == "nt":
            return
        effective_ids = os.access in os.supports_effective_ids
        if os.access(self.taxsim_path, os.X_OK, effective_ids=effective_ids):
            return
        if repair_permissions and not mode & stat.S_IXUSR:
            self.taxsim_path.chmod(stat.S_IMODE(mode) | stat.S_IXUSR)
            if os.access(self.taxsim_path, os.X_OK, effective_ids=effective_ids):
                return

        raise PermissionError(f"TAXSIM file is not executable: {self.taxsim_path}")

    def _format_input_for_taxsim(self, df: pd.DataFrame) -> pd.DataFrame:
        """Format DataFrame for TAXSIM input requirements"""
        # The shared converter also considers age11 when identifying the input
        # format, although the executable only accepts age1 through age10.
        input_columns = df.columns.isin([*self.ALL_COLUMNS, "age11"])
        # Select by position so repeated labels cannot shift other fields.
        # Keep the last occurrence, as the original row-to-dict conversion did.
        input_df = df.loc[:, input_columns & ~df.columns.duplicated(keep="last")]
        result_rows = []
        for values in input_df.itertuples(index=False, name=None):
            # Pandas fills absent fields in mixed batches with missing values.
            # Strip them before choosing this record's dependent format.
            row = convert_taxsim32_dependents(
                {
                    col: value
                    for col, value in zip(input_df.columns, values)
                    if pd.notna(value)
                }
            )
            depx = int(row.get("depx", 0))
            age_columns = self.DEPENDENT_AGE_COLUMNS[: max(depx, 0)]
            dynamic_columns = (
                self.REQUIRED_COLUMNS
                + age_columns
                + self.INCOME_COLUMNS
                + self.OPTION_COLUMNS
            )

            row_data = {col: row.get(col, 0) for col in dynamic_columns}
            for col in age_columns:
                if row_data[col] <= 0:
                    row_data[col] = 10
            result_rows.append(row_data)

        result_df = pd.DataFrame(
            result_rows, columns=None if result_rows else self.ALL_COLUMNS
        )
        self._dynamic_columns = result_df.columns.tolist()
        return result_df

    def _create_taxsim_input_file(self, df: pd.DataFrame) -> str:
        """Create properly formatted TAXSIM input file"""
        formatted_df = self._format_input_for_taxsim(df)

        with tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False) as f:
            f.write(",".join(formatted_df.columns) + "\n")
            for row in formatted_df.itertuples(index=False, name=None):
                values = ["0" if pd.isna(value) else str(value) for value in row]
                f.write(",".join(values) + "\n")

        return f.name

    def _execute_taxsim(self, input_file: str, output_file: str):
        """Run TAXSIM with redirected input and output, capturing diagnostic stderr."""
        system = platform.system().lower()

        # Set up Windows-specific flags
        creation_flags = 0
        if system == "windows":
            if hasattr(subprocess, "CREATE_NO_WINDOW"):
                creation_flags = subprocess.CREATE_NO_WINDOW
            else:
                creation_flags = 0x00000008  # DETACHED_PROCESS

        # Set up environment to include Homebrew path on macOS
        env = os.environ.copy()
        if system == "darwin":
            # Ensure Homebrew paths are included for dynamic library resolution
            homebrew_paths = ["/opt/homebrew/bin", "/usr/local/bin"]
            current_path = env.get("PATH", "")

            # Add Homebrew paths to the beginning if not already present
            for homebrew_path in reversed(homebrew_paths):
                if homebrew_path not in current_path:
                    current_path = f"{homebrew_path}:{current_path}"

            env["PATH"] = current_path

        command = [str(self.taxsim_path)]
        if system == "windows" and self.taxsim_path.suffix.lower() in {".bat", ".cmd"}:
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                cmd = _windows_directory(kernel32.GetSystemDirectoryW) / "cmd.exe"
                env["SYSTEMROOT"] = str(
                    _windows_directory(kernel32.GetSystemWindowsDirectoryW)
                )
            except OSError as error:
                raise TaxsimExecutionError(
                    f"TAXSIM batch wrapper setup failed for {self.taxsim_path}: {error}"
                ) from error
            # Batch files need cmd.exe. Expand the quoted path once, with delayed
            # expansion and AutoRun disabled, so path characters stay literal.
            env["POLICYENGINE_TAXSIM_BATCH"] = f'"{self.taxsim_path}"'
            command = [str(cmd), "/d", "/v:off", "/c", "@%POLICYENGINE_TAXSIM_BATCH%"]

        try:
            with open(input_file, "rb") as source, open(output_file, "wb") as target:
                process = subprocess.run(
                    command,
                    check=False,
                    executable=command[0] if system == "windows" else None,
                    stdin=source,
                    stdout=target,
                    stderr=subprocess.PIPE,
                    shell=False,
                    text=True,
                    errors="replace",
                    env=env,
                    creationflags=creation_flags,
                )
        except OSError as error:
            message = f"TAXSIM execution failed for {self.taxsim_path}: {error}"
            if os.name == "posix" and error.errno == errno.ENOEXEC:
                message += ". POSIX wrappers need a shebang (for example, #!/bin/sh)."
            raise TaxsimExecutionError(message) from error

        if process.returncode != 0:
            status = f"exit code {process.returncode}"
            if os.name == "posix" and process.returncode < 0:
                status = f"signal {-process.returncode}"
            message = f"TAXSIM execution failed for {self.taxsim_path} ({status})"
            stderr = process.stderr.rstrip()
            if stderr:
                message += f"\n{stderr}"
            raise TaxsimExecutionError(message)

        return process

    # TAXSIM builds print debug lines to stdout, between the CSV rows and
    # sometimes before the header: "d" and one digit, then numbers separated
    # by spaces. The May 2026 build (20260521) prints "d2" with four integers
    # before Utah records with an elderly filer, the August build d3/d4
    # counters, the October 8 build (cd2026100817) "d1 <value>" before
    # Minnesota 2024-2025 records, the October 27 build (cd2026102718) "d1
    # <integer> <integer>" before Colorado 2021 records, and the November 8
    # build (cd2026110817) "d1" and "d2" with two decimal values before
    # Georgia 2024 records. The pattern is matched against whole CSV records,
    # and a record has commas, so it never matches one. (Option 30's state
    # debug modes, 100 plus the state code, also print namelist blocks, which
    # this parser does not read.)
    _DEBUG_LINE = re.compile(
        r"\s*d[0-9](?:\s+[-+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][-+]?[0-9]+)?)+\s*"
    )

    def _taxsim_csv_records(self, text: str):
        """Split TAXSIM CSV output into its header and data records.

        Returns the header's fields and, for each data record, its text as
        written and its fields. A quoted field that spans lines stays in one
        record. Returns None if the first meaningful record introduces
        verbose output. Drops blank records, debug lines and empty fields
        past the header's width (a trailing comma). Raises
        ValueError when anything else comes before the taxsimid header, or a
        record has a nonempty field past the header's width, a quote that
        never closes or text after a closing quote.
        """
        # A leading UTF-8 byte order mark is not part of the header.
        text = text.removeprefix("\ufeff")
        # Lines end at \n, \r\n or \r, as in the csv module and pandas.
        lines = io.StringIO(text, newline="").readlines()
        # csv.field_size_limit is process-wide. Hold the lock through the
        # last read so another runner cannot restore the limit mid-record.
        with _csv_field_limit(len(text)):
            return self._read_csv_records(lines)

    def _read_csv_records(self, lines: list[str]):
        header = None
        has_stamp = False
        records = []
        line_offset = 0
        # When the header record contains quotes, parse the complete logical
        # header record first so padded quotes (spaces/tabs outside quotes,
        # including commas inside parameter suffixes) and multiline quoted
        # headers work without reclassifying quoted text as verbose output.
        for idx, line in enumerate(lines):
            if line.startswith("\ufeff"):
                lines = list(lines)
                lines[idx] = line.removeprefix("\ufeff")
                line = lines[idx]
            if not line.strip() or self._DEBUG_LINE.fullmatch(line):
                continue
            first = line.strip()
            if first.startswith("NBER TAXSIM ") or first in (
                "Input Data:",
                "Basic Output:",
            ):
                return None
            if '"' in line:
                try:
                    header_fields, _, next_idx = _parse_csv_record(lines, idx)
                except _CsvRecordError as error:
                    raise ValueError(
                        f"TAXSIM output line {error.line_num}: {error.message}"
                    ) from error
                if not header_fields or header_fields[0].strip() != "taxsimid":
                    raise ValueError(
                        f"TAXSIM output has {first[:80]!r} before its taxsimid header"
                    )
                header = ["taxsimid"] + [
                    _normalize_header_col(col)
                    if _build_stamp_date(col) is not None
                    else col
                    for col in header_fields[1:]
                ]
                has_stamp = _stamp_column_index(header) is not None
                lines = lines[next_idx:]
                line_offset = next_idx
            break

        # strict: an unclosed quote is an error, never a field that swallows
        # the rest of the file.
        reader = csv.reader(lines, strict=True)
        start = 0
        try:
            for fields in reader:
                raw = "".join(lines[start : reader.line_num])
                first_line = line_offset + start + 1
                start = reader.line_num
                if not raw.strip() or self._DEBUG_LINE.fullmatch(raw):
                    continue
                if header is None:
                    # Only the first meaningful record can select idtl=5.
                    # A quoted CSV field may itself contain "Basic Output:".
                    first = raw.strip()
                    if first.startswith("NBER TAXSIM ") or first in (
                        "Input Data:",
                        "Basic Output:",
                    ):
                        return None
                    if not fields or fields[0].strip() != "taxsimid":
                        raise ValueError(
                            f"TAXSIM output has {first[:80]!r} before its "
                            "taxsimid header"
                        )
                    header = ["taxsimid"] + [
                        _normalize_header_col(col)
                        if _build_stamp_date(col) is not None
                        else col
                        for col in fields[1:]
                    ]
                    has_stamp = _stamp_column_index(header) is not None
                    continue
                trimmed_fields = fields
                if len(fields) > len(header):
                    if has_stamp:
                        quoted = _field_quoted_flags(raw, len(fields))
                        trimmed_fields, _ = _trim_unquoted_trailing_blanks(
                            fields, quoted, len(header)
                        )
                        too_wide = len(trimmed_fields) > len(header)
                    else:
                        too_wide = any(fields[len(header) :])
                        trimmed_fields = fields[: len(header)]
                    if too_wide:
                        raise ValueError(
                            f"The TAXSIM record on line {first_line} has "
                            f"{len(fields)} fields, more than the header's "
                            f"{len(header)}: {raw.strip()[:200]!r}"
                        )
                records.append((raw, trimmed_fields))
        except csv.Error as error:
            raise ValueError(
                f"TAXSIM output line {line_offset + reader.line_num}: {error}"
            ) from error
        if header is None:
            raise ValueError("TAXSIM output has no taxsimid header")
        return header, records

    def _parse_taxsim_output(self, output_file: str) -> pd.DataFrame:
        """Parse TAXSIM output file into DataFrame"""
        # Report this file's build only, never an earlier file's.
        vars(self).pop("binary_build_date", None)
        with open(output_file, newline="", encoding="utf-8") as stream:
            text = stream.read()
        parsed = self._taxsim_csv_records(text)
        if parsed is None:
            return self._parse_verbose_taxsim_output(text)
        header, records = parsed

        # Pandas reads the records as the csv module split them, one row
        # per record. Every field is quoted, so a whitespace-only field or
        # a carriage return stays inside its record, and no record reads
        # as a blank line. index_col=False: never let pandas turn a column
        # into the index.
        stamp_index = _stamp_column_index(header)
        kept = io.StringIO()
        writer = csv.writer(kept, lineterminator="\n", quoting=csv.QUOTE_ALL)
        writer.writerow(header)
        if stamp_index is not None:
            writer.writerows(
                _align_mixed_idtl_row(
                    header, fields, _field_quoted_flags(raw, len(fields))
                )
                for raw, fields in records
            )
        else:
            writer.writerows(fields for _, fields in records)
        kept.seek(0)
        output_df = pd.read_csv(kept, index_col=False, skip_blank_lines=False)

        # The last column names the build ("cdate-2025Dec24" or
        # "cd2026081819") or release ("taxsim_75_0_0").
        # Stash it so run() can report which build
        # produced the results — a stale bundled binary looks exactly
        # like an upstream behavior change otherwise (see #1089).
        for col in output_df.columns:
            stamp = _build_stamp_date(col)
            if stamp is not None:
                self.binary_build_date = stamp
                break

        # Convert numeric columns
        for col in output_df.columns:
            if col == "taxsimid":
                output_df[col] = self._numeric_ids(output_df[col], records)
            elif col != "state_name":  # Keep state name as string
                output_df[col] = pd.to_numeric(output_df[col], errors="coerce")

        self._warn_unparsed_ids(output_df, records)
        return output_df

    _INT64_MIN_TOKEN = re.compile(r"^-0*9223372036854775808(?:\.0*)?$")

    @staticmethod
    def _numeric_ids(ids: pd.Series, records: list) -> pd.Series:
        """Keep pandas' inferred IDs unless missing values require exact recovery."""
        # read_csv can infer booleans for a column of True and False.
        ids = ids.where(~ids.map(pd.api.types.is_bool))
        numeric = pd.to_numeric(ids, errors="coerce")
        missing = numeric.isna()
        if not missing.any():
            return numeric

        # A missing ID can force float64, rounding whole numbers above 2**53,
        # or turn the int64 minimum (-2**63) into NaN in pandas' C parser.
        # Recover IDs pandas accepted plus the exact signed int64 minimum
        # from the original token; malformed tokens like "_1" remain missing.
        exact = []
        for is_missing, (_, fields) in zip(missing, records, strict=True):
            if is_missing:
                token = fields[0].strip() if fields else ""
                if TaxsimRunner._INT64_MIN_TOKEN.fullmatch(token):
                    exact.append(-(2**63))
                else:
                    exact.append(pd.NA)
                continue
            try:
                number = Decimal(fields[0])
            except InvalidOperation:
                return numeric
            if (
                not number.is_finite()
                or not -(2**63) <= number < 2**63
                or number != number.to_integral_value()
            ):
                return numeric
            exact.append(int(number))
        return pd.Series(exact, index=ids.index, dtype="Int64")

    def _warn_unparsed_ids(self, output_df: pd.DataFrame, records: list) -> None:
        """Warn about rows whose taxsimid is not a number: a malformed record
        or a debug line this parser does not know. They stay in the output
        as rows with a missing taxsimid."""
        if "taxsimid" not in output_df.columns:
            return
        unparsed = output_df["taxsimid"].isna().to_numpy()
        if not unparsed.any():
            return
        examples = ""
        if len(records) == len(output_df):
            first = [records[i][0].rstrip("\r\n") for i in unparsed.nonzero()[0][:3]]
            examples = " First: " + "; ".join(repr(record) for record in first)
        build = getattr(self, "binary_build_date", "unknown")
        warnings.warn(
            f"{int(unparsed.sum())} of {len(output_df)} rows of TAXSIM output "
            f"(binary build {build}) have no numeric taxsimid; they are kept "
            "with a missing taxsimid. They may be debug lines from a build this "
            f"parser does not know.{examples}",
            stacklevel=3,
        )

    def _parse_verbose_taxsim_output(self, raw_output: str) -> pd.DataFrame:
        """Parse verbose TAXSIM output (idtl=5) into DataFrame"""
        lines = raw_output.strip().splitlines()
        field = re.compile(r"\s*(\d+)\.[^:]+:(.+)")

        # Find the Basic Output section only
        in_basic_output = False
        basic_output_lines = []

        for line in lines:
            if "Basic Output:" in line:
                in_basic_output = True
                continue
            elif in_basic_output and ("Marginal Rates" in line or line.strip() == ""):
                # End of basic output section when we hit marginal rates or empty line
                if "Marginal Rates" in line:
                    break
            elif in_basic_output and line.strip():
                basic_output_lines.append(line)

        # Parse the basic output section
        record = {}
        for line in basic_output_lines:
            line = line.strip()
            if not line:
                continue

            # Parse key-value pairs from the basic output
            # Format: "      1. Record ID:                12323."
            match = field.match(line)
            if match:
                field_num = int(match.group(1))
                field_value = match.group(2).strip()

                # Extract numeric value, removing state name if present
                value_match = re.search(r"([\d.-]+)", field_value)
                if value_match:
                    numeric_value = float(value_match.group(1))

                    # Map to standard TAXSIM column names (only from Basic Output section)
                    if field_num == 1:  # Record ID
                        record["taxsimid"] = numeric_value
                    elif field_num == 2:  # Year
                        record["year"] = numeric_value
                    elif field_num == 3:  # State
                        record["state"] = numeric_value
                        # Extract state name if present
                        # TAXSIM writes the name in a 20-character field
                        # ("New Jersey" and blanks), so take everything after
                        # the code, not just the first word.
                        state_match = re.search(r"(?<!\d)\d+\s+(\S.*)", field_value)
                        if state_match:
                            record["state_name"] = state_match.group(1).strip()
                    elif field_num == 4:  # Federal IIT Liability
                        record["fiitax"] = numeric_value
                    elif field_num == 5:  # State IIT Liability
                        record["siitax"] = numeric_value
                    elif field_num == 6:  # SS Payroll Tax Liability
                        record["fica"] = numeric_value

        # Now parse the Marginal Rates section
        in_marginal_rates = False
        for line in lines:
            if "Marginal Rates wrt  Earner" in line:
                in_marginal_rates = True
                continue
            elif in_marginal_rates and "Federal Tax Calculation:" in line:
                break
            elif in_marginal_rates and line.strip():
                match = field.match(line)
                if match:
                    field_num = int(match.group(1))
                    field_value = match.group(2).strip()

                    value_match = re.search(r"([\d.-]+)", field_value)
                    if value_match:
                        numeric_value = float(value_match.group(1))

                        if field_num == 7:  # Federal Marginal Rate
                            record["frate"] = numeric_value
                        elif field_num == 8:  # State Marginal Rate
                            record["srate"] = numeric_value
                        elif field_num == 9:  # Taxpayer SS Rate
                            record["ficar"] = numeric_value

        if not record:
            raise TaxsimExecutionError("No valid record found in verbose TAXSIM output")

        # Convert to DataFrame
        df = pd.DataFrame([record])

        # Ensure all numeric columns are properly typed
        for col in df.columns:
            if col != "state_name":
                df[col] = pd.to_numeric(df[col], errors="coerce")

        return df

    def run(self, show_progress: bool = True) -> pd.DataFrame:
        """
        Run TAXSIM on the input data

        Args:
            show_progress: Whether to show progress information

        Returns:
            DataFrame with TAXSIM results
        """
        input_df = self.input_df
        years = pd.to_numeric(input_df["year"], errors="coerce")
        later = years > self.LAST_TAXSIM_YEAR
        if later.any():
            print(
                f"Skipping {int(later.sum())} records after "
                f"{self.LAST_TAXSIM_YEAR}: TAXSIM does not cover those years; "
                "use PolicyEngine"
            )
            input_df = input_df[~later]
            if input_df.empty:
                return pd.DataFrame(columns=["taxsimid", "year", "state"])

        if show_progress:
            print(f"Running TAXSIM on {len(input_df)} records", file=sys.stderr)

        # Create temporary files
        input_file = None
        output_file = None

        try:
            # Create formatted input file
            input_file = self._create_taxsim_input_file(input_df)

            # Create temporary output file
            output_fd, output_file = tempfile.mkstemp(suffix=".txt")
            os.close(output_fd)  # Close file descriptor, keep filename

            # Execute TAXSIM
            if show_progress:
                print(
                    f"Processing TAXSIM: {len(input_df)} records",
                    end="\r",
                    file=sys.stderr,
                )

            self._execute_taxsim(input_file, output_file)

            # Parse results
            results_df = self._parse_taxsim_output(output_file)

            if show_progress:
                build = getattr(self, "binary_build_date", "unknown")
                print(
                    f"\nTAXSIM completed successfully (binary build {build})",
                    file=sys.stderr,
                )

            return results_df

        finally:
            # Clean up temporary files
            for temp_file in [input_file, output_file]:
                if temp_file and os.path.exists(temp_file):
                    try:
                        os.unlink(temp_file)
                    except OSError:
                        pass  # Ignore cleanup errors

    def save_results(self, output_path: str, results_df: pd.DataFrame = None):
        """Save TAXSIM results to file"""
        if results_df is None:
            results_df = self.run()

        results_df.to_csv(output_path, index=False)
        print(f"TAXSIM results saved to: {output_path}")


def default_taxsim_executable() -> Path:
    """Path of the bundled TAXSIM executable a run uses on this operating
    system (the first search location when no copy is found)."""
    # The search reads nothing from an instance.
    return TaxsimRunner._detect_taxsim_executable(None)


class TaxsimExecutionError(Exception):
    """Custom exception for TAXSIM execution errors"""
