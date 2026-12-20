import csv
import ctypes
import errno
import io
import os
import platform
import re
import stat
import subprocess
import tempfile
import warnings
from decimal import Decimal, InvalidOperation
from pathlib import Path
from threading import Lock

import pandas as pd
from .base_runner import BaseTaxRunner
from ..core.utils import convert_taxsim32_dependents


_CSV_FIELD_LIMIT_LOCK = Lock()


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
    REQUIRED_COLUMNS = [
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
    DEPENDENT_AGE_COLUMNS = [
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
    TAXSIM32_COLUMNS = [
        "dep6",  # Number of dependents under 6
        "dep13",  # Number of dependents under 13
        "dep17",  # Number of dependents under 17 (includes under 13)
        "dep18",  # Number of dependents under 18 (includes under 17 and 13)
    ]

    # Income and deduction columns
    INCOME_COLUMNS = [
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
    OPTION_COLUMNS = [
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
        import sys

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
        formatted_df = df.copy()

        # Convert TAXSIM32 format to individual ages for each row
        for idx, row in formatted_df.iterrows():
            row_dict = row.to_dict()
            converted_row = convert_taxsim32_dependents(row_dict)
            for key, value in converted_row.items():
                formatted_df.loc[idx, key] = value

        # Ensure all columns exist with default values
        for col in self.ALL_COLUMNS:
            if col not in formatted_df.columns:
                formatted_df[col] = 0

        # Create dynamic column list based on number of dependents
        result_rows = []

        for _, row in formatted_df.iterrows():
            depx = int(row.get("depx", 0))

            # Start with required columns
            dynamic_columns = self.REQUIRED_COLUMNS.copy()

            # Add only age columns for actual dependents (up to 10 max;
            # TAXSIM-35 rejects age11 and above).
            for i in range(min(depx, 10)):
                age_col = f"age{i + 1}"
                dynamic_columns.append(age_col)

            # Add income columns (but exclude TAXSIM32 columns since TAXSIM-35 uses individual ages)
            dynamic_columns.extend(self.INCOME_COLUMNS)

            # Add option columns (opt1, opt1v) so callers can toggle
            # TAXSIM-35 behaviors via the standard TAXSIM input.
            dynamic_columns.extend(self.OPTION_COLUMNS)

            # Create row data with only needed columns
            row_data = {}
            for col in dynamic_columns:
                value = row.get(col, 0)

                # Convert dependent ages of 0 to 10 for TAXSIM compatibility
                if col.startswith("age") and col[3:].isdigit() and value <= 0:
                    value = 10

                row_data[col] = value

            result_rows.append(row_data)

        # Convert to DataFrame and store dynamic columns
        if result_rows:
            result_df = pd.DataFrame(result_rows)
            self._dynamic_columns = result_df.columns.tolist()
            return result_df
        else:
            # Fallback to all columns if no data
            return formatted_df[self.ALL_COLUMNS].copy()

    def _create_taxsim_input_file(self, df: pd.DataFrame) -> str:
        """Create properly formatted TAXSIM input file"""
        formatted_df = self._format_input_for_taxsim(df)

        # Create temporary input file
        temp_file = tempfile.NamedTemporaryFile(mode="w", suffix=".csv", delete=False)

        # Write CSV format that TAXSIM expects
        with open(temp_file.name, "w") as f:
            # Use dynamic columns if available, otherwise fall back to ALL_COLUMNS
            columns_to_use = getattr(self, "_dynamic_columns", self.ALL_COLUMNS)

            # Defensive guard: TAXSIM-35 only recognizes age1..age10. Drop any
            # higher dependent-age column so a single record with depx >= 11
            # cannot abort the entire run with STOP 901.
            columns_to_use = [
                c
                for c in columns_to_use
                if not (c.startswith("age") and c[3:].isdigit() and int(c[3:]) > 10)
            ]

            # Write header
            f.write(",".join(columns_to_use) + "\n")

            # Write data rows
            for _, row in formatted_df.iterrows():
                # Convert each value to string, handling NaN values properly
                values = []
                for col in columns_to_use:
                    val = row[col]
                    if pd.isna(val):
                        values.append(
                            "0"
                        )  # Use 0 for NaN values instead of empty string
                    else:
                        values.append(str(val))
                f.write(",".join(values) + "\n")

        return temp_file.name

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
        with _CSV_FIELD_LIMIT_LOCK:
            limit = csv.field_size_limit()
            try:
                csv.field_size_limit(max(limit, len(text)))
                return self._read_csv_records(lines)
            finally:
                csv.field_size_limit(limit)

    def _read_csv_records(self, lines: list[str]):
        # strict: an unclosed quote is an error, never a field that swallows
        # the rest of the file.
        reader = csv.reader(lines, strict=True)
        header = None
        records = []
        start = 0
        try:
            for fields in reader:
                raw = "".join(lines[start : reader.line_num])
                first_line = start + 1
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
                    header = ["taxsimid"] + fields[1:]
                    continue
                extra = fields[len(header) :]
                if any(extra):
                    raise ValueError(
                        f"The TAXSIM record on line {first_line} has "
                        f"{len(fields)} fields, more than the header's "
                        f"{len(header)}: {raw.strip()[:200]!r}"
                    )
                records.append((raw, fields[: len(header)]))
        except csv.Error as error:
            raise ValueError(
                f"TAXSIM output line {reader.line_num}: {error}"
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
        kept = io.StringIO()
        writer = csv.writer(kept, lineterminator="\n", quoting=csv.QUOTE_ALL)
        writer.writerow(header)
        writer.writerows(fields for _, fields in records)
        kept.seek(0)
        output_df = pd.read_csv(kept, index_col=False, skip_blank_lines=False)

        # The binary stamps its build date into the last header column
        # ("cdate-2025Dec24" through build 20260521, "cd2026081819" in
        # later builds). Stash it so run() can report which build
        # produced the results — a stale bundled binary looks exactly
        # like an upstream behavior change otherwise (see #1089).
        for col in output_df.columns:
            if col.startswith("cdate-"):
                self.binary_build_date = col[len("cdate-") :]
                break
            if re.fullmatch(r"cd\d{10}", col):
                self.binary_build_date = col
                break

        # Convert numeric columns
        for col in output_df.columns:
            if col == "taxsimid":
                output_df[col] = self._numeric_ids(output_df[col], records)
            elif col != "state_name":  # Keep state name as string
                output_df[col] = pd.to_numeric(output_df[col], errors="coerce")

        self._warn_unparsed_ids(output_df, records)
        return output_df

    @staticmethod
    def _numeric_ids(ids: pd.Series, records: list) -> pd.Series:
        """Keep pandas' inferred IDs unless missing values require exact recovery."""
        # read_csv can infer booleans for a column of True and False.
        ids = ids.where(~ids.map(pd.api.types.is_bool))
        numeric = pd.to_numeric(ids, errors="coerce")
        missing = numeric.isna()
        if not missing.any():
            return numeric

        # A missing ID can force float64, rounding whole numbers above 2**53.
        # Recover only IDs pandas accepted. Decimal also accepts malformed
        # tokens such as "_1", which must remain missing.
        exact = []
        for is_missing, (_, fields) in zip(missing, records, strict=True):
            if is_missing:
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
            raise Exception("No valid record found in verbose TAXSIM output")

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
            print(f"Running TAXSIM on {len(input_df)} records")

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
                print(f"Processing TAXSIM: {len(input_df)} records", end="\r")

            self._execute_taxsim(input_file, output_file)

            # Parse results
            results_df = self._parse_taxsim_output(output_file)

            if show_progress:
                build = getattr(self, "binary_build_date", "unknown")
                print(f"\nTAXSIM completed successfully (binary build {build})")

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


class TaxsimExecutionError(Exception):
    """Custom exception for TAXSIM execution errors"""

    pass
