# Design: how the emulator works

This document describes how policyengine-taxsim turns a TAXSIM-35 input file into TAXSIM-35 output: which engine computes each record, how inputs become PolicyEngine US variables, how outputs are assembled, how versions are managed, and where results differ from TAXSIM. It is written for methodologists and reviewers; the [input guide](input-guide.md) covers preparing data, and the [security and deployment notes](security-and-deployment.md) cover installation, dependencies and network use.

Blocks marked as generated are produced from the code by `scripts/generate_docs_reference.py`, and `tests/test_docs_reference.py` fails when they no longer match it. File references are to this repository unless they name another package.

Contents:

- [Components](#components)
- [Routing by year](#routing-by-year)
- [From inputs to PolicyEngine variables](#from-inputs-to-policyengine-variables)
- [Adjustments at run time](#adjustments-at-run-time)
- [Where each output comes from](#where-each-output-comes-from)
- [Records computed by TAXSIM-35](#records-computed-by-taxsim-35)
- [Versions and pinning](#versions-and-pinning)
- [Known differences from TAXSIM-35](#known-differences-from-taxsim-35)
- [Testing](#testing)

## Components

```mermaid
flowchart LR
    input["TAXSIM-35 input<br/>(CSV, .dta or DataFrame)"] --> validate["BaseTaxRunner<br/>checks year, numbers records,<br/>resolves statefip"]
    validate --> stitched["StitchedRunner<br/>splits by year"]
    stitched -- "2021 and later" --> pe["PolicyEngineRunner<br/>builds a dataset, runs a<br/>PolicyEngine US Microsimulation"]
    stitched -- "before 2021" --> taxsim["TaxsimRunner<br/>runs the bundled<br/>TAXSIM-35 executable"]
    pe --> merge["Results in input order"]
    taxsim --> merge
    merge --> output["TAXSIM-35 output<br/>(CSV, .dta, text report)"]
```

| Part | Code | Role |
|---|---|---|
| Command line | `policyengine_taxsim/cli.py` | The `policyengine-taxsim` command: stdin to stdout like `taxsim35`, plus the `policyengine`, `taxsim`, `compare` and `sample-data` subcommands |
| Runners | `policyengine_taxsim/runners/` | `BaseTaxRunner` (shared checks), `StitchedRunner` (routing), `PolicyEngineRunner`, `TaxsimRunner` (bundled executable), `RemoteTaxsimRunner` (NBER's web service, opt-in) |
| Input and output mapping | `policyengine_taxsim/config/variable_mappings.yaml`, `policyengine_taxsim/core/` | Which PolicyEngine variable each TAXSIM column feeds and each output comes from; state-specific outputs (`state_output_resolver.py`); the text report (`text_formatter.py`) |
| Bundled TAXSIM-35 | `resources/taxsimtest/`, `resources/taxsim35/` | TAXSIM-35 runtime and test executables |
| Comparison | `policyengine_taxsim/comparison/`, `dashboard/` | Record-by-record comparison of the two engines, and the validation dashboard at policyengine.org/us/taxsim |
| Hosted API | `policyengine_taxsim/api.py` | The service behind the web runner, deployed on Modal; not used by a local install |
| R package | `r-package/policyenginetaxsim/` | Calls `StitchedRunner` through reticulate |

The tax rules themselves live in [policyengine-us](https://github.com/PolicyEngine/policyengine-us), which this package installs as a dependency. The emulator chooses inputs and reads outputs; it does not compute taxes itself.

## Routing by year

`StitchedRunner` (`policyengine_taxsim/runners/stitched_runner.py`) sends each record by its `year`:

- `year` of 2021 or later: `PolicyEngineRunner`. The cutoff is the class constant `PE_MIN_YEAR = 2021`, which callers can change with the `pe_min_year` argument.
- Earlier years: `TaxsimRunner`, which runs the bundled TAXSIM-35 executable on this machine. With `use_remote_taxsim=True` (Python only; no command-line flag sets it), they go instead to `RemoteTaxsimRunner`, which posts them to NBER's TAXSIM-35 web service. It leaves out `pbusinc`, `sbusinc`, `pprofinc` and `sprofinc` without a warning, so tax on that income is missing ([#1592](https://github.com/PolicyEngine/policyengine-taxsim/issues/1592)).

PolicyEngine gets its records in one batch, and so does TAXSIM-35, except that each record with `idtl` 5 gets a TAXSIM-35 run of its own, one for each state if its `state` is -1. The results are concatenated and put back in input order by original position, so repeated `taxsimid` values (panels, multi-state runs) keep their order. Options that only PolicyEngine understands (`--disable-salt`, `--assume-w2-wages`, `--logs`, an active S-corporation treatment) are applied to PolicyEngine rows only, with a warning when some records go to TAXSIM-35.

The stdin command, the `policyengine` subcommand and the R package's `policyengine_calculate_taxes()` use `StitchedRunner`, as does the hosted web runner. The web page sends `disable_salt: true` with every file, and the other interfaces leave that option off unless you set it. The R function's `engine = "policyengine"` passes `pe_min_year=0`, which sends every record to PolicyEngine. `PolicyEngineRunner` used directly (the documented Python entry point) does not route: it computes 2015 and later with PolicyEngine and stops at an earlier year. The `taxsim` subcommand uses TAXSIM-35 through 2025 and skips later years. The [input guide](input-guide.md#which-engine-computes-each-record) has the full table.

NBER's `taxsim35` Stata command is not part of this package. It sends every record to TAXSIM-35, and the copy NBER served on 2026-10-09 makes no reference to PolicyEngine. No interface switches engines except the ones built on `StitchedRunner`.

## From inputs to PolicyEngine variables

`PolicyEngineRunner` (`policyengine_taxsim/runners/policyengine_runner.py`) computes records with a PolicyEngine US `Microsimulation`. Rather than build one household at a time, it turns a batch of records into a dataset and simulates them together:

1. **Checks.** `BaseTaxRunner` requires a `year` column, numbers the records 1, 2, 3, ... when there is no `taxsimid` column, and converts `statefip` to an SOI `state`. `PolicyEngineRunner` then rejects state codes outside 0 to 51. The [input guide](input-guide.md#what-the-emulator-rejects) lists every check.
2. **Chunks.** PolicyEngine groups records by year and simulates up to 10,000 at a time by default. Set `--chunk-size` to change the limit.
3. **Defaults.** `TaxsimMicrosimDataset._apply_defaults_vectorized` fills missing columns and blank cells (ages 40 for adults and 10 for dependents, `mstat` 1, and so on) and converts TAXSIM-32 dependent counts to ages.
4. **People and units.** Each record becomes one household containing one tax unit, family, SPM unit and marital unit. The household has a primary taxpayer, a spouse when `mstat` is 2, and `depx` dependents. `mstat` 6 sets `is_separated` on the primary taxpayer and `cohabitating_spouses` on the unit, and PolicyEngine US then derives the filing status (separate, or head of household when a qualifying child allows it).
5. **Amounts.** Each TAXSIM column sets one PolicyEngine variable for a particular person. Per-person columns (`pwages`, `swages`, ...) go to that person. Household columns (interest, dividends, capital gains, S corporation income) are split evenly on joint returns. Pensions and Social Security follow an age rule that keeps state retirement exclusions from being lost on a younger spouse. The [input guide](input-guide.md#how-the-emulator-reads-each-column) has the generated table for every column; the mapping itself is `taxsim_to_policyengine` in `variable_mappings.yaml`, with the per-person rules in `TaxsimMicrosimDataset`.
6. **Fixed inputs.** The dataset uses these values for every record. TAXSIM-35 has no inputs for these benefits, use taxes and state payments.

<!-- BEGIN GENERATED: fixed-inputs -->
- `ak_energy_relief` = 0
- `ak_permanent_fund_dividend` = 0
- `ca_use_tax` = 0
- `co_child_care_subsidies` = 0
- `commodity_supplemental_food_program` = 0
- `early_head_start` = 0
- `free_school_meals` = 0
- `head_start` = 0
- `id_grocery_credit_qualified_months` = 12
- `il_use_tax` = 0
- `ma_covid_19_essential_employee_premium_pay_program` = 0
- `medical_expense_health_insurance_premiums` = 0
- `nc_use_tax` = 0
- `ok_use_tax` = 0
- `pa_use_tax` = 0
- `reduced_price_school_meals` = 0
- `snap` = 0
- `ssi` = 0
- `tanf` = 0
- `wic` = 0
<!-- END GENERATED: fixed-inputs -->

   For example, setting `medical_expense_health_insurance_premiums` to zero keeps imputed Medicare premiums out of state medical deductions.
7. **Temporary file.** The dataset builder writes an HDF5 file for the simulation and tries to delete it after the chunk finishes.

States: PolicyEngine always simulates a household in some state. A record with `state` 0 (no state tax) is simulated in Texas, which has no income tax, and reported as state 0. Because TAXSIM-35 files no state return for state 0, it also deducts no state or local income or sales tax, so the emulator zeroes that deduction for state-0 records. A chunk that mixes state-0 and other records is simulated twice, with and without the deduction, and each record takes the matching result.

## Adjustments at run time

After building the `Microsimulation`, `PolicyEngineRunner._build_configured_sim` holds some variables fixed to match TAXSIM-35's assumptions. It uses `_pin_input`, which keeps each value fixed in the marginal-rate calculation too. `tests/test_docs_reference.py` builds a simulation for records that meet every condition and checks that each variable it holds fixed is in this table.

| Variables | When | Why |
|---|---|---|
| `passive_partnership_s_corp_income` | Always | Classifies `scorp` income for the net investment income tax: passive by default (TAXSIM-35's convention), active with `--scorp-treatment active` |
| `state_and_local_sales_or_income_tax` | `state` 0, or `--disable-salt` | TAXSIM-35 deducts no state income or sales tax without a state return. `--disable-salt` removes the deduction for every record; the bundled TAXSIM-35 build takes it (see [known differences](#known-differences-from-taxsim-35)) |
| `takes_up_aca_if_eligible` | Always | TAXSIM has no marketplace coverage input. The emulator turns off automatic enrollment. |
| `is_full_time_student` | Always | TAXSIM has no student status input. The emulator sets it to false. |
| `eitc_demographic_eligible`, `rrc_adult_count_with_valid_ssn`, `rrc_arpa_dependents_with_valid_ssn` | `mstat` 8 | Exclude dependent filers from the EITC and recovery rebate. |
| `w2_wages_from_qualified_business`, `sstb_w2_wages_from_qualified_business` | `--assume-w2-wages` | Assumes enough W-2 wages that the QBI deduction's wage limit never binds, as TAXSIM-35 does for `pbusinc` |
| `rental_income_would_be_qualified` | Any `otherprop` | TAXSIM-35 gives no QBI deduction on `otherprop`; PolicyEngine would otherwise treat rental income as qualified |
| `mn_renters_credit_qualifying_crp` | Minnesota renters | Assumes the Certificate of Rent Paid that Minnesota's renter's credit requires and TAXSIM-35 inputs can't record |
| `ssi`, `snap`, `tanf`, `wic`, and the state SSI supplements `ca_state_supplement`, `co_state_supplement`, `ma_state_supplement`, `nm_ssi_state_supplement`, `sc_ssi_state_supplement` and `tx_ssi_state_supplement` | Always | Benefits PolicyEngine would otherwise compute; TAXSIM-35 has none, and some count as income in state credits |
| `md_local_income_tax_before_refundable_credits` | Maryland | Excludes Maryland county income tax from `siitax` |
| `ny_additional_ctc`, `ny_inflation_refund_credit`, `ny_supplemental_eitc` | New York | Payments made outside Form IT-201, which TAXSIM-35's `siitax` excludes |

## Where each output comes from

`PolicyEngineRunner._extract_vectorized_results` computes the outputs listed in `policyengine_to_taxsim` in `variable_mappings.yaml`:

- Each record's `idtl` selects its columns: 0 the standard set, 2 and 5 the full set. Cells a record didn't ask for are left blank, and columns no record asked for are dropped.
- Each output is one PolicyEngine US variable, a sum of several, or for state outputs a state-specific variable chosen by the record's state (`policyengine_taxsim/core/state_output_resolver.py`).
- `srebate` is the state tax with one-time state rebates set to 0, minus the actual state tax, computed on a second simulation with those rebates forced to 0. The rebates:

<!-- BEGIN GENERATED: one-time-rebates -->
`az_families_tax_rebate`, `co_tabor_cash_back`, `ct_child_tax_rebate`, `de_relief_rebate`, `ga_surplus_tax_rebate`, `hi_act_115_rebate`, `id_2022_rebate`, `id_special_season_rebate`, `il_income_tax_rebate`, `il_property_tax_rebate`, `in_automatic_refund_rebate`, `ma_taxpayer_refund_rebate`, `me_affordability_payment`, `me_relief_rebate`, `mt_income_tax_rebate`, `nm_2021_income_rebate`, `nm_additional_2021_income_rebate`, `nm_supplemental_2021_income_rebate`, `or_kicker`, `ri_child_tax_rebate`, `sc_2022_rebate`, `va_rebate`
<!-- END GENERATED: one-time-rebates -->

- `frate` and `srate` raise wages by $100, split between spouses in proportion to their wages, and report the change in federal or state income tax as a percentage. TAXSIM-35 uses a one-cent change in batch mode; PolicyEngine computes in 32-bit floating point, where one cent is too small.
- PolicyEngine returns 64-bit floats. It rounds amounts to cents and marginal rates to four decimal places. `StitchedRunner` preserves the precision of parsed TAXSIM amounts.
- The stdin command prints labeled reports for `idtl` 5 before the CSV for any other records.

Every output (generated from `variable_mappings.yaml`):

<!-- BEGIN GENERATED: output-sources -->
| Output | TAXSIM-35 description | Computed from | idtl |
|---|---|---|---|
| `taxsimid` | 1. Record ID: | The input value | 0, 2, 5 |
| `year` | 2. Year: | The input value | 0, 2, 5 |
| `state` | 3. State (SOI code): | The input value | 0, 2, 5 |
| `fiitax` | 4. Federal IIT Liability: | `income_tax`. Includes the net investment income tax but not the Additional Medicare Tax, which is in `fica`, `tfica` and `addmed` | 0, 2, 5 |
| `siitax` | 5. State IIT Liability: | `state_income_tax` | 0, 2, 5 |
| `fica` | 6. SS Payroll Tax Liability: | `taxsim_fica` | 0, 2, 5 |
| `frate` | 7. Federal Marginal Rate: | Change in `income_tax` when wages rise by $100, as a percentage | 0, 2, 5 |
| `srate` | 8. State Marginal Rate: | Change in `state_income_tax` when wages rise by $100, as a percentage | 0, 2, 5 |
| `ficar` | 9. Taxpayer SS Rate: | Not produced on PolicyEngine rows | 0, 2, 5 |
| `tfica` | Taxpayer share of FICA | `taxsim_tfica` | 0, 2, 5 |
| `v10` | 10. Federal AGI | `adjusted_gross_income` | 2, 5 |
| `v11` | 11. UI in AGI 1979+ | `tax_unit_taxable_unemployment_compensation` | 2, 5 |
| `v12` | 12. Social Security in AGI 84 | `tax_unit_taxable_social_security` | 2, 5 |
| `v13` | 13. Zero Bracket Amount | `standard_deduction` | 2, 5 |
| `v14` | 14. Personal Exemptions | `exemptions` | 2, 5 |
| `v15` | 15. Exemption Phaseout 1991+ | Not produced on PolicyEngine rows | 2, 5 |
| `v16` | 16. Deduction Phaseout 1991+ | Not produced on PolicyEngine rows | 2, 5 |
| `v17` | 17. Itemized Deductions | `itemized_taxable_income_deductions` | 2, 5 |
| `qbid` | QBI deduction | `qualified_business_income_deduction` | 2, 5 |
| `niit` | Net Investment Income Tax | `net_investment_income_tax` | 2, 5 |
| `addmed` | 44. Medicare Tax on Earnings | `additional_medicare_tax` | 2, 5 |
| `v18` | 18. Federal Taxable Income | `taxable_income` | 2, 5 |
| `v19` | 19. Federal Regular Tax | `tax_on_taxable_income_at_main_rates` | 2, 5 |
| `v20` | 20. Exemption Surtax 1988-96 | Not produced on PolicyEngine rows | 2, 5 |
| `v21` | 21. General Tax Credit 1975-8 | Not produced on PolicyEngine rows | 2, 5 |
| `v22` | 22. Child Tax Credit 1998+ | `ctc_value`. In years when the credit is not fully refundable, capped at `ctc_limiting_tax_liability`, so it reports the non-refundable part | 2, 5 |
| `v23` | 23  Refundable Part | Not produced on PolicyEngine rows | 2, 5 |
| `v24` | 24. Child Care Credit 1976+ | `cdcc` | 2, 5 |
| `v25` | 25. Earned Income Credit 1975 | `eitc` | 2, 5 |
| `v26` | 26. Alternative Min Income: | `amt_income` | 2, 5 |
| `v27` | 27. AMT | `alternative_minimum_tax` | 2, 5 |
| `v28` | 28. Income Tax Before Credits | `income_tax_main_rates` + `capital_gains_tax` | 2, 5 |
| `v29` | 29. FICA | `taxsim_fica` | 2, 5 |
| `v30` | 30. Household Income | Not produced on PolicyEngine rows | 2, 5 |
| `v31` | 31. Rent | Not produced on PolicyEngine rows | 2, 5 |
| `v32` | 32. AGI | A state-specific variable (41 states mapped) | 2, 5 |
| `v33` | 33. Exemptions | Not produced on PolicyEngine rows | 2, 5 |
| `v34` | 34. Standard Deduction | `state_standard_deduction` | 2, 5 |
| `v35` | 35. Itemized Deductions | `state_itemized_deductions` | 2, 5 |
| `v36` | 36. Taxable Income | A state-specific variable (43 states mapped) | 2, 5 |
| `staxbc` | Tax before credits | A state-specific variable (44 states mapped). For Delaware couples who elect to file separately on a combined return, the sum of the two separate taxes | 2, 5 |
| `srebate` | Rebate | `state_income_tax` with one-time state rebates set to 0, minus `state_income_tax` | 2, 5 |
| `v41` | Bracket Rate | Not produced on PolicyEngine rows | 2, 5 |
| `v37` | 37. Property Tax Credit | A state-specific variable (15 states mapped) | 2, 5 |
| `v38` | 38. Child Care Credit | A state-specific variable (27 states mapped) | 2, 5 |
| `v39` | 39. EIC | A state-specific variable (31 states mapped) | 2, 5 |
| `sctc` | Child Tax Credit | `taxsim_sctc` adapter (state-specific rules) | 2, 5 |
| `v40` | 40. Total Credits | `state_non_refundable_credits` + `state_refundable_credits`. Summed with one-time state rebates set to 0; they are reported in `srebate` instead | 2, 5 |
| `actc` | Additional CTC | `refundable_ctc` | 2, 5 |
| `cares` | 45. CARES Recovery Rebates | `recovery_rebate_credit` | 2, 5 |
| `senergy` | Energy/Fuel credit | Not produced on PolicyEngine rows | 2, 5 |
| `sptcr` | General/Food/Low Inc crd | Not produced on PolicyEngine rows | 2, 5 |
| `samt` | AMT | Not produced on PolicyEngine rows | 2, 5 |
<!-- END GENERATED: output-sources -->

## Records computed by TAXSIM-35

`TaxsimRunner` (`policyengine_taxsim/runners/taxsim_runner.py`) handles records before 2021:

1. Picks the TAXSIM executable for the operating system. It checks the source tree and installed package locations before the working directory.
2. Writes the records to a temporary CSV file, converting TAXSIM-32 dependent counts to ages, writing blanks as 0, writing a dependent age of 0 as 10, and keeping only the columns TAXSIM-35 accepts (ages up to `age10`).
3. Runs the bundled executable directly with the input and output files as stdin and stdout. It reads the build stamp from the CSV header and reports it on stderr with the progress messages.
4. Tries to delete both temporary files.

The runtime executables come from the `PolicyEngine/taxsim` release `v2026.12.08`. `resources/taxsimtest/README.md` describes the builds. The [security notes](security-and-deployment.md#bundled-taxsim-35-executables) list their hashes and platforms.

The bundled build `cd2026120313` covers 1960 through 2025. Keep these limits in mind.

- **State codes.** TAXSIM-35 rejects unknown codes. For `state` -1, `StitchedRunner` keeps all 51 results and preserves the order of later records.
- **`idtl` 5.** TAXSIM-35 answers `idtl` 5 with a text report. The fallback parser (`_parse_verbose_taxsim_output`) reads only some of the standard columns from it and returns one record however many were sent. `StitchedRunner` therefore asks TAXSIM-35 for `idtl` 2, and the stdin command writes the report from those columns. Each of these records gets a TAXSIM-35 run of its own, and an `idtl` 5 record with `state` -1 gets one for each state, because the bundled build can carry amounts from one record to the next. That is 51 runs for one such record, or 51 requests with `use_remote_taxsim=True`. The other records stay in one file in their order. TAXSIM-35 writes the header that its first record needs, so a file whose first record has `idtl` 0 stops with an error at a later record with `idtl` 2, with or without `idtl` 5 records in it. With `idtl` 2 first, both levels work. A remote request holds at most 2,000 records, and each request has its own first record. `TaxsimRunner` alone passes `idtl` 5 on. If the first record has it, the runner returns some of that record's standard columns (not `tfica`, and with `state` 0 not `state`) and drops the others without a message. If it comes later, the run can stop with an error or return rows from the lines of the report that aren't usable.
- **Marginal rates are 0.** The build returns `frate` and `srate` of 0.

## Versions and pinning

Results depend on the emulator’s input and output mappings, the tax rules in policyengine-us and the TAXSIM-35 build for records it computes.

**policyengine-taxsim.** Versioned in `pyproject.toml`. Each pull request adds a changelog fragment in `changelog.d/`; on merge to `main`, CI raises the version (major, minor or patch, from the fragment type), writes `CHANGELOG.md`, and publishes the release to PyPI.

**policyengine-us.** Version 3.7.0 of the emulator requires policyengine-us 2.247.2 or later. A fresh install takes the newest compatible release. The [security notes](security-and-deployment.md#python-versions) list versions by Python release.

A new policyengine-us release can change results for any year, including past years, because fixes apply to every year a rule covers. To reproduce results:

1. **Pin both packages**, for example `pip install policyengine-taxsim==3.7.0 policyengine-us==2.247.2`.
2. **Record the versions.** You can inspect package versions in Python.
   ```python
   from importlib.metadata import version

   for package in ("policyengine-taxsim", "policyengine-us", "policyengine-core"):
       print(package, version(package))
   ```
   In R, use `policyengine_versions()`.

   From version 3.7.0, `policyengine-taxsim --version` shows the package and Python versions and the TAXSIM build. The easiest way to record a run is `policyengine-taxsim --provenance run.json < input.csv > output.csv`. The [JSON record](../README.md#recording-versions) includes versions, options, hashes and row counts.
3. **Keep a copy of the packages.** PyPI can remove older releases. Save the files with `pip download` as shown in the [security notes](security-and-deployment.md#installing-without-internet-access).

**TAXSIM-35 build.** The executables ship inside the policyengine-taxsim package, so pinning policyengine-taxsim pins them too.

## Known differences from TAXSIM-35

Where the emulator knowingly differs from TAXSIM-35, as documented in this repository. The validation dashboard at [policyengine.org/us/taxsim](https://policyengine.org/us/taxsim) measures agreement record by record, and the [issue tracker](https://github.com/PolicyEngine/policyengine-taxsim/issues) records each investigated difference, many of which turned out to be TAXSIM errors.

Inputs:

- Positive `nonprop` becomes `miscellaneous_income` in every state. Negative `nonprop` becomes `alimony_expense`.
- With `mstat` 8, PolicyEngine sets `claimed_as_dependent_on_another_return` for the filer and applies the dependent standard deduction.
- Spouse columns on a non-joint return are ignored; TAXSIM-35 rejects them.
- PolicyEngine rejects `state` -1. TAXSIM-35 expands it to all states and DC.
- PolicyEngine rows accept an 11th dependent age (`age11`); TAXSIM-35 accepts 10.
- The emulator sets benefits and use taxes to zero. It assumes 12 qualifying months for the Idaho grocery credit.

Calculations:

- **Additional Medicare Tax.** PolicyEngine and the bundled TAXSIM-35 exclude this tax from `fiitax` and include it in `fica`, `tfica` and `addmed`.
- **State income tax as a federal deduction.** By default each engine deducts the state income tax it computes, up to the federal limit on state and local taxes. For a single New York filer in 2023 with $84,000 of wages and $37,000 of mortgage interest, the bundled TAXSIM-35 build `cd2026120313` returns itemized deductions (`v17`) of $39,420: the mortgage interest plus $2,420 of state income tax. `--disable-salt` removes the deduction from PolicyEngine rows only, so it moves their federal results away from this build. The [web runner](input-guide.md#the-web-runner-leaves-out-a-deduction) always sets this option.
- **One-time state rebates.** PolicyEngine counts them in the tax year they are based on. TAXSIM-35 by default counts them in the year they are paid; its option 30 (`--taxsim-opt30` in `compare`) uses PolicyEngine's convention. `srebate` reports the amount either way.
- **Maryland.** Both engines exclude county tax from `siitax`. PolicyEngine US 2.247.2 charges no income tax below the filing threshold and still pays refundable credits. For the couple in case 8 of `tests/test_md_local_tax_parity.py`, it gives a $189.73 refund. The bundled TAXSIM-35 gives zero.
- **New York.** `siitax` excludes the payments made outside Form IT-201.
- **Itemized deductions.** `mortgage` and `otheritem` are treated alike; in some states and years TAXSIM-35 leaves `otheritem` out of the state itemized deduction. See the README.
- **Active business income (`pbusinc`, `sbusinc`).** Both engines apply self-employment tax. PolicyEngine treats this income like `psemp` for the QBI deduction.
- **S corporation income and the net investment income tax.** Passive by default; see `--scorp-treatment` in the README.
- **Married filing separately.** `tests/test_married_filing_separately.py` documents the separate-return cases where the bundled TAXSIM-35 build and the emulator differ and the emulator deliberately does not copy TAXSIM-35.
- **Marginal rates.** PolicyEngine rows use a $100 wage change instead of one cent; see above. The bundled TAXSIM-35 build returns `frate` and `srate` of 0 on the records checked, so pre-2021 rows carry no usable marginal rates.
- **Payroll taxes.** `tfica` excludes employee state payroll contributions. For $52,000 of New York wages in 2023, PolicyEngine returns $7,956 in `fica` and $3,978 in `tfica`.
- **Missing outputs.** PolicyEngine omits `senergy`, `sptcr`, `samt` and the other columns marked “Not produced” in the table.

## Testing

- `tests/` runs on Linux, macOS and Windows with Python 3.11 for every pull request that is ready for review, and on `main` (`.github/workflows/ci.yml`). A draft skips it until it is marked ready.
- `tests/test_public_contract.py` and `tests/test_cli_entry_point.py` pin the public surfaces: the `policyengine-taxsim` command, the `policyengine_taxsim.runners` import path, and `PolicyEngineRunner(df).run()`.
- `tests/test_docs_reference.py` regenerates every generated block in these documents and fails if one is out of date. That catches a change in what the generator observes; text the generator adds itself, such as the $100 step in the marginal-rate rows, is tied to the code only by a marker check. `tests/test_input_guide_claims.py` checks the input guide's lists of rejected and unchecked values, and checks with random records that every amount column reaches PolicyEngine exactly once, however it is split between spouses. `tests/test_worked_example.py` runs the Python example and repeats the Stata script's handoff to the emulator. Where R is installed, as in CI's `r-package` job, it also runs the R script with a stand-in for the emulator. `tests/test_no_network.py` runs the `policyengine` subcommand on four records with an audit hook that refuses connections leaving the machine; the security notes say what that does and does not cover.
- Many tests check the emulator against output from the bundled TAXSIM-35 executable; the [comparison dashboard](https://policyengine.org/us/taxsim) runs the full comparison for each year from 2021.
