## [3.8.9] - 2027-01-02

### Fixed

- Update the dashboard to Next.js 16.5.3.


## [3.8.8] - 2027-01-01

### Changed

- Split the Python test suite across two CI machines per operating system to shorten feedback time.


## [3.8.7] - 2027-01-01

### Changed

- `PolicyEngineRunner`, and the R package with `engine = "policyengine"`, now stop with a clear message when a record's tax year is before 2015, which PolicyEngine does not cover. Before, some of these years failed with an unrelated error and others returned zero income tax. The message names the ways to have TAXSIM compute them (from 1960 for federal tax, from 1977 for state tax): `policyengine-taxsim < input.csv` and `StitchedRunner`, which work as before. A blank `state` in a file whose state column holds text counts as 0 for the years that TAXSIM computes, also beside a record with `idtl` 5.


## [3.8.6] - 2027-01-01

### Fixed

- With `idtl` 5, the report for tax years before 2021 now shows TAXSIM's detail, such as federal AGI and taxable income, where it printed 0.0. The three tax liabilities were right. A file may also hold several `idtl` 5 records from before 2021, and they no longer stop a file whose other records run without them. A blank `idtl` counts as 0, also beside records with 5.


## [3.8.5] - 2026-12-25

### Changed

- The hosted web runner installs a fixed, hashed set of packages instead of whatever is on the main branch when it is deployed.

### Fixed

- Leave email addresses out of the app's log.


## [3.8.4] - 2026-12-25

### Fixed

- The security guide now says that the hosted service writes your records to temporary files while it computes. It said that the service worked in memory.


## [3.8.3] - 2026-12-25

### Changed

- Added tests that both bundled TAXSIM and the emulator apply self-employment tax to active business income for primary taxpayers and spouses.


## [3.8.2] - 2026-12-24

### Changed

- Give TAXSIM's `gssi` to PolicyEngine US as the reported input `social_security_retirement_reported`, from which PolicyEngine US calculates `social_security_retirement`, in the batch runner, the single-household situation, the YAML test cases, the dashboard and the input guide. Results do not change.


## [3.8.1] - 2026-12-24

### Fixed

- The `compare` command prints how many households only one model returned, leaves them out of the state table, and no longer counts two missing tax values as a match.
- On Windows, the stdin command (`policyengine-taxsim < input.csv`) ended each CSV line it wrote to stdout in `\r\r\n`; lines now end in one `\r\n` on Windows and `\n` elsewhere.


## [3.8.0] - 2026-12-24

### Added

- Add an input guide (every input column, how blanks and unexpected values are treated, and a worked custom-dataset example in Python, Stata and R), a design document, and security and deployment notes under `docs/`. Their reference tables are generated from the code, and new tests fail when they drift, when a run tries to open a network connection, or when the worked example stops running.

### Fixed

- The R package's documentation examples now use the SOI codes for the states they name (5 for California, 33 for New York); they showed 6 (Colorado) and 36 (Ohio).


## [3.7.1] - 2026-12-24

### Fixed

- Accept the alimony entry that policyengine-us 2.258.0 renamed in the Alabama and Mississippi income lists, in the test that checks them.


## [3.7.0] - 2026-12-24

### Added

- `policyengine-taxsim --version` prints the policyengine-taxsim, policyengine-us and policyengine-core versions and the bundled TAXSIM binary's build. `--provenance PATH` (on the stdin command and the `policyengine`, `taxsim` and `compare` subcommands) writes those versions, the TAXSIM binary's SHA-256, the run's options, SHA-256 hashes of its input and output, and every installed package version to a JSON file, leaving the TAXSIM-format output unchanged.

### Changed

- `policyengine-taxsim --help`, `--version` and each subcommand's `--help` no longer import policyengine-us, so they return in about a second or less instead of tens of seconds. Importing `policyengine_taxsim` no longer imports policyengine-us either: `export_household`, `runners.PolicyEngineRunner` and `runners.StitchedRunner` load it on first use. Until something loads it, library code doesn't get policyengine-us's process-wide filter that ignores every warning, so `TaxsimRunner` used on its own, for example, now shows its warning about output rows without a numeric taxsimid. Command runs are unchanged, except that Ctrl-C while policyengine-us is still loading now prints "Aborted!" and exits 1, as it already did later in a run.

### Fixed

- With `--logs`, PolicyEngine's warnings about an output variable it doesn't have or marginal rates it can't compute now go to stderr, so a stdin run writes only the TAXSIM-format output to stdout.


## [3.6.4] - 2026-12-23

### Fixed

- Require policyengine-us 2.247.2, which charges no Maryland income tax below the filing level, and expect the refund it gives.


## [3.6.3] - 2026-12-23

### Changed

- R: `policyengine_calculate_taxes()` now computes tax years before 2021 with the bundled TAXSIM-35, as the command line does, where it used PolicyEngine for every year. Results for pre-2021 records therefore change; results for 2021 and later change only where a blank or a factor `state` was misread. Pass `engine = "policyengine"` to compute every year with PolicyEngine as before. Rows now come back in input order, and data that mix years before and after 2021 have both engines' columns. A record with no tax year now stops with a clear message instead of a Python error. A blank in a column of whole numbers now counts as missing, as on the command line, and a `state` column stored as a factor now works. `setup_policyengine()` now installs the policyengine-taxsim release that matches the R package from PyPI, where it installed the `main` branch from GitHub with `--upgrade`, and takes `policyengine_taxsim_version`, `wheel_dir` (install from a folder of wheels, with no network access) and `python`. The R package is version 0.2.0.


## [3.6.2] - 2026-12-22

### Fixed

- Make `--assume-w2-wages` lift the QBI wage limit for people who have both a specified service business and another business.


## [3.6.1] - 2026-12-20

### Fixed

- Align `idtl=0` rows' trailing build-stamp value under the stamp column when parsing mixed-`idtl` TAXSIM output starting with `idtl=2` (instead of shifting the stamp into `v10`, including builds that emit 11-field `idtl=3` rows or parameter-suffixed build stamps), and order multi-batch `RemoteTaxsimRunner` responses deterministically by the widest TAXSIM header so column positions do not depend on batch order (#1552, #1439).
- PolicyEngineRunner and StitchedRunner return tax amounts and marginal rates as float64. PolicyEngine rounds amounts to cents and rates to four decimal places. StitchedRunner keeps the precision of parsed TAXSIM values for both local and hosted runs. The runners use integer identifiers when conversion preserves their values. PolicyEngineRunner accepts and returns missing, infinite, and out-of-int64-range record IDs. StitchedRunner restores exact input IDs, keeps every row from a TAXSIM all-state expansion, and reports which backend returned the wrong number of rows. The stdin command pairs labelled and CSV results with their input records even when IDs repeat, and prints large integer IDs (including string integers beyond uint64) exactly in both formats. YAML logs also pair by position, write distinct files for repeated IDs, emit warnings to stderr, and report the actual number of generated files. TAXSIM progress messages go to stderr so they stay out of stdin command results. The standalone taxsim command writes parsed binary results without stitched normalization.


## [3.6.0] - 2026-12-20

### Added

- Support TAXSIM `mstat` 8 (dependent taxpayer). The filer is flagged with PolicyEngine `claimed_as_dependent_on_another_return`, which limits the standard deduction to the dependent amount, and is denied the EITC (IRC § 32(c)(1)(A)(ii)(III)) and the 2021 recovery rebate (IRC § 6428B(c)(2)). Previously mstat 8 was treated as single.

### Fixed

- Emit `PolicyEngineRunner` output columns in the same relative order whatever the batch contains. A batch that mixed `idtl` levels across tax years put `frate`, `srate` and the full-detail columns in a different order depending on which year carried which level. Batches whose years all ask for the same columns keep the layout they had.
- Reject repeated comparison IDs with a clear error, count missing tax columns as mismatches, apply income-scaled tolerances symmetrically, preserve cents in rebate-adjusted state taxes, and reconcile state totals across numeric, string, and missing state codes.
- Align single-record and batch TAXSIM-32/35 dependent count conversion: infer ages on rows with a non-missing `dep13`/`dep17`/`dep18` count (or positive `dep6`) and no positive `age1`..`age11`, enforce cumulative lower bounds (`dep6 <= dep13 <= dep17 <= dep18`), ignore blank/whitespace-only count cells, and default missing or zero `age1`..`age11` slots to 10.
- Disable `rental_income_would_be_qualified` in `generate_household` when `otherprop` is nonzero, matching `PolicyEngineRunner` and TAXSIM so passive `otherprop` income does not receive a section 199A QBI deduction (#1578).
- Stop the performance tests from failing on slow CI runners. The extract-phase test now counts the `calculate` calls made for 51 and 204 records, in standard and in full output, and requires the same number, instead of timing the phase against a 60-second limit. The wall-clock benchmarks marked `slow` are skipped unless a `-m` expression is given (`pytest -m slow` runs them).
- Preserve each record's values when formatting local TAXSIM input with duplicate DataFrame indices, mixed dependent formats, or missing dependent fields.
- Align detailed CSV output names and full-text report labels with the bundled Linux TAXSIM build.
- Fix `policyengine-taxsim taxsim --taxsim-path`, which passed a string to a runner
  that expected a `Path`. The runner now makes explicit paths absolute at
  construction, accepts bare executable names in the current directory, and
  preserves permissions on caller-supplied executables.
  Automatic discovery prefers the installed or checkout bundle over
  `resources/taxsimtest/` in the working directory. POSIX scripts passed as strings
  or `Path` objects now run directly and need a shebang. Windows batch wrappers
  use the Windows system copy of `cmd.exe` even if `SystemRoot` is missing or
  relative. Execution errors name the selected path and include the exit code or
  signal and stderr when available. POSIX execute checks use effective credentials
  where supported.


## [3.5.0] - 2026-12-20

### Added

- Add `--assume-w2-wages` to the stdin drop-in command (`policyengine-taxsim --assume-w2-wages < input.csv`), so it can match TAXSIM's QBI deduction without the W-2 wage limit. The default is unchanged.

### Changed

- The hash-seed ordering test runs its two PolicyEngine-US child processes one at a time, and a crashing child's stack and signal appear in the failure message.
- Report Maine's 2025 affordability payment in srebate and include it in siitax, as the current TAXSIM executable does, instead of zeroing it.
- Treat TAXSIM rent as excluding heat and utilities for Maine's property tax fairness credit, as taxsim #1474 decides for every state.

### Fixed

- Read the TAXSIM `dep6` input (number of dependents under 6). Dependents given as counts now get age 1 for the first `dep6` children instead of age 10, so the 2021 $3,600 child tax credit, the California Young Child Tax Credit and other under-6 credits match taxsimtest. Without `dep6`, or with `dep6=0`, the conversion is unchanged.


## [3.4.7] - 2026-12-17

### Fixed

- When a TAXSIM output row has a missing or invalid taxsimid, the parser preserves exact IDs if every numeric ID in the batch is a whole number that fits in a signed 64-bit integer. Otherwise it keeps the existing floating-point conversion.
- The verbose (idtl=5) parser keeps the whole state name, such as "New Jersey", not just its first word.


## [3.4.6] - 2026-12-17

### Fixed

- TAXSIM now skips numeric debug records starting with “d” and a digit, including the May 2026 build’s four-integer “d2” records before the header. The CSV parser preserves multiline fields, whitespace and carriage returns, handles a leading byte order mark or padded taxsimid label, and reads long fields safely across concurrent TAXSIM runs. Unexpected text before the CSV header, malformed quotes and nonempty extra fields (including spaces) raise errors without printing the whole batch. Once a CSV header is recognized, later errors report the line even if a field contains verbose TAXSIM output. Rows without a numeric taxsimid, including boolean IDs, stay in the results with a warning that gives the count, examples and this file’s build.


## [3.4.5] - 2026-12-16

### Fixed

- TAXSIM `nonprop` now becomes miscellaneous income in Alabama, Arkansas and Mississippi too, which PolicyEngine-US counts there from 2.231.2. The package now requires policyengine-us 2.231.2 or later.


## [3.4.4] - 2026-12-15

### Fixed

- The nonprop mapping tests now say which records take their expected values from a later TAXSIM build.


## [3.4.3] - 2026-12-14

### Fixed

- The nonprop tests expect PolicyEngine's New Jersey tax for negative nonprop, which PE-US now deducts as alimony paid (policyengine-us #12187) and taxsimtest does not, and CLAUDE.md lists it as a known divergence.


## [3.4.2] - 2026-12-14

### Changed

- Pin the dashboard refresh environment to policyengine-us 2.184.2 (with policyengine-core 3.43.0 and spm-calculator 1.1.0), the versions of the December dashboard data; 2.6.17 is no longer on PyPI.


## [3.4.1] - 2026-12-09

### Changed

- Publish the December 8 dashboard comparison: TAXSIM cd2026120313 (v2026.12.08) and policyengine-us 2.184.2 for 2021-2025.


## [3.4.0] - 2026-12-08

### Added

- Add `scripts/update_taxsim_binaries.py`, which installs the bundled TAXSIM executables from a PolicyEngine/taxsim release, CI run or local gfortran build (or from NBER, as before), checks them, and records their provenance in `resources/taxsimtest/BUILD.json`; and `policyengine_taxsim.core.taxsim_binaries`, which reads that record and finds the build stamp in both NBER and source builds.

### Changed

- Bundle the TAXSIM-35 executables from the PolicyEngine/taxsim release v2026.12.08 (cd2026120313 with the fix PRs merged December 6-8, 2026) on every platform.


## [3.3.5] - 2026-12-08

### Changed

- TaxsimRunner no longer sends records after 2025 to the TAXSIM executable; PolicyEngine covers those years.

### Fixed

- PolicyEngineRunner raises Python's recursion limit while it runs, so newer policyengine-us versions do not fail with a RecursionError under pytest, Jupyter or reticulate.


## [3.3.4] - 2026-12-01

### Fixed

- Preserve dashboard summaries and legacy report precision, group TAXSIM state codes correctly and make state-0 households inspectable, and fix household sorting, IDs, CSV quoting, and signed zero differences.


## [3.3.3] - 2026-11-16

### Changed

- Require Python 3.11 or later.


## [3.3.2] - 2026-11-12

### Changed

- Update the bundled macOS and Linux TAXSIM test binaries to the November 8, 2026 build (cd2026110817), and skip its Georgia 2024 d1/d2 debug lines.

### Fixed

- Retry the taxsimtest Docker image build on the host network when the default build fails.
- Turn off PolicyEngine's ACA take-up for TAXSIM records, which have no health coverage input, so no imputed premium tax credit reaches Oregon's federal tax liability subtraction.


## [3.3.1] - 2026-11-03

### Changed

- Publish the November 2 dashboard comparison: TAXSIM cd2026110117 and policyengine-us 2.90.5 for 2021-2025.
- Update the bundled macOS and Linux NBER TAXSIM test binaries to the November 1, 2026 build (cd2026110117), keeping Windows at the August build because NBER's later Windows builds have not matched the other platforms; record download provenance and checksums.

### Fixed

- Accept the "d1" debug lines of the October 2026 TAXSIM builds (one value before Minnesota 2024-2025 records in cd2026100817, two integers before Colorado 2021 records in cd2026102718) when parsing TAXSIM output.


## [3.3.0] - 2026-10-30

### Added

- `--chunk-size` on the CLI (stdin mode, `policyengine` and `compare`) and `chunk_size` on `PolicyEngineRunner` set the records per PolicyEngine simulation.


## [3.2.6] - 2026-10-30

### Fixed

- PolicyEngineRunner now frees each pass's simulations before the next pass or chunk builds its own. After every pass and chunk, including a failed one, it clears the reference that policyengine-us's cached pinned policies (and, with policyengine-us 1.x, the shared policy that `scorp_tax_benefit_system()` caches) keep to the finished simulation. When another pass or chunk follows, it then runs a full garbage collection; after the last it leaves the released simulations to Python's automatic collector, so a single-pass run takes no longer than before.


## [3.2.5] - 2026-10-23

### Fixed

- Split Montana pensions 50/50 between spouses at every age, as TAXSIM does when it taxes a 2021-2023 Montana joint return in two columns.


## [3.2.4] - 2026-10-22

### Fixed

- Treat every person in a TAXSIM record as a non-student, so a spouse aged 17 or younger no longer gets IRC 21(d)(2) deemed earned income for the child and dependent care credit, which TAXSIM does not give.


## [3.2.3] - 2026-10-22

### Fixed

- Stop trusting the compromised eMudhra CA certificates: pin certifi 2026.10.19 in the dashboard refresh environment, and make the Modal API image upgrade ca-certificates and install certifi 2026.10.19 or later.


## [3.2.2] - 2026-10-20

### Fixed

- Report v29 as the combined FICA (as TAXSIM's v29 and fica), v19 as the ordinary-rate tax on all taxable income (TAXSIM's 'no special capital gains rates'), and Massachusetts v36 as Part A + Part B + Part C taxable income (it was always 0).


## [3.2.1] - 2026-10-19

### Changed

- Run the test matrix on Python 3.11 only, and allow the known Arkansas tax table difference in one nonprop test.

### Fixed

- PolicyEngineRunner returns records in input order (it returned them grouped by tax year), so the R package and the compare command match TAXSIM's record order.


## [3.2.0] - 2026-10-12

### Added

- Route TAXSIM `nonprop` (other non-property income, +/-) into PolicyEngine: positive amounts become miscellaneous income (alimony received in AL, AR and MS, whose PolicyEngine-US income lists omit miscellaneous income) and negative amounts alimony paid (an above-the-line adjustment), split 50/50 between spouses for joint filers, in both the batch and single-household paths. Previously a nonzero `nonprop` was ignored. (#1424)

### Changed

- Remove the stale `uv.lock` and git-ignore it. No workflow, script or documented install step read it, and it pinned policyengine-us 1.550.2, below the `>=1.711.0` minimum in `pyproject.toml`.

### Fixed

- Stop set iteration order from leaking into user-visible output: the API's non-numeric-column error names the first bad column in input order, `validate_required_columns` returns columns in declared and input order, and `compare`'s consolidated CSV lists records in taxsimid order.
- Backport the EITC investment-income fix from policyengine-us 2.10.1 (pe-us#9572) to older releases, so S-corp income defaults to passive on every supported policyengine-us.
- Compare `tfica` and `v10` in the single-household end-to-end test. A missing comma had joined the two names into `"tficav10"`, a column that does not exist, so neither was checked.


## [3.1.1] - 2026-10-09

### Changed

- Cancel superseded pull request CI runs and give CI jobs timeouts, so outdated or hung jobs free shared GitHub Actions runners.

### Fixed

- Version-pinning examples on the documentation page now use releases that exist on PyPI (policyengine-taxsim 3.0.1 with policyengine-us 2.25.2 on Python 3.11+).


## [3.1.0] - 2026-10-09

### Added

- Add Future Plans & Maintenance docs (site + README) and contract tests pinning the CLI's stdin/stdout TAXSIM CSV contract, the PolicyEngineRunner import path, and the run() DataFrame contract.

### Fixed

- Dashboard GitHub issues panel reads every page of open issues (it stopped at the first 100), skips pull requests, and takes only real state codes from labels and titles.


## [3.0.1] - 2026-09-30

### Fixed

- Report Minnesota's Child and Working Family Credit in v39 (not split into sctc) and the 2024+ renter's credit in v37, and apply the renter's-credit Certificate of Rent Paid assumption in single-household runs, matching the batch runner.


## [3.0.0] - 2026-09-29

### Breaking changes

- Default emulator S-corp NIIT classification to passive, matching TAXSIM, when policyengine-us 2.10.1+ is installed (older releases, including Python 3.10 installs, default to active with a warning), and add scorp_treatment/--scorp-treatment to choose either. Preserve QBI eligibility and expose the assumption in refresh provenance and dashboard metadata.


## [2.33.1] - 2026-09-29

### Fixed

- Report Oregon's kicker in srebate and exclude it from v40, so rebate-neutral comparisons remove its timing difference. In single-household output, compute srebate correctly for households with more than one person (it was 0 in every state) and exclude every one-time rebate from v40, matching the batch runner.


## [2.33.0] - 2026-09-29

### Added

- Accept TAXSIM-35's statefip input (state FIPS code) in batch, single-household and web API runs, converting it to the SOI state and rejecting records that give both state and statefip, as TAXSIM does.


## [2.32.2] - 2026-09-28

### Fixed

- Keep every emulator override (QBID W-2 wages, the rental QBID gate, MN CRP, state SSI-supplement zeroing, MD local-tax zeroing, ME rent utilities, NY separate payments) in the wage-perturbation branch that computes `frate`/`srate`. The branch had dropped them, so Maryland `srate` included the county tax the emulator zeroes (2253.01 instead of 4.75 for $80k single in 2024) and rental-income `frate` went far negative (-858 instead of 22). The `--disable-salt` SALT zeroing, which the branch already kept, is now held the same way as the others.
- Give a zero-wage filer with no spouse the whole wage perturbation when computing `frate`/`srate`, in both the batch runner and the single-household path. It had received half, which halved the reported marginal rates (Ohio single with $50k interest in 2024: `frate` 6 instead of TAXSIM's 12).
- Treat TAXSIM mstat 6 (married filing separately) as a separate return in both emulator paths. The batch/CLI path used to add a spouse, so PolicyEngine taxed mstat 6 as a joint return, and the single-household path taxed it as single. Both now build a one-person tax unit flagged `is_separated` and `cohabitating_spouses`, so PolicyEngine applies married-filing-separately brackets, standard deduction, SALT cap, capital-loss limit and NIIT threshold, the zero Social Security base amount, and head-of-household status when a qualifying child is present — matching taxsimtest.


## [2.32.1] - 2026-09-27

### Fixed

- Fix `resources/taxsimtest/taxsim-docker-wrapper.sh`, which bind-mounted a hard-coded path from one developer's machine (to a binary deleted in #1150), so Docker mounted an empty directory and the run failed with exit 126. It now runs the `taxsimtest-linux.exe` next to it (or `$TAXSIM_LINUX_BINARY`) in an image built from the new `taxsimtest-linux.Dockerfile`, which adds the `libgfortran5`/`libquadmath0` runtime the Linux build links against. The README's Docker example, which also failed (`libgfortran.so.5` missing from `debian:stable-slim`), now uses the wrapper and documents keeping bind-mounted files under `$HOME`.


## [2.32.0] - 2026-09-26

### Added

- Add the `addmed` output column (Additional Medicare Tax, Form 8959) to full (idtl=2) output, matching the column taxsimtest prints.

### Fixed

- Stop adding the Additional Medicare Tax to `frate` on the single-household (`export_household`) path, so it matches that path's own `fiitax` and the Microsimulation runner. Document that PolicyEngine-computed `fiitax` excludes the tax in every year (taxsim #416, #1225); the bundled taxsimtest build predates the correction reported on #1225 and still adds it for 2013-2023.
- Code the 1,155 Alabama households in the eCPS comparison inputs as TAXSIM state 1 instead of 0 ("no state tax"), which had scored them without state income tax and reported them under Texas. Report TAXSIM state 0 as "State not specified" rather than TX, echo it back as 0 as TAXSIM does, and reject invalid state codes instead of silently simulating California (batch path) or Texas (single-household path).
- Match TAXSIM's federal result for state-0 ("no state tax") records by deducting no state or local income or sales tax, instead of the Texas sales-tax deduction PolicyEngine took by simulating them in Texas. Keep that deduction zeroed in the marginal-rate perturbation too, which previously dropped it and produced nonsense `frate` values for itemizers (for example −825 under `--disable-salt`).


## [2.31.7] - 2026-09-25

### Fixed

- Fix the dashboard vitest suite (test imports referenced components renamed to DocumentationContent/LandingContent, stale assertions, missing jsdom vitest config) and run it in CI via a new dashboard-test job.
- Keep Maryland `siitax` state-only in every case, as TAXSIM reports it: the emulator now zeroes the net county tax, so a negative local poverty credit (negative earnings) no longer adds county tax, and the single-household path used for `--logs` YAML tests does the same. A new test flags any bundled TAXSIM binary that runs TAXSIM's Maryland county-tax block (the August 2026 builds do), and runs now report 2026 build stamps such as `cd2026081819`.
- Route TAXSIM `otheritem` (other itemized deductions) into PolicyEngine itemized deductions alongside `mortgage`; it was previously ignored. Both aggregates now feed `deductible_mortgage_interest`, matching the taxsimtest binary, which deducts both in full outside the SALT cap with no AGI floor and adds neither back to AMT income.
- Honor TAXSIM-32 dependent counts (`dep13`, `dep17`, `dep18`) in the PolicyEngine microsimulation runner. The input was padded with zero-filled `age1..age10` before conversion, so the counts were ignored and every dependent became age 10; adult dependents (`depx` above `dep18`) received the EITC and refundable CTC that taxsimtest denies them.


## [2.31.6] - 2026-09-24

### Fixed

- Exclude New York's supplemental earned income payment (a fall-2022 separate check) from siitax and v39, alongside the Additional Empire State child credit payment and inflation refund (taxsim #1154, #1185).


## [2.31.5] - 2026-09-24

### Changed

- Refresh the 2021–2025 validation dashboard, with explicit Georgia and Maryland reference-binary exceptions for 2024–2025.


## [2.31.4] - 2026-09-23

### Fixed

- Treat TAXSIM rentpaid as gross rent that includes heat and utilities for the Maine property tax fairness credit, matching TaxAct's Schedule PTFC/STFC handling. Scoped to Maine so it does not affect Michigan's home heating credit.


## [2.31.3] - 2026-09-21

### Changed

- Include the Illinois 2022 property tax rebate (il_property_tax_rebate) in srebate.
- Add a reproducible, memory-bounded remote dashboard data refresh with checkpoints, pinned model dependencies and provenance. Constrain spm-calculator to its compatible API on Python 3.10. Ignore known TAXSIM d3/d4 debug lines when parsing batch results. Refresh all 2021–2025 dashboard samples, summaries and full-data downloads with September 21 results, and display generation date/model metadata.

### Fixed

- Report Delaware tax before credits (staxbc) on the elected filing path: when a married couple elects combined separate (Filing Status 4), staxbc is now the sum of the two per-column liabilities rather than the joint single-column figure.


## [2.31.2] - 2026-08-24

### Fixed

- Fix MT `staxbc` (report tax before non-refundable credits via a unit-level adapter instead of the after-credit variable that printed 0.00), exclude one-time rebates' uncapped list values from `v40` Total Credits (recomputed on the rebate-free twin; the netted amount stays in `srebate`), map the MN Form M1PR Homestead Credit Refund into `v37`, and refresh the bundled taxsimtest binaries (all platforms) to the current NBER 2026-08-18 build.


## [2.31.1] - 2026-07-16

### Changed

- Tighten issue-filing evidence rules: verbatim extraction, scope verification, both-years diffs, external-ground-truth tests (from the #8830/#8911 and #8831 incidents).

### Fixed

- Zero Massachusetts' COVID-19 Essential Employee Premium Pay Program (Ch. 102, Acts of 2021 direct payment, modeled in PolicyEngine as a 2021 refundable credit) so it stays out of siitax and the 62F rebate base for MA comparisons.
- Zero Maine's 2025 affordability payment (HP 1491 Part T direct payment, modeled in PolicyEngine as a refundable credit) so it stays out of siitax for ME comparisons.


## [2.31.0] - 2026-07-15

### Added

- Add a --taxsim-opt30 option to the compare command that runs the TAXSIM binary in its PSL-conformance test mode (option 30=1: rebates booked in the eligible year, no smoothing, no federal-state iteration), the mode NBER uses when testing PolicyEngine records.

### Changed

- Add concise verdict-tagged comment format to the diagnose-issue workflow so TAXSIM issue replies lead with whether action is needed.

### Fixed

- Update bundled Linux and Windows taxsimtest binaries to current NBER builds; the Aug 2025 builds predated TAXSIM's opt(30) liability-year rebate handling and broke the opt30 conformance test on those platforms. Every TAXSIM run now reports the binary's build date, the opt30 test failure message explains how to check for a stale binary, and resources/taxsimtest/README.md documents the update procedure.


## [2.30.1] - 2026-07-07

### Changed

- Refresh the validation dashboard with full-eCPS data regenerated on current main (all July fixes), add a net-of-rebates tolerance mode that removes the rebate-timing convention from the state metric, and point full-data downloads at the 2026.07.07 release.

### Fixed

- Floor the generate-phase performance test's timing denominator at 100ms so scheduler noise on fast CI runners no longer flakes the 5x scaling assertion.


## [2.30.0] - 2026-07-06

### Added

- Emit PolicyEngine one-time state rebates in the srebate output column and add a --net-of-rebates compare option that scores state tax as siitax plus srebate on both sides, removing the TAXSIM payout-year vs PolicyEngine liability-year rebate timing difference.


## [2.29.1] - 2026-07-06

### Fixed

- Zero PolicyEngine's Maryland county/local income tax in the emulator to match TAXSIM, whose MD siitax is state-only (it applies no county tax when the input carries no locality). MD is the only state with a residence-based local tax; other local-tax states already read $0 without a locality.


## [2.29.0] - 2026-07-06

### Added

- Add an income-scaled match tolerance option (--rel-tolerance) to the compare command so negligible tax differences on extreme-magnitude records (e.g. large S-corp income/losses) are not flagged as mismatches; default preserves the flat $15 absolute tolerance.


## [2.28.1] - 2026-07-05

### Fixed

- Map TAXSIM pass-through inputs (psemp/ssemp, pbusinc/sbusinc, scorp, pprofinc/sprofinc) to QBID-bearing PolicyEngine variables so S-corp, active QBI, and self-employment income earn the qualified business income deduction.


## [2.28.0] - 2026-07-05

### Added

- Map TAXSIM transfers (#19) to general_assistance so non-taxable transfer income flows into state property-tax-rebate household-income tests without affecting federal tax.

### Fixed

- Zero PE-imputed means-tested transfers (SSI, SNAP, TANF, WIC, and state SSI supplements) via set_input so they don't leak into state calculations that count cash public assistance as income (e.g. the Massachusetts Senior Circuit Breaker).


## [2.27.0] - 2026-07-05

### Added

- Preserve TAXSIM option columns (`opt1`, `opt1v`) for hosted TAXSIM runs.


## [2.26.13] - 2026-07-02

### Fixed

- Map the `fica` output column to the PolicyEngine-US `taxsim_fica` variable (combined employee + employer FICA) instead of the na_pe sentinel, which always emitted 0.0.


## [2.26.12] - 2026-07-02

### Changed

- Map TAXSIM scorp to the s_corp_income leaf instead of the combined partnership_s_corp_income variable, coordinating with policyengine-us#8613 (which split pass-through income into partnership_income and s_corp_income). S-corp income is not subject to self-employment tax, so it must map to the S-corp leaf; partnership_income stays 0 (taxsim #977).


## [2.26.11] - 2026-07-02

### Fixed

- Split KY pension 50/50 for mixed-age couples: KY's $31,110 exclusion is per-person and age-independent (KRS §141.019), and TAXSIM's kytax combined cap equals the 50/50 result, so routing to the older spouse stranded the younger spouse's exclusion (taxsim #1026).


## [2.26.10] - 2026-07-01

### Fixed

- Route MFJ pension to the older spouse when spouses straddle the state's pension-exclusion age (GA 62, default 55), instead of a flat 55 that stranded the exclusion for a GA 65/61 couple. Scoped to the pension field; gssi keeps the default age.


## [2.26.9] - 2026-06-24

### Fixed

- Description: Zero PE's imputed Medicare Part B premiums (medical_expense_health_insurance_premiums) so they don't inflate state medical exemptions/deductions, restoring TAXSIM/TaxAct parity for elderly itemizers (MA, OK, OH).


## [2.26.8] - 2026-06-23

### Changed

- Document the MFJ spousal income allocation rule (50/50 for interest/dividends/capital gains/S-corp; age-aware for pensions and Social Security) and its TAXSIM-alignment caveats on the dashboard Variable Mappings (input) page.


## [2.26.7] - 2026-06-23

### Fixed

- Fix both-young MFJ pension/Social Security split: the Microsimulation runner now splits these 50/50 when both spouses are on the same side of the elderly-eligibility line (previously it dumped them on the primary filer when both were under the threshold), restoring per-person state exclusions for age-independent states (e.g. KY, OK). Mixed-age allocation to the older spouse is unchanged.


## [2.26.6] - 2026-06-23

### Fixed

- Fix --disable-salt to exclude state income tax from the federal SALT deduction, matching TAXSIM-35 (which deducts mortgage interest and property tax federally but not state income tax). The previous three-pass re-introduced the computed state tax as fixed federal SALT, overshooting TAXSIM by the full state-tax amount on every itemizing record. On a 60-record itemizing sample this cut the mean federal mismatch from ~$1,185 (0/60 within $15) to $0 (60/60 exact).


## [2.26.5] - 2026-06-22

### Changed

- Recolor the PolicyEngine favicon/app icon from the legacy blue mark to the current teal brand, keeping the white rounded-card frame.

### Fixed

- Fix the dashboard favicon: prefix the icon path with the basePath so the PolicyEngine icon resolves under /us/taxsim instead of 404ing at the domain root.


## [2.26.4] - 2026-06-22

### Changed

- Redesign the validation dashboard with an instrument-readout visual language: a deep-teal console hero stating the live result, JetBrains Mono tabular figures for all metrics, and a calibration color scale that surfaces diverging states.


## [2.26.3] - 2026-06-22

### Changed

- Default the validation dashboard to the 1%-of-income tolerance, serve precomputed full-eCPS summary metrics, and link full per-year comparison CSVs from a GitHub Release.


## [2.26.2] - 2026-06-22

### Fixed

- Cap TAXSIM dependent age columns at age10 (age11+ is rejected by taxsimtest with STOP 901), allowing comparison runs that include records with 11+ dependents.


## [2.26.1] - 2026-06-04

### Fixed

- Stop adding the Additional Medicare Tax (Form 8959) to `fiitax` so PE's output aligns with NBER TAXSIM-35 (`taxsimtest`), which reports AddMed in the separate `addmed` column per Form 1040 Line 23 / Schedule 2 Line 11. The prior behavior caused PE to overshoot TAXSIM by ~$412K (95% of the remaining federal mismatch) on the eCPS n=2000 TY 2025 sample. AddMed continues to flow through the `v44` output (`employee_medicare_tax + additional_medicare_tax`).


## [2.26.0] - 2026-06-04

### Added

- Bump `policyengine-us` to `>=1.711.0` (picks up the upstream fix that unwires UT Homeowner/Renter Relief from TC-40 refundable credits, per Utah Tax Commission TC-90CB/TC-90H). Add integration test pinning the TAXSIM `otherprop` → PE-US `rental_income` + NIIT routing against IRC § 1411(c)(1)(A)(i) and the TAXSIM-35 binary.


## [2.25.1] - 2026-06-04

### Fixed

- Route TAXSIM `otherprop` to PE-US `rental_income` so passive rents/royalties enter the NIIT base, and suppress the auto-QBID gate to match TAXSIM's convention.


## [2.25.0] - 2026-06-03

### Added

- Dashboard match-rate toggle for ±$15 vs ±1%-of-gross-income tolerance.


## [2.24.0] - 2026-06-02

### Added

- TaxsimRunner now passes through `opt1` and `opt1v` columns to the TAXSIM-35 binary, enabling callers to toggle TAXSIM behaviors (e.g., `opt1=30, opt1v=1` switches one-time rebate timing to PE's liability-year convention).


## [2.23.1] - 2026-06-02

### Fixed

- PolicyEngineRunner now sets `mn_renters_credit_qualifying_crp = True` for MN tax units with `rentpaid > 0`, matching Minn. Stat. § 290.0693 (the CRP is documentation, not a substantive eligibility gate).


## [2.23.0] - 2026-05-29

### Added

- Add 2025 comparison results to the dashboard (3,000-record eCPS sample).


## [2.22.0] - 2026-05-28

### Added

- Restore `idtl=5` (TAXSIM full-text labeled-section output) to the cli stdin/stdout flow. Previously only the legacy `exe.py` entry point handled it; current cli always emitted CSV. Mixed-idtl inputs interleave labeled-text and CSV rows in original input order.


## [2.21.12] - 2026-05-28

### Fixed

- Lower the pension/SS age-aware split threshold from 60 to 55 to match Colorado's 55+ pension subtraction (so mixed-age couples ages 55-59 each claim the state per-person exclusion). Higher-threshold states (DE 60, GA 62, MD 65) are unaffected.
- Run `--disable-salt` in three passes so PE's federal Schedule A keeps state-tax SALT (matching TAXSIM-35's single-pass methodology) while state computation remains SALT-disabled. Eliminates the iterated-vs-single-pass state-tax mismatch in PE-vs-TAXSIM federal comparisons.


## [2.21.11] - 2026-05-27

### Fixed

- Map the TAXSIM `otherprop` input to PE-US `miscellaneous_income` so "Other Property" income flows into federal AGI (previously silently dropped).


## [2.21.10] - 2026-05-26

### Fixed

- Update bundled macOS TAXSIM-35 binary to a build that supports TY 2025 (previously failed with `STOP 1`).


## [2.21.9] - 2026-05-26

### Fixed

- Route CLI status messages (dataset setup, microsim progress, "Results saved") to stderr so they don't contaminate piped CSV output on stdout.


## [2.21.8] - 2026-05-25

### Changed

- Suppress benign Hugging Face Hub anonymous-request warnings during CLI runs.

### Fixed

- Allocate Social Security (`gssi`) using the same age-aware rule as pensions: in mixed-age MFJ households, keep the full amount on the primary filer so state per-person SS exclusions (CO, MD, etc.) reach the qualifying spouse.


## [2.21.7] - 2026-05-25

### Fixed

- Allow duplicate `taxsimid` values in input data to support TAXSIM-35 panel and multi-state workflows.


## [2.21.6] - 2026-05-14

### Fixed

- Strip whitespace from CSV column headers on input so columns with leading/trailing spaces (e.g. ` ltcg ,`) are recognized rather than silently dropped, matching what TAXSIM-style users expect.


## [2.21.5] - 2026-05-14

### Fixed

- Fix v32 (State AGI) output returning $0 for Montana — route `taxsim_v32_state_agi` to `mt_agi_joint` (the tax-unit-level MT AGI that applies to joint, single, and HoH filers) instead of the default `state_agi` path, which reads the person-level `mt_agi_indiv` (defined only for MFS-on-same-return) and returns 0 for everyone else.


## [2.21.4] - 2026-05-12

### Changed

- Add comment-style guidance to /diagnose-issue Step 9: phrase findings as questions, link primary sources (statute / Rev. Proc. / GitHub permalinks to PE variables), anchor claims to code not assertion.
- Add Step 6 input-parity warning to /diagnose-issue skill: when running direct Simulation, map every non-zero TAXSIM input from txpydata.csv before drawing conclusions. Includes the TAXSIM-to-PE variable cross-walk.


## [2.21.3] - 2026-05-11

### Changed

- Audit and tighten the /diagnose-issue slash command: add Step 0 pre-triage (Q-vs-bug / version compare / existing PE-US tracking), require primary-source fetches for credit/deduction disagreements, mandate direct PE queries (no inference), and drop stale references.


## [2.21.2] - 2026-05-09

### Changed

- Migrated dashboard from `@policyengine/design-system` to `@policyengine/ui-kit/legacy`.


## [2.21.1] - 2026-04-28

### Changed

- Updated GitHub Actions workflows for Node 24-compatible action runtimes.


## [2.21.0] - 2026-04-23

### Removed

- Remove `exe.py` PyInstaller entry point and `.spec` file — unused standalone-binary build path. The `export_household` / `generate_household` helpers stay (still used by `tests/test_state_output_adapters.py`).


## [2.20.1] - 2026-04-23

### Changed

- Unify `sctc` output adapter to use pe-us `state_ctc` aggregate (gov.states.household.state_ctcs) instead of duplicated per-state mapping. OK/MN component-split overrides are preserved in the resolver.


## [2.20.0] - 2026-04-21

### Added

- Map TAXSIM pprofinc/sprofinc inputs to PolicyEngine sstb_self_employment_income for per-category SSTB QBID computation.


## [2.19.1] - 2026-04-20

### Fixed

- Split household aggregate income inputs (intrec, dividends, pensions, gssi, stcg, ltcg, scorp) evenly between spouses in the Microsimulation runner when mstat=2, matching the existing input_mapper.py convention. Closes #665 and #838.


## [2.19.0] - 2026-04-16

### Added

- Split CTC output into v22 (non-refundable) and actc (refundable) to match TAXSIM convention. For fully-refundable years (e.g. 2021 ARPA), v22 reports the total CTC; for other years, v22 is capped at state tax liability and actc reports the additional refundable portion.


## [2.18.2] - 2026-04-06

### Fixed

- Sum person-level state variables to tax-unit level in output resolver, fixing broadcasting errors for joint filers in states like MT and CO.


## [2.18.1] - 2026-03-30

### Fixed

- Recognize dependent age and count columns; use full Enhanced CPS dataset.


## [2.18.0] - 2026-03-29

### Added

- Add pre-built Enhanced CPS sample dataset and dataset documentation to the web runner.
- Added support for Stata (.dta) file format. Input and output files are auto-detected by extension; all CLI subcommands now accept .dta files alongside CSV.

### Changed

- Update Stata code examples on landing page and docs to use idiomatic TAXSIM conventions (! shell escape, txpydata.raw/output.raw filenames, explicit delimiter).

### Fixed

- Include Additional Medicare Tax (0.9% on wages above $200K/$250K) in fiitax output to match TAXSIM's treatment.
- Handle missing parameter errors gracefully in PolicyEngineRunner instead of crashing.
- Move TAXSIM-only umbrella outputs onto explicit per-state adapters and align scalar and vectorized state output resolution.


## [2.17.2] - 2026-03-29

### Changed

- Upgrade Next.js from 15 to 16.


## [2.17.1] - 2026-03-26

### Changed

- Deploy TAXSIM API on Modal and wire dashboard to use it instead of requiring a local server.


## [2.17.0] - 2026-03-24

### Added

- Add remote TAXSIM-35 runner for seamless pre-2021 support in the web runner.


## [2.16.0] - 2026-03-23

### Added

- Add web runner for browser-based CSV processing.


## [2.15.2] - 2026-03-23

### Changed

- Match dashboard header to policyengine-app-v2 design.


## [2.15.1] - 2026-03-20

### Fixed

- Consolidate CI workflows into a single dependency chain.


## [2.15.0] - 2026-03-20

### Added

- Add chunked processing for large datasets and multi-year support.
- Add TAXSIM-compatible marginal tax rate computation (frate, srate, ficar) via wage perturbation.

### Fixed

- Fix changelog fragment check to diff against base branch, and chain publish workflow after versioning via workflow_run.


## [2.14.0] - 2026-03-07

### Added

- Added ruff formatter with CI check and Makefile target.


## [2.13.3] - 2026-03-06

### Fixed

- Add macOS troubleshooting note for PATH issues when using policyengine-taxsim from Stata, SAS, or other programs.


## [2.13.2] - 2026-03-04

### Fixed

- Restore basePath for embedded context at policyengine.org.


## [2.13.1] - 2026-03-04

### Changed

- Convert dashboard from Vite to Next.js with Tailwind CSS v4, add PolicyEngine header, and use design system tokens.


## [2.13.0] - 2026-03-02

### Added

- Add StitchedRunner for year-based routing to PE or TAXSIM.


## [2.12.0] - 2026-02-26

### Added

- Added GA4 analytics (shared `G-2YHG89FY0N` property) and Vercel Analytics script to the dashboard.


## [2.11.0] - 2026-02-26

### Added

- Add --assume-w2-wages CLI flag to align QBID calculation with TAXSIM's S-Corp handling by bypassing the W-2 wage cap.


## [2.10.3] - 2026-02-26

### Fixed

- Fixed Vercel SPA rewrites to correctly serve the dashboard at /us/taxsim.


## [2.10.2] - 2026-02-26

### Fixed

- Fixed deploy-pages CI workflow to use bun instead of npm, resolving build failures from stale lockfile.


## [2.10.1] - 2026-02-26

### Fixed

- Fixed deploy-pages CI workflow to use bun instead of npm, resolving build failures from stale lockfile.


## [2.10.0] - 2026-02-26

### Added

- Added landing page to the CPS dashboard explaining what policyengine-taxsim is and how to install/use it from Python, R, and Stata.


## [2.9.1] - 2026-02-25

### Fixed

- Pin Python version constraint in R wrapper setup_policyengine() to avoid failure on Python 3.14+ machines.


## [2.9.0] - 2026-02-24

### Added

- Add /diagnose-issue slash command and issue analysis tracker.


## [2.8.1] - 2026-02-19

### Fixed

- Fix CLI entry point: `policyengine-taxsim` command now works after click group refactor.


## [2.8.0] - 2026-02-19

### Added

- Add policyengine-us version pinning and version reporting to R wrapper.


## [2.7.3] - 2026-02-19

### Changed

- Updated README Quick Start and installation instructions to use uv and virtual environments.


## [2.7.2] - 2026-02-18

### Changed

- Require policyengine-us >= 1.552.0 to ensure deterministic results (no random takeup draws in the country package).


## [2.7.1] - 2026-02-07

### Fixed

- Relax generate phase scaling test threshold from 3x to 5x to avoid flaky failures on slow CI runners.


## [2.7.0] - 2026-02-07

### Added

- Use unified state variables instead of per-state iteration for ~10x fewer calculation calls. Add CPS-like benchmark (2000 records, all states, full output).


## [2.6.1] - 2026-02-07

### Changed

- Replace yaml-changelog with towncrier for changelog generation. Fragments in `changelog.d/` replace `changelog_entry.yaml`.


Changelog
All notable changes to this project will be documented in this file.

The format is based on Keep a Changelog, and this project adheres to Semantic Versioning.

## [2.6.0] - 2026-02-06 23:00:28

### Added

- Vectorize PolicyEngineRunner for ~100x speedup on large inputs.
- Add performance regression tests.
- Cache load_variable_mappings() with lru_cache.

## [2.5.0] - 2026-01-04 20:50:20

### Added

- Add R package wrapper (policyenginetaxsim) for running the emulator from R

## [2.4.1] - 2025-12-02 01:09:47

### Fixed

- Fix glob and node-forge security vulnerabilities (GHSA-5j98-mcp5-4vw2, GHSA-5gfm-wpxj-wjgq)

## [2.4.0] - 2025-09-25 20:34:26

### Added

- Remove special cases from the variable mappings.

## [2.3.0] - 2025-09-24 13:28:56

### Added

- Remove not mapped output Variables from the household breakdown.

## [2.2.0] - 2025-09-09 23:40:23

### Added

- Set benefit program values to 0 in the PolicyEngine runner.

## [2.1.5] - 2025-09-09 13:55:29

### Fixed

- Fix dependent age default.

## [2.1.4] - 2025-09-08 23:22:54

### Fixed

- Add head, spouse and dependent tags in the PolicyEngine runner.

## [2.1.3] - 2025-09-05 18:12:04

### Added

- Initialize versioning.

## [2.1.2] - 2025-09-05 14:55:43

### Fixed

- Make taxsimid optional.

## [2.1.1] - 2025-09-05 14:28:53

### Fixed

- Export Data button.

## [2.1.0] - 2025-09-03 19:32:49

### Added

- Clean up the variable_mappings file.

## [2.0.0] - 2025-09-03 18:41:32

### Added

- Documentation for the dashboard.

## [1.1.3] - 2025-09-01 17:59:24

### Fixed

- Fix unemployment compensation mapping.

## [1.1.2] - 2025-08-27 16:17:40

### Fixed

- Handling of floats for year inputs.

## [1.1.1] - 2025-08-26 22:28:10

### Fixed

- Fix idtl 5 when running the comparison.

## [1.1.0] - 2025-08-26 22:12:03

### Added

- Remove Colorado Note from the dashboard.

## [1.0.0] - 2025-08-26 21:56:12

### Added

- Frontend Dashboard for comparing PolicyEngine and TAXSIM results.
- CLI for comparing PolicyEngine and TAXSIM results.

## [0.2.0] - 2025-07-29 14:27:02

### Added

- Add is_tax_unit_dependent to each dependent in the household in the yaml generator.

## [0.1.1] - 2025-07-18 18:21:31

### Added

- Initialize versioning.

### Fixed

- Add missing taxcalc dependency to fix import errors in CI.

## [0.1.0] - 2025-07-18 17:29:10

### Added

- Initialized changelogging



[2.6.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.5.0...2.6.0
[2.5.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.4.1...2.5.0
[2.4.1]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.4.0...2.4.1
[2.4.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.3.0...2.4.0
[2.3.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.2.0...2.3.0
[2.2.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.1.5...2.2.0
[2.1.5]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.1.4...2.1.5
[2.1.4]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.1.3...2.1.4
[2.1.3]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.1.2...2.1.3
[2.1.2]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.1.1...2.1.2
[2.1.1]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.1.0...2.1.1
[2.1.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/2.0.0...2.1.0
[2.0.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/1.1.3...2.0.0
[1.1.3]: https://github.com/PolicyEngine/policyengine-taxsim/compare/1.1.2...1.1.3
[1.1.2]: https://github.com/PolicyEngine/policyengine-taxsim/compare/1.1.1...1.1.2
[1.1.1]: https://github.com/PolicyEngine/policyengine-taxsim/compare/1.1.0...1.1.1
[1.1.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/1.0.0...1.1.0
[1.0.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/0.2.0...1.0.0
[0.2.0]: https://github.com/PolicyEngine/policyengine-taxsim/compare/0.1.1...0.2.0
[0.1.1]: https://github.com/PolicyEngine/policyengine-taxsim/compare/0.1.0...0.1.1
