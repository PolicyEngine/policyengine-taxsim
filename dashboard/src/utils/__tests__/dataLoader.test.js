import { renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { FIPS_TO_STATE } from '../../constants';
import { useHouseholdData } from '../../hooks/useHouseholdData';
import { clearDataCache, getRowStateName, getStateName, loadYearData } from '../dataLoader';

const year = 2024;
const dataPath = `/us/taxsim/data/${year}`;
const summaryUrl = `${dataPath}/summary_${year}.json`;
const reportUrl = `${dataPath}/comparison_report_${year}.txt`;
const resultsUrl = `${dataPath}/comparison_results_${year}.csv`;

// Spacing and percentage precision follow ComparisonStatistics.detailed_report().
const realStatesReport = `============================================================
TAXSIM vs PolicyEngine Comparison Results
============================================================
Total Records Processed: 1,003

Federal Income Tax Comparison:
-----------------------------------
  Matches:     809 (80.66%)
  Mismatches:  194
  Tolerance:   ±$15

State Income Tax Comparison:
--------------------------------
  Matches:     682 (68.00%)
  Mismatches:  321
  Tolerance:   ±$15

State-by-State Breakdown:
---------------------------
State  Households Fed Matches State Matches Fed %    State %\x20
-----------------------------------------------------------------
CA     1000       807         679          80.7   % 67.9   %
FL     3          2           3            66.7   % 100.0  %

============================================================`;

const stateZeroReport = `============================================================
TAXSIM vs PolicyEngine Comparison Results
============================================================
Total Records Processed: 1,005

Federal Income Tax Comparison:
-----------------------------------
  Matches:     810 (80.60%)
  Mismatches:  195
  Tolerance:   ±$15

State Income Tax Comparison:
--------------------------------
  Matches:     684 (68.06%)
  Mismatches:  321
  Tolerance:   ±$15

State-by-State Breakdown:
---------------------------
State               Households Fed Matches State Matches Fed %    State %\x20
------------------------------------------------------------------------------
CA                  1000       807         679          80.7   % 67.9   %
FL                  3          2           3            66.7   % 100.0  %
State not specified 2          1           2            50.0   % 100.0  %

============================================================`;

const realStateRows = [
  { state: 'CA', households: 1000, federalMatches: 807, stateMatches: 679, federalPct: 80.7, statePct: 67.9 },
  { state: 'FL', households: 3, federalMatches: 2, stateMatches: 3, federalPct: 66.7, statePct: 100 },
];

// Synthetic rows. PolicyEngine rows are out of order and household 4 has no pair.
// ID 1 has a $20 tolerance (wages plus interest), ID 2 has $10, and ID 3 has zero income.
const resultsCsv = [
  'taxsimid,source,state,state_code,pwages,intrec,fiitax,siitax,federal_match,state_match',
  '1,taxsim,5,,1000,1000,100,50,False,True',
  '2,taxsim,5,CA,1000,0,100,50,True,False',
  '3,taxsim,5,CA,0,0,0,0,True,False',
  '4,taxsim,10,,1000,0,100,50,False,True',
  '5,taxsim,10,FL,1000,0,100,50,False,False',
  '5,policyengine,10,FL,1000,0,109,59,False,False',
  '3,policyengine,5,CA,0,0,100,100,True,False',
  '1,policyengine,5,CA,1000,1000,119,70,False,True',
  '2,policyengine,5,CA,1000,0,110,59,True,False',
].join('\n');

const precomputedSummary = {
  totalRecords: 100,
  federalMatchPct: 81.25,
  stateMatchPct: 79.5,
  federalMatchPctRel: 90,
  stateBreakdown: [{ state: 'TX', households: 100 }],
};

describe('loadYearData', () => {
  let files;
  let fetchMock;

  beforeEach(() => {
    clearDataCache();
    files = new Map();
    fetchMock = vi.fn(async (url) => {
      if (!files.has(url)) return { ok: false, status: 404 };
      return { ok: true, text: async () => files.get(url) };
    });
    vi.stubGlobal('fetch', fetchMock);
    vi.spyOn(console, 'error').mockImplementation(() => {});
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    clearDataCache();
  });

  it.each([
    ['precomputed', precomputedSummary],
    ['zero-record', { totalRecords: 0, federalMatchPct: 0, stateMatchPct: 0, stateBreakdown: [] }],
  ])('returns the %s JSON summary unchanged', async (_label, summary) => {
    files.set(summaryUrl, JSON.stringify(summary));
    files.set(resultsUrl, resultsCsv);

    expect((await loadYearData(year)).summary).toEqual(summary);
    expect(fetchMock.mock.calls).toEqual([[summaryUrl], [resultsUrl]]);
  });

  it.each([
    ['real states only', realStatesReport, {
      totalRecords: 1003, federalMatchPct: 80.66, stateMatchPct: 68, stateBreakdown: realStateRows,
    }],
    ['state 0', stateZeroReport, {
      totalRecords: 1005, federalMatchPct: 80.6, stateMatchPct: 68.06,
      stateBreakdown: [
        ...realStateRows,
        { state: 'State not specified', households: 2, federalMatches: 1, stateMatches: 2, federalPct: 50, statePct: 100 },
      ],
    }],
  ])('parses a legacy report with %s', async (_label, report, expected) => {
    files.set(reportUrl, report);
    files.set(resultsUrl, resultsCsv);

    expect((await loadYearData(year)).summary).toEqual(expected);
    expect(fetchMock.mock.calls).toEqual([[summaryUrl], [reportUrl], [resultsUrl]]);
  });

  it('derives absolute and relative matches from the CSV when both summaries are missing', async () => {
    files.set(resultsUrl, resultsCsv);

    const { summary } = await loadYearData(year);
    expect(summary.stateBreakdown.reduce((sum, row) => sum + row.households, 0)).toBe(summary.totalRecords);
    expect(summary).toEqual({
      totalRecords: 5,
      federalMatchPct: 40, // Flags match for IDs 2 and 3.
      stateMatchPct: 40, // Flags match for IDs 1 and 4.
      federalMatchPctRel: 60, // IDs 1 and 5 by tolerance, ID 3 by flag.
      stateMatchPctRel: 60, // IDs 2 and 5 by tolerance, ID 4 by flag.
      stateBreakdown: [
        {
          state: 'CA', households: 3, federalMatches: 2, stateMatches: 1,
          federalPct: 67, statePct: 33, federalPctRel: 67, statePctRel: 33,
        },
        {
          state: 'FL', households: 2, federalMatches: 0, stateMatches: 1,
          federalPct: 0, statePct: 50, federalPctRel: 50, statePctRel: 100,
        },
      ],
    });
    expect(fetchMock.mock.calls).toEqual([[summaryUrl], [reportUrl], [resultsUrl]]);
  });

  it.each([
    ['the legacy report', stateZeroReport],
    ['the CSV fallback', null],
  ])('shows state-0 households in the inspector using %s', async (_label, report) => {
    if (report) files.set(reportUrl, report);
    files.set(resultsUrl, [
      'taxsimid,source,state,state_code,fiitax,siitax,federal_match,state_match',
      '1,taxsim,0.0,TX,0,0,True,True',
      '1,policyengine,,,0,0,True,True',
      '2,taxsim,44,TX,0,0,True,True',
      '2,policyengine,44,TX,0,0,True,True',
      '3,taxsim,,TX,0,0,True,True',
      '3,policyengine,44,TX,0,0,True,True',
    ].join('\n'));

    const data = await loadYearData(year);
    const state = data.summary.stateBreakdown.find(row => row.state === 'State not specified');
    const filters = { showMatches: true, sortBy: 'taxsimid', sortOrder: 'asc' };
    expect(state).toMatchObject({ households: 2 });
    const { result, rerender } = renderHook(
      (selectedState) => useHouseholdData(data, selectedState, filters),
      { initialProps: state.state },
    );

    expect(result.current.map(({ taxsimid }) => taxsimid)).toEqual(['1', '3']);
    rerender('TX');
    expect(result.current.map(({ taxsimid }) => taxsimid)).toEqual(['2']);
  });

  it('reuses fetched files until clearDataCache is called', async () => {
    files.set(summaryUrl, JSON.stringify(precomputedSummary));
    files.set(resultsUrl, resultsCsv);

    const first = await loadYearData(year);
    expect(await loadYearData(year)).toEqual(first);
    expect(fetchMock.mock.calls).toEqual([[summaryUrl], [resultsUrl]]);

    clearDataCache();
    expect(await loadYearData(year)).toEqual(first);
    expect(fetchMock.mock.calls).toEqual([[summaryUrl], [resultsUrl], [summaryUrl], [resultsUrl]]);
  });

  it('retries a failed fetch while reusing successfully fetched files', async () => {
    files.set(resultsUrl, resultsCsv);
    fetchMock.mockRejectedValueOnce(new Error('Network error'));

    await loadYearData(year);
    expect(fetchMock.mock.calls).toEqual([[summaryUrl], [reportUrl], [resultsUrl]]);

    files.set(summaryUrl, JSON.stringify(precomputedSummary));
    expect((await loadYearData(year)).summary).toEqual(precomputedSummary);
    expect(fetchMock.mock.calls).toEqual([[summaryUrl], [reportUrl], [resultsUrl], [summaryUrl]]);
  });
});

describe('getStateName', () => {
  it('maps explicit zero and missing states to the report label', () => {
    for (const code of [0, '0', '0.0', '', ' ', undefined, null, NaN, 'NaN']) {
      expect(getStateName(code)).toBe('State not specified');
    }
  });

  it('passes two-letter state codes through', () => {
    for (const state of Object.values(FIPS_TO_STATE)) {
      expect(getStateName(state)).toBe(state);
    }
  });

  it('maps numeric TAXSIM SOI codes', () => {
    for (const [code, state] of Object.entries(FIPS_TO_STATE)) {
      expect(getStateName(Number(code))).toBe(state);
    }
  });

  it('maps numeric-string TAXSIM SOI codes, including two-digit codes', () => {
    for (const [code, state] of Object.entries(FIPS_TO_STATE)) {
      expect(getStateName(code)).toBe(state);
    }
  });
});

describe('getRowStateName', () => {
  it('uses the postal code when a row has no raw state field', () => {
    expect(getRowStateName({ state_code: 'TX' })).toBe('TX');
  });
});
