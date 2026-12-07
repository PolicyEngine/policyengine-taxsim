"""Link resolution and ledger merging for scripts/build_household_causes.py."""

import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "build_household_causes",
    Path(__file__).parents[1] / "scripts/build_household_causes.py",
)
causes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(causes)

GH = "https://github.com/PolicyEngine"

CACHE = {
    "taxsim_prs": [
        {
            "number": 7,
            "headRefName": "fix/mt-rebate-1189",
            "state": "OPEN",
            "title": "MT: rebate",
        },
        {
            "number": 22,
            "headRefName": "fix/federal-8812-eitc-agi",
            "state": "OPEN",
            "title": "Federal: 8812",
        },
        {
            "number": 46,
            "headRefName": "y2026/extend-to-2026",
            "state": "CLOSED",
            "title": "2026",
        },
        {
            "number": 97,
            "headRefName": "fix/mo-2022-tax-chart",
            "state": "OPEN",
            "title": "MO: 2022 tax chart taxes $112-$1,121 at 1.5%",
        },
        {
            "number": 98,
            "headRefName": "fix/mo-federal-tax-credits",
            "state": "OPEN",
            "title": "MO: federal tax deduction uses tax after credits",
        },
    ],
    "copied_issues": {"1483": 30, "1189": 44},
    "commit_prs": {"51b9b0e33be8": 22},
}


def urls(entry):
    return [link["url"] for link in causes.resolve_links(entry, CACHE)]


def test_branch_in_evidence_links_the_taxsim_pr():
    entry = {
        "cause": "x y",
        "evidence": "commit 5d885b8 (fix/mt-rebate-1189, PR #7)",
        "status": "fixed",
    }
    assert urls(entry) == [f"{GH}/taxsim/pull/7"]


def test_fixed_status_branches_link_each_pr():
    entry = {
        "cause": "taxsim_bug",
        "evidence": "MO-1040 instr.",
        "status": "fixed: mo-2022-tax-chart + mo-federal-tax-credits",
    }
    assert urls(entry) == [f"{GH}/taxsim/pull/97", f"{GH}/taxsim/pull/98"]


def test_commit_hash_resolves_through_the_cache():
    entry = {
        "cause": "EITC modified AGI (fixed in 51b9b0e)",
        "evidence": "",
        "status": "fixed",
    }
    assert urls(entry) == [f"{GH}/taxsim/pull/22"]


def test_unknown_commit_and_plain_numbers_give_no_link():
    entry = {
        "cause": "PE with emulator 628fa1a5",
        "evidence": "v33 TAXSIM 117099036.12",
        "status": "open",
    }
    assert urls(entry) == []


def test_old_issue_number_prefers_the_copied_taxsim_issue():
    entry = {
        "cause": "TAXSIM ACTC worksheet omits CDCC (#1483)",
        "evidence": "",
        "status": "open",
    }
    assert urls(entry) == [f"{GH}/taxsim/issues/30"]


def test_old_issue_number_without_a_copy_links_the_emulator_issue():
    entry = {
        "cause": "KS exemption (#1272: Dan agreed)",
        "evidence": "pe-taxsim #1345",
        "status": "fixed",
    }
    assert sorted(urls(entry)) == [
        f"{GH}/policyengine-taxsim/issues/1272",
        f"{GH}/policyengine-taxsim/issues/1345",
    ]


def test_policyengine_us_references():
    entry = {
        "cause": "PE-US #10045 reading; policyengine-us#11020",
        "evidence": "pe-us #10958, PR #10960 merged",
        "status": "explained",
    }
    assert urls(entry) == [
        f"{GH}/policyengine-us/issues/10045",
        f"{GH}/policyengine-us/issues/11020",
        f"{GH}/policyengine-us/issues/10958",
        f"{GH}/policyengine-us/issues/10960",
    ]


def test_qualified_taxsim_reference_and_short_pr_number():
    entry = {
        "cause": "MT rebate (PR PolicyEngine/taxsim#7, #1189)",
        "evidence": "PR #22",
        "status": "fixed",
    }
    assert urls(entry) == [
        f"{GH}/taxsim/pull/7",
        f"{GH}/taxsim/pull/22",
        f"{GH}/taxsim/issues/44",
    ]


def test_bare_small_number_is_ambiguous():
    entry = {"cause": "see #20 text", "evidence": "", "status": "convention"}
    assert urls(entry) == []


def test_emulator_pr_is_linked_once():
    entry = {
        "cause": "emulator",
        "evidence": "PE with emulator 628fa1a5 (#1541)",
        "status": "fixed by emulator #1541",
    }
    assert urls(entry) == [f"{GH}/policyengine-taxsim/pull/1541"]


def test_float32_rounding_links_the_core_issue():
    entry = {
        "cause": "pe_float32",
        "evidence": "float64 gap 0.04",
        "status": "rounding",
    }
    assert urls(entry) == [causes.FLOAT32_URL]
    entry = {
        "cause": "rounding",
        "evidence": "float32 rounding at $56M taxable income",
        "status": "open",
    }
    assert urls(entry) == [causes.FLOAT32_URL]


def test_stale_label_issue_is_not_linked():
    entry = {
        "cause": "TAXSIM ACTC omits CDCC (#1483)",
        "evidence": "ACTC differs by the CDCC. Old label eitc_phaseout_zero (#1416) is stale.",
        "status": "open",
    }
    assert urls(entry) == [f"{GH}/taxsim/issues/30"]


def test_cause_text_for_codes_and_long_causes():
    assert (
        causes.cause_text(
            {
                "cause": "taxsim_bug",
                "evidence": "MO-1040",
                "status": "fixed: mo-2022-tax-chart",
            },
            CACHE,
        )
        == "MO: 2022 tax chart taxes $112-$1,121 at 1.5%"
    )
    assert (
        causes.cause_text(
            {
                "cause": "cg_rate_amounts",
                "evidence": "TAXSIM indexed 2023 amounts; branch fix/fed-cg-rate-amounts 092df6f",
                "status": "fixed",
            },
            CACHE,
        )
        == "TAXSIM indexed 2023 amounts"
    )
    assert (
        causes.cause_text(
            {"cause": "rounding", "evidence": "AR table", "status": "open"}, CACHE
        )
        == "Rounding: AR table"
    )
    long = causes.cause_text({"cause": "word " * 60, "status": "open"}, CACHE)
    assert len(long) <= causes.MAX_CAUSE_CHARS and long.endswith("...")


def test_later_ledger_wins_and_both_key_formats(tmp_path, monkeypatch):
    (tmp_path / "sweep-1206").mkdir()
    (tmp_path / "censusA-ledger.jsonl").write_text(
        json.dumps(
            {
                "case": "dashboard-2021-36",
                "side": "state",
                "cause": "first",
                "status": "open",
            }
        )
        + "\n"
    )
    (tmp_path / "sweep-1206" / "smallA-ledger.jsonl").write_text(
        json.dumps(
            {
                "stem": "2021-AL-000",
                "id": "36",
                "side": "state",
                "cause": "second",
                "status": "fixed",
            }
        )
        + "\n"
        + json.dumps(
            {
                "stem": "2022-AL-000",
                "id": "36",
                "side": "fed",
                "cause": "other year",
                "status": "open",
            }
        )
        + "\n"
    )
    merged = causes.read_ledgers(tmp_path)
    assert merged[(2021, "36", "state")]["cause"] == "second"
    year = causes.build_year(merged, 2021, CACHE)
    assert list(year) == ["36"]
    assert year["36"][0]["cause"] == "second"


def test_age0_entries_link_the_emulator_pr():
    entry = {
        "cause": "dependent coded age 0: TAXSIM non-qualifying",
        "evidence": "",
        "status": "dan_question",
    }
    assert urls(entry) == [causes.AGE0_LINK["url"]]
    assert urls({"cause": "dep_age0_convention: x", "status": "dan_question"}) == [
        causes.AGE0_LINK["url"]
    ]


def test_sweep_cause_text_maps_to_its_fix_pr():
    cache = {
        **CACHE,
        "taxsim_prs": CACHE["taxsim_prs"]
        + [
            {
                "number": 83,
                "headRefName": "fix/vt-child-care-contribution",
                "state": "OPEN",
                "title": "VT",
            },
        ],
    }
    entry = {
        "cause": "VT Child Care Contribution 6.48 skipped by vttax22",
        "status": "fixed",
        "_sweep": True,
    }
    assert [x["url"] for x in causes.resolve_links(entry, cache)] == [
        f"{GH}/taxsim/pull/83"
    ]
    # The cause-text rules apply only to the sweep ledgers
    entry["_sweep"] = False
    assert causes.resolve_links(entry, cache) == []


def test_rounding_entry_does_not_hide_a_real_cause(tmp_path):
    (tmp_path / "sweep-1206").mkdir()
    (tmp_path / "censusA-ledger.jsonl").write_text(
        json.dumps(
            {
                "case": "dashboard-2021-36",
                "side": "state",
                "cause": "real cause",
                "status": "fixed",
            }
        )
        + "\n"
    )
    (tmp_path / "sweep-1206" / "smallA-ledger.jsonl").write_text(
        json.dumps(
            {
                "stem": "2021-AL-000",
                "id": "36",
                "side": "state",
                "cause": "pe_float32",
                "status": "rounding",
            }
        )
        + "\n"
        + json.dumps(
            {
                "stem": "2021-AL-000",
                "id": "37",
                "side": "state",
                "cause": "pe_float32",
                "status": "rounding",
            }
        )
        + "\n"
    )
    merged = causes.read_ledgers(tmp_path)
    assert merged[(2021, "36", "state")]["cause"] == "real cause"
    assert merged[(2021, "37", "state")]["cause"] == "pe_float32"
