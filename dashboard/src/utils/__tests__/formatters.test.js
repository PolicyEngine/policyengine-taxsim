import { describe, expect, it } from 'vitest';
import { cleanId, formatCurrency, formatDifference, formatInputValue, getProblemAreas } from '../formatters';

describe('formatInputValue mstat labels', () => {
  it('labels the TAXSIM marital-status codes the emulator supports', () => {
    expect(formatInputValue('mstat', 1)).toBe('Single');
    expect(formatInputValue('mstat', 2)).toBe('Married Filing Jointly');
    expect(formatInputValue('mstat', 6)).toBe('Married Filing Separately');
  });

  it('falls back to the raw code for other values', () => {
    expect(formatInputValue('mstat', 8)).toBe('8');
  });
});

describe('cleanId', () => {
  it.each([
    ['12.0', '12'],
    [12, '12'],
    ['120.0', '120'],
    ['10.05', '10.05'],
    ['1.0e3', '1.0e3'],
  ])('cleans %j to %j', (input, expected) => {
    expect(cleanId(input)).toBe(expected);
  });
});

describe('formatDifference', () => {
  it.each([
    [0, '0'],
    [0.04, '0'],
    [-0.04, '0'],
    [0.4, '0'],
    [-0.4, '0'],
    [0.6, '+1'],
    [-0.6, '-1'],
    [1234.5, '+1,235'],
    [-1234.5, '-1,235'],
  ])('formats %s as %s', (difference, expected) => {
    expect(formatDifference(difference)).toBe(expected);
  });
});

describe('formatCurrency', () => {
  it('formats negative dollars with a leading minus sign', () => {
    expect(formatCurrency(-1234.5)).toBe('-$1,235');
  });

  it('formats NaN using the US currency formatter', () => {
    expect(formatCurrency(NaN)).toBe('$NaN');
  });
});

describe('getProblemAreas', () => {
  it('only flags rates strictly below 70 percent', () => {
    expect(getProblemAreas({ federalPct: 70, statePct: 70 })).toBe('None');
    expect(getProblemAreas({ federalPct: 69.9, statePct: 70 })).toBe('Federal Tax');
    expect(getProblemAreas({ federalPct: 70, statePct: 69.9 })).toBe('State Tax');
    expect(getProblemAreas({ federalPct: 69.9, statePct: 69.9 })).toBe('Federal Tax, State Tax');
  });
});
