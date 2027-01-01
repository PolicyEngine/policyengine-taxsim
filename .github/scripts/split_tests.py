"""Run one CI test job, or print all file counts with --plan (no pytest)."""

import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic

# Standalone Linux seconds, normal thread settings (Actions run 52577281815).
# Only measured files safe to run alongside other tests go here. Everything
# else, including new files, runs on the serial machine with test_performance,
# test_chunk_memory, test_taxsim_debug_output and test_deterministic_ordering.
PARALLEL_SECONDS = {
    "tests/test_addmed_excluded_from_fiitax.py": 78,
    "tests/test_assume_w2_wages.py": 176,
    "tests/test_chunk_size_option.py": 100,
    "tests/test_cli_idtl5.py": 66,
    "tests/test_dep6_under_six.py": 95,
    "tests/test_dependent_filer.py": 57,
    "tests/test_eitc_investment_income_baskets.py": 62,
    "tests/test_itemized_aggregates.py": 64,
    "tests/test_ma_taxable_income.py": 72,
    "tests/test_married_filing_separately.py": 102,
    "tests/test_md_local_tax_parity.py": 82,
    "tests/test_mn_credit_outputs.py": 67,
    "tests/test_mtr_branch_overrides.py": 125,
    "tests/test_multi_state.py": 171,
    "tests/test_nonprop_mapping.py": 219,
    "tests/test_ny_separate_payments.py": 208,
    "tests/test_or_kicker_output.py": 74,
    "tests/test_output_column_layout.py": 72,
    "tests/test_output_dtypes.py": 248,
    "tests/test_passthrough_qbid.py": 52,
    "tests/test_r_package.py": 65,
    "tests/test_state_codes.py": 54,
    "tests/test_state_output_adapters.py": 157,
    "tests/test_state_zero_salt.py": 185,
    "tests/test_student_status.py": 247,
    "tests/test_taxsim32_dependent_counts.py": 68,
    "tests/test_three_pass_disable_salt.py": 92,
    "tests/test_worked_example.py": 102,
}

# These launch another Python process that loads the model. Keep them together
# on Linux's third worker, and on the serial machine on Windows and macOS.
CLI_SECONDS = {
    "tests/test_cli_startup.py": 134,
    "tests/test_e2e.py": 195,
    "tests/test_no_network.py": 89,
    "tests/test_public_contract.py": 82,
    "tests/test_stdout_line_endings.py": 100,
}

# A worker pays for one model import. Estimate the repeated startup cost from
# 78 separate processes (106 minutes) versus one (56.5 minutes).
STARTUP = round((106 - 56.5) * 60 / 77)


def split(files, system):
    workers = [[], []]
    loads = [0, 0]
    if system == "linux":
        cli = sorted(files.intersection(CLI_SECONDS))
        workers.append(cli)
        loads.append(sum(CLI_SECONDS[path] - STARTUP for path in cli))

    # Longest first, breaking ties by path so independent jobs agree.
    def priority(path):
        return -PARALLEL_SECONDS[path], path

    for path in sorted(files.intersection(PARALLEL_SECONDS), key=priority):
        index = loads.index(min(loads))
        workers[index].append(path)
        loads[index] += PARALLEL_SECONDS[path] - STARTUP

    serial = sorted(files.difference(*workers))
    groups = [serial, *map(sorted, workers)]
    counts = Counter(path for group in groups for path in group)
    duplicates = [path for path, count in counts.items() if count > 1]
    print(
        f"{system}: {len(files)} files, {len(groups)} groups {list(map(len, groups))}, "
        f"{sum(counts.values())} placed, {len(duplicates)} duplicates",
        flush=True,
    )
    if duplicates or not all(groups):
        raise SystemExit(
            f"Invalid test split: {duplicates=}, sizes {list(map(len, groups))}"
        )
    # pytest itself looks for the serial machine's tests, so whatever it would
    # find by its own settings runs there unless another worker has the file.
    left_out = [f"--ignore={path}" for group in groups[1:] for path in group]
    return {"serial": [["tests/", *left_out]], "parallel": groups[1:]}


def run_worker(index, group):
    print(f"Worker {index}: {' '.join(group)}", flush=True)
    # Keep concurrent pytest processes from writing the same cache files.
    command = ["pytest", "-o", f"cache_dir=.pytest_cache/{index}", *group]
    start = monotonic()
    code = subprocess.run(command).returncode
    print(f"\nWorker {index}: exit {code} after {monotonic() - start:.0f}s", flush=True)
    return code


def run(groups):
    # Wait for every pytest process, even when another worker fails.
    with ThreadPoolExecutor(max_workers=len(groups)) as pool:
        results = list(pool.map(run_worker, range(len(groups)), groups))
    if any(results):
        raise SystemExit(f"pytest worker exit codes: {results}")


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: split_tests.py --plan | JOB_ID")

    # Both default pytest filename patterns, including nested directories. They
    # serve the counts and the parallel groups; see split for the other tests.
    files = {
        path.as_posix()
        for pattern in ("test_*.py", "*_test.py")
        for path in Path("tests").rglob(pattern)
        if path.is_file()
    }
    systems = ("linux", "windows", "macos")
    if sys.argv[1] == "--plan":
        for system in systems:
            split(files, system)
        return

    prefix, system, kind = sys.argv[1].split("-")
    if prefix != "test" or system not in systems:
        raise SystemExit(f"Unknown test job: {sys.argv[1]}")
    run(split(files, system)[kind])


if __name__ == "__main__":
    main()
