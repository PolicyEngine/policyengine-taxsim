"""Write dashboard/public/data/<year>/household_causes_<year>.json.

Each file maps a taxsimid (string, as in comparison_results_<year>.csv) to
the known causes of its TAXSIM vs PolicyEngine differences:

    {"36": [{"side": "state", "gap": 12.5, "cause": "...", "status": "fixed",
             "links": [{"label": "taxsim PR #22", "url": "https://..."}]}]}

Inputs are the audit cause ledgers (census{A..F}-ledger.jsonl and
sweep-1206/small{A..D}-ledger.jsonl). When several entries exist for the
same (year, taxsimid, side), the later ledger wins.

Links come only from references written in the ledger entries (branch names,
commit hashes, issue and PR numbers). Branches and commits resolve against a
small cache of PolicyEngine/taxsim pull requests, so the script runs offline:

    python scripts/build_household_causes.py --refresh-cache   # needs gh + ~/taxsim-src
    python scripts/build_household_causes.py [LEDGER_DIR]
"""

import argparse
import json
import re
import subprocess
from pathlib import Path
import csv

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = REPO_ROOT / "dashboard" / "public" / "data"
CACHE_PATH = Path(__file__).resolve().parent / "household_causes_links.json"
DEFAULT_LEDGER_DIR = Path("~/taxsim-discrepancy-audit/triage-1203").expanduser()
YEARS = range(2021, 2026)
LEDGERS = [f"census{c}-ledger.jsonl" for c in "ABCDEF"] + [
    f"sweep-1206/small{c}-ledger.jsonl" for c in "ABCD"
]
MAX_CAUSE_CHARS = 160

GH = "https://github.com/PolicyEngine"
TAXSIM_REPO = "PolicyEngine/taxsim"
FLOAT32_URL = f"{GH}/policyengine-core/issues/467"

# Ledger "cause" values that are category codes, not descriptions.
CAUSE_CODES = {
    "pe_float32": "PolicyEngine float32 arithmetic; a float64 rerun of PE closes the gap to under $1.",
}
# Generic codes whose evidence text needs a short prefix to read as a cause.
CODE_PREFIXES = {
    "rounding": "Rounding",
    "taxsim_bug": "TAXSIM bug",
    "pe_bug": "PolicyEngine difference",
    "dan_question": "Open question for TAXSIM",
    "emulator": "Emulator",
    "open": "Not traced",
}

# Patterns, most specific first. Each match's span is removed from the text
# before the next pattern runs, so a qualified "PE-US #10045" is not read
# again as a bare "#10045".
QUALIFIED_PATTERNS = [
    ("core", re.compile(r"policyengine-core\s*#\s*(\d+)", re.I)),
    ("peus", re.compile(r"(?:policyengine-us|pe-us)\s*#\s*(\d+)", re.I)),
    ("taxsim", re.compile(r"PolicyEngine/taxsim\s*#\s*(\d+)")),
    ("emulator_pr", re.compile(r"emulator\s*#\s*(\d+)", re.I)),
    ("emulator", re.compile(r"(?:policyengine-taxsim|pe-taxsim)\s*#\s*(\d+)", re.I)),
    ("taxsim_pr", re.compile(r"\bPR\s*#\s*(\d+)")),
]
# Sweep-ledger causes that name the fix only in words. Each pattern matches
# the cause text of exactly one fix branch (PolicyEngine/taxsim PRs #80-#106);
# causes that do not clearly match one PR get no rule.
SWEEP_CAUSE_BRANCHES = [
    (re.compile(r"^VT Child Care Contribution\b"), "fix/vt-child-care-contribution"),
    (
        re.compile(r"^CA 2022 AGI limitation threshold typo"),
        "fix/ca-2022-agi-limitation",
    ),
    (
        re.compile(r"^KS 2024-2025 exemption \$9,180 vs \$9,160"),
        "fix/ks-2024-exemption",
    ),
    (
        re.compile(r"^NY 2017-2021 household credit table 2"),
        "fix/ny-household-credit-2017-2021",
    ),
]
SWEEP_LEDGER_PREFIX = "sweep-1206/"

# Dependent age 0: the emulator now codes infants as 1 and treats age 0 as no
# qualifying child, as TAXSIM does.
AGE0 = re.compile(r"age 0|age-0|dep_age0|zero_age", re.I)
AGE0_LINK = {
    "label": "policyengine-taxsim#1539: code infants as 1; age 0 = no qualifying child",
    "url": "https://github.com/PolicyEngine/policyengine-taxsim/pull/1539",
}
BARE_ISSUE = re.compile(r"#(\d+)")
BRANCH = re.compile(r"\bfix/[A-Za-z0-9._-]*[A-Za-z0-9]")
STATUS_BRANCHES = re.compile(r"^fixed:\s*(.+)$")
COMMIT = re.compile(r"\b[0-9a-f]{7,40}\b")


def is_commit_token(token):
    """A hex token with at least one letter and one digit (not a dollar amount)."""
    return bool(re.search(r"[a-f]", token)) and bool(re.search(r"\d", token))


# ---------------------------------------------------------------- reading


def record_key(entry):
    """(year, taxsimid) for a ledger entry, from "case" or stem + id."""
    if entry.get("case"):
        _, year, taxsimid = entry["case"].split("-", 2)
        return int(year), taxsimid
    return int(entry["stem"][:4]), str(entry["id"])


def is_rounding(entry):
    """Float32 or tax-table rounding, not a rule difference."""
    return str(entry.get("status", "")) == "rounding" or str(
        entry.get("cause", "")
    ) in (
        "rounding",
        "pe_float32",
    )


def read_ledgers(ledger_dir):
    """Merged entries keyed by (year, taxsimid, side); later ledgers win."""
    merged = {}
    for name in LEDGERS:
        path = Path(ledger_dir) / name
        if not path.exists():
            print(f"warning: {path} not found, skipped")
            continue
        for line in path.read_text().splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            entry["_sweep"] = name.startswith(SWEEP_LEDGER_PREFIX)
            key = (*record_key(entry), entry["side"])
            # A rounding entry never hides a real cause on the same side
            if key in merged and is_rounding(entry) and not is_rounding(merged[key]):
                continue
            merged[key] = entry
    return merged


# ---------------------------------------------------------------- links


def status_branches(status):
    """Branches named in a "fixed: a + b" status."""
    match = STATUS_BRANCHES.match(status)
    if not match:
        return []
    return ["fix/" + b.strip() for b in match.group(1).split("+")]


def branch_pr(branch, cache):
    hits = [p for p in cache.get("taxsim_prs", []) if p["headRefName"] == branch]
    hits.sort(key=lambda p: (p.get("state") == "CLOSED", p["number"]))
    return hits[0] if hits else None


def drop_stale(text):
    """Remove notes about an old, stale label (its issue is not the cause)."""
    text = re.sub(r"\([^()]*\bstale\b[^()]*\)", " ", text, flags=re.I)
    return " ".join(
        s for s in re.split(r"(?<=\.)\s+", text) if "stale" not in s.lower()
    )


def taxsim_pr_link(number):
    return {"label": f"taxsim PR #{number}", "url": f"{GH}/taxsim/pull/{number}"}


def resolve_links(entry, cache):
    """Links for one ledger entry; only references written in the entry."""
    prs = {int(p["number"]): p for p in cache.get("taxsim_prs", [])}
    copied = {int(k): int(v) for k, v in cache.get("copied_issues", {}).items()}
    commit_prs = cache.get("commit_prs", {})

    links = []

    def add(link):
        if link and link["url"] not in {x["url"] for x in links}:
            links.append(link)

    def emulator_issue(number):
        if number in copied:
            return {
                "label": f"taxsim #{copied[number]}",
                "url": f"{GH}/taxsim/issues/{copied[number]}",
            }
        return {
            "label": f"policyengine-taxsim #{number}",
            "url": f"{GH}/policyengine-taxsim/issues/{number}",
        }

    status = str(entry.get("status", ""))
    cause = str(entry.get("cause", ""))
    text = drop_stale(
        " ".join(
            str(entry.get(k, "")) for k in ("cause", "evidence", "commit", "status")
        )
    )

    # 1. Fix branches named in the text or in a "fixed: a + b" status.
    branches = BRANCH.findall(text) + status_branches(status)
    if entry.get("_sweep"):
        branches += [b for pattern, b in SWEEP_CAUSE_BRANCHES if pattern.search(cause)]
    for branch in branches:
        pr = branch_pr(branch, cache)
        if pr:
            add(taxsim_pr_link(pr["number"]))

    # 2. Commit hashes that the cache maps to a taxsim PR.
    for token in COMMIT.findall(text):
        if not is_commit_token(token):
            continue
        for full, number in commit_prs.items():
            if full.startswith(token) or token.startswith(full):
                add(taxsim_pr_link(number))
                break

    # 3. Issue and PR numbers.
    rest = BRANCH.sub(" ", text)
    emulator_prs = set()
    for kind, pattern in QUALIFIED_PATTERNS:
        for m in pattern.finditer(rest):
            number = int(m.group(1))
            if kind == "core":
                add(
                    {
                        "label": f"policyengine-core #{number}",
                        "url": f"{GH}/policyengine-core/issues/{number}",
                    }
                )
            elif kind == "peus":
                add(
                    {
                        "label": f"policyengine-us #{number}",
                        "url": f"{GH}/policyengine-us/issues/{number}",
                    }
                )
            elif kind == "taxsim":
                if number in prs:
                    add(taxsim_pr_link(number))
                else:
                    add(
                        {
                            "label": f"taxsim #{number}",
                            "url": f"{GH}/taxsim/issues/{number}",
                        }
                    )
            elif kind == "emulator_pr":
                emulator_prs.add(number)
                add(
                    {
                        "label": f"policyengine-taxsim PR #{number}",
                        "url": f"{GH}/policyengine-taxsim/pull/{number}",
                    }
                )
            elif kind == "emulator":
                add(emulator_issue(number))
            elif kind == "taxsim_pr":
                if number in prs:
                    add(taxsim_pr_link(number))
                elif number >= 5000:
                    add(
                        {
                            "label": f"policyengine-us #{number}",
                            "url": f"{GH}/policyengine-us/issues/{number}",
                        }
                    )
                else:
                    # An unqualified PR number that is not a taxsim PR: leave the
                    # bare number for step 4, which knows emulator issue numbers.
                    continue
            rest = rest[: m.start()] + " " * (m.end() - m.start()) + rest[m.end() :]

    for m in BARE_ISSUE.finditer(rest):
        number = int(m.group(1))
        if number in emulator_prs:
            continue
        if 100 <= number < 5000:
            # policyengine-taxsim issue numbers (TAXSIM issues before the move)
            add(emulator_issue(number))
        elif number >= 5000:
            # Only policyengine-us has issue numbers this large among the repos
            # the ledgers cite.
            add(
                {
                    "label": f"policyengine-us #{number}",
                    "url": f"{GH}/policyengine-us/issues/{number}",
                }
            )
        # Numbers below 100 without a repository are ambiguous: no link.

    # 4. Dependent age 0.
    if AGE0.search(cause):
        add(AGE0_LINK)

    # 5. Float32 rounding.
    if cause == "pe_float32" or (
        "float32" in text and ("rounding" in status or "rounding" in cause)
    ):
        add({"label": "policyengine-core #467", "url": FLOAT32_URL})

    return links


# ---------------------------------------------------------------- text


def shorten(text, limit=MAX_CAUSE_CHARS):
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[: limit - 3]
    if " " in cut:
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:(") + "..."


def cause_text(entry, cache):
    cause = str(entry.get("cause", "")).strip()
    if cause in CAUSE_CODES:
        return CAUSE_CODES[cause]
    if cause and " " not in cause:
        # A category code (taxsim_bug, rounding, ...). A "fixed: <branch>" status
        # names the fix: its PR title states the cause.
        titles = [
            pr["title"]
            for b in status_branches(str(entry.get("status", "")))
            if (pr := branch_pr(b, cache))
        ]
        if titles:
            return shorten("; ".join(titles))
        # Otherwise the evidence describes it, less its branch/commit clause.
        evidence = str(entry.get("evidence", ""))
        evidence = "; ".join(
            part for part in evidence.split("; ") if not re.match(r"branch fix/", part)
        ).strip()
        if not evidence:
            return cause.replace("_", " ")
        prefix = next(
            (v for k, v in CODE_PREFIXES.items() if cause.split("+")[0] == k), None
        )
        return shorten(f"{prefix}: {evidence}" if prefix else evidence)
    return shorten(cause)


def gap_of(entry):
    gap = entry.get("gap")
    try:
        return round(float(gap), 2)
    except (TypeError, ValueError):
        return None


def build_year(merged, year, cache):
    out = {}
    for (y, taxsimid, side), entry in merged.items():
        if y != year:
            continue
        out.setdefault(taxsimid, []).append(
            {
                "side": side,
                "gap": gap_of(entry),
                "cause": cause_text(entry, cache),
                "status": str(entry.get("status", "")),
                "links": resolve_links(entry, cache),
            }
        )
    for causes in out.values():
        causes.sort(key=lambda c: c["side"])  # fed before state
    return dict(sorted(out.items(), key=lambda kv: int(float(kv[0]))))


def coverage(year, causes):
    path = DATA_DIR / str(year) / f"comparison_results_{year}.csv"
    with open(path, newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["source"] == "taxsim"]
    mismatched = [r["taxsimid"] for r in rows if r["overall_match"] == "False"]
    with_cause = [i for i in mismatched if i in causes]
    with_link = [i for i in with_cause if any(c["links"] for c in causes[i])]
    return len(mismatched), len(with_cause), len(with_link)


# ---------------------------------------------------------------- cache


def run(*args, cwd=None):
    return subprocess.run(
        args, capture_output=True, text=True, check=True, cwd=cwd
    ).stdout


def refresh_cache(ledger_dir, taxsim_src):
    """Read-only GitHub and git queries; writes CACHE_PATH."""
    prs = json.loads(
        run(
            "gh",
            "pr",
            "list",
            "--repo",
            TAXSIM_REPO,
            "--state",
            "all",
            "--limit",
            "300",
            "--json",
            "number,title,headRefName,state",
        )
    )
    issues = json.loads(
        run(
            "gh",
            "issue",
            "list",
            "--repo",
            TAXSIM_REPO,
            "--state",
            "all",
            "--limit",
            "1000",
            "--json",
            "number,body",
        )
    )
    copied = {}
    for issue in issues:
        m = re.search(
            r"Copied from https://github.com/PolicyEngine/policyengine-taxsim/issues/(\d+)",
            issue.get("body") or "",
        )
        if m:
            copied[m.group(1)] = issue["number"]

    # Commits on each open or merged PR branch (beyond main), with subjects,
    # so a ledger commit that was rebased onto a PR branch still resolves.
    def git(*args):
        return run("git", "-C", str(taxsim_src), *args)

    pr_commits = {}
    for p in prs:
        if p["state"] == "CLOSED":
            continue
        ref = f"origin/{p['headRefName']}"
        try:
            log = git("log", "--format=%H\t%s", f"origin/main..{ref}")
        except subprocess.CalledProcessError:
            continue
        pr_commits[p["number"]] = [
            line.split("\t", 1) for line in log.splitlines() if "\t" in line
        ]

    tokens = set()
    for name in LEDGERS:
        path = Path(ledger_dir) / name
        if path.exists():
            tokens |= {
                t for t in COMMIT.findall(path.read_text()) if is_commit_token(t)
            }

    commit_prs = {}
    for token in sorted(tokens):
        try:
            full = git("rev-parse", "--verify", "-q", f"{token}^{{commit}}").strip()
            subject = git("log", "-1", "--format=%s", full).strip()
        except subprocess.CalledProcessError:
            continue  # not a taxsim commit (e.g. an emulator commit)
        hits = [n for n, cs in pr_commits.items() if any(h == full for h, _ in cs)]
        if not hits:
            hits = [
                n for n, cs in pr_commits.items() if any(s == subject for _, s in cs)
            ]
        if hits:
            # Stacked branches carry their base commits: the PR with the fewest
            # commits is the one that introduces the change.
            commit_prs[full[:12]] = min(hits, key=lambda n: (len(pr_commits[n]), n))

    cache = {
        "note": "Generated by scripts/build_household_causes.py --refresh-cache",
        "taxsim_prs": [
            {k: p[k] for k in ("number", "headRefName", "state", "title")}
            for p in sorted(prs, key=lambda p: p["number"])
        ],
        "copied_issues": dict(sorted(copied.items(), key=lambda kv: int(kv[0]))),
        "commit_prs": dict(sorted(commit_prs.items())),
    }
    CACHE_PATH.write_text(json.dumps(cache, indent=1) + "\n")
    print(
        f"wrote {CACHE_PATH}: {len(prs)} PRs, {len(copied)} copied issues, {len(commit_prs)} commits"
    )


# ---------------------------------------------------------------- main


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("ledger_dir", nargs="?", default=str(DEFAULT_LEDGER_DIR))
    parser.add_argument(
        "--refresh-cache",
        action="store_true",
        help="rebuild the PR/issue cache with gh and the taxsim clone",
    )
    parser.add_argument("--taxsim-src", default=str(Path("~/taxsim-src").expanduser()))
    args = parser.parse_args(argv)

    if args.refresh_cache:
        refresh_cache(args.ledger_dir, args.taxsim_src)
    cache = json.loads(CACHE_PATH.read_text()) if CACHE_PATH.exists() else {}

    merged = read_ledgers(args.ledger_dir)
    for year in YEARS:
        causes = build_year(merged, year, cache)
        path = DATA_DIR / str(year) / f"household_causes_{year}.json"
        path.write_text(json.dumps(causes, indent=1, ensure_ascii=False) + "\n")
        n, with_cause, with_link = coverage(year, causes)
        print(
            f"{year}: {len(causes)} households with causes; "
            f"{with_cause}/{n} mismatched households have a cause, {with_link} with a link"
        )


if __name__ == "__main__":
    main()
