"""CI runs every test on every system, split over two machines."""

import copy
import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
JOBS = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text("utf-8"))["jobs"]


def _load(path):
    spec = importlib.util.spec_from_file_location(Path(path).stem, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("system", ["linux", "windows", "macos"])
def test_the_serial_machine_runs_all_that_no_parallel_worker_has(system):
    splitter = _load(".github/scripts/split_tests.py")
    measured = {*splitter.PARALLEL_SECONDS, *splitter.CLI_SECONDS}
    groups = splitter.split({*measured, "tests/test_new.py"}, system)
    parallel = [path for group in groups["parallel"] for path in group]
    (serial,) = groups["serial"]
    assert serial == ["tests/", *(f"--ignore={path}" for path in parallel)]
    assert len(parallel) == len(set(parallel))
    assert set(parallel) <= measured


def test_each_system_has_both_test_jobs_on_its_own_runner():
    read = _load("scripts/generate_docs_reference.py")._test_systems_and_pythons
    systems, pythons = read(JOBS)
    assert sorted(systems) == ["macos-latest", "ubuntu-latest", "windows-latest"]
    assert pythons == ["3.11"]

    wrong = copy.deepcopy(JOBS)
    wrong["test-macos-parallel"] = wrong["test-linux-parallel"]
    with pytest.raises(ValueError, match="its own runner"):
        read(wrong)

    wrong = copy.deepcopy(JOBS)
    wrong["test"]["needs"].remove("test-windows-serial")
    with pytest.raises(ValueError, match="exactly the test jobs"):
        read(wrong)

    # The six jobs share their steps, so a job needs its own copy first.
    wrong = copy.deepcopy(JOBS)
    job = wrong["test-linux-serial"] = copy.deepcopy(wrong["test-linux-serial"])
    job["steps"][1]["with"]["python-version"] = "3.12"
    with pytest.raises(ValueError, match="same Python version once"):
        read(wrong)

    # One job without Python and another that sets it up twice.
    wrong = copy.deepcopy(JOBS)
    for name, times in {"test-linux-parallel": 0, "test-windows-parallel": 2}.items():
        job = wrong[name] = copy.deepcopy(wrong[name])
        job["steps"][1:2] = job["steps"][1:2] * times
    with pytest.raises(ValueError, match="same Python version once"):
        read(wrong)


def test_each_test_job_runs_its_own_part():
    for name in JOBS["test"]["needs"]:
        assert JOBS[name]["steps"][-1]["run"] == (
            "python .github/scripts/split_tests.py ${{ github.job }}"
        )
