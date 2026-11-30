import { describe, expect, it } from 'vitest';
import { createHouseholdCSV, filterHouseholds, sortHouseholds, sortStateData } from '../dataProcessing';

describe('sortHouseholds', () => {
  const first = { taxsimid: '12.0', totalMismatchAmount: 20 };
  const low = { taxsimid: '2', totalMismatchAmount: 2 };
  const second = { taxsimid: 12, totalMismatchAmount: 20 };
  const households = [first, low, second];

  it.each([
    ['taxsimid', 'asc', [low, first, second]],
    ['taxsimid', 'desc', [first, second, low]],
    ['mismatches', 'asc', [low, first, second]],
    ['mismatches', 'desc', [first, second, low]],
  ])('sorts by %s in %s order and preserves ties', (field, order, expected) => {
    expect(sortHouseholds(households, field, order)).toEqual(expected);
    expect(households).toEqual([first, low, second]);
  });
});

describe('sortStateData', () => {
  const ca = { state: 'CA', households: 10 };
  const fl = { state: 'FL', households: 2 };
  const ny = { state: 'NY' };
  const tx = { state: 'TX', households: null };

  it.each([
    ['asc', [fl, ca], [ca, fl]],
    ['desc', [ca, fl], [fl, ca]],
  ])('sorts numeric and string fields in %s order', (order, numeric, text) => {
    const original = [ca, fl];
    expect(sortStateData(original, 'households', order)).toEqual(numeric);
    expect(sortStateData(original, 'state', order)).toEqual(text);
    expect(original).toEqual([ca, fl]);
  });

  it.each([
    ['asc', [fl, ca, ny, tx]],
    ['desc', [ca, fl, ny, tx]],
  ])('places missing values last in %s order', (order, expected) => {
    expect(sortStateData([ny, ca, tx, fl], 'households', order)).toEqual(expected);
  });
});

describe('filterHouseholds', () => {
  const households = [
    { id: 'match', hasMismatches: false, hasFederalMismatch: false, hasStateMismatch: false },
    { id: 'federal', hasMismatches: true, hasFederalMismatch: true, hasStateMismatch: false },
    { id: 'state', hasMismatches: true, hasFederalMismatch: false, hasStateMismatch: true },
    { id: 'both', hasMismatches: true, hasFederalMismatch: true, hasStateMismatch: true },
  ];

  it.each([
    [false, false, false, []],
    [true, false, false, ['match']],
    [false, true, false, ['federal', 'both']],
    [false, false, true, ['state', 'both']],
    [true, true, false, ['match', 'federal', 'both']],
    [true, false, true, ['match', 'state', 'both']],
    [false, true, true, ['federal', 'state', 'both']],
    [true, true, true, ['match', 'federal', 'state', 'both']],
  ])('filters matches=%s federal=%s state=%s', (showMatches, showFederalMismatches, showStateMismatches, expected) => {
    const filters = { showMatches, showFederalMismatches, showStateMismatches };
    expect(filterHouseholds(households, filters).map(({ id }) => id)).toEqual(expected);
  });
});

describe('createHouseholdCSV', () => {
  it('keeps zero identifiers and omits empty or numeric-zero optional inputs', () => {
    const household = { inputData: { taxsimid: 7, year: 2024, state: 0, pwages: 0, swages: '', intrec: '0', stcg: null } };
    const variables = ['pwages', 'swages', 'intrec', 'stcg', 'ltcg'].map(code => ({ code }));

    expect(createHouseholdCSV(household, variables)).toBe('taxsimid,year,state,intrec\n7,2024,0,0');
  });

  it('quotes comma-containing values so they occupy one cell', () => {
    const household = { inputData: { taxsimid: 7, pwages: '1,200', depx: 2 } };
    const variables = [{ code: 'pwages' }, { code: 'depx' }];

    expect(createHouseholdCSV(household, variables)).toBe('taxsimid,pwages,depx\n7,"1,200",2');
  });
});
