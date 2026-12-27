import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import HouseholdCard from '../HouseholdCard';
import { clearHouseholdCausesCache } from '../../utils/householdCauses';

it('preserves an internal decimal in the displayed household ID', () => {
  render(
    <HouseholdCard
      household={{ taxsimid: '10.05', year: 2024 }}
      inputVariables={[]}
      outputVariables={[]}
    />
  );

  expect(screen.getByText('Household ID: 10.05')).toBeInTheDocument();
});

describe('known cause section', () => {
  const mismatched = (taxsimid, year) => ({
    taxsimid,
    year,
    hasMismatches: true,
    totalMismatchAmount: 120,
    inputData: {},
    differences: {},
  });

  beforeEach(() => {
    clearHouseholdCausesCache();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const renderAndExpand = (household) => {
    render(<HouseholdCard household={household} inputVariables={[]} outputVariables={[]} />);
    fireEvent.click(screen.getByText(`Household ID: ${cleanIdForTest(household.taxsimid)}`));
  };
  const cleanIdForTest = (id) => String(id).replace(/\.0$/, '');

  it('lists each side with its cause and links that open in a new tab', async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      json: async () => ({
        36: [
          { side: 'fed', gap: 10, cause: 'Capital gains rate amounts', status: 'fixed',
            links: [{ label: 'taxsim PR #80', url: 'https://github.com/PolicyEngine/taxsim/pull/80' }] },
          { side: 'state', gap: 5, cause: 'Rounding: AR table', status: 'open', links: [] },
        ],
      }),
    }));
    vi.stubGlobal('fetch', fetchMock);

    renderAndExpand(mismatched('36.0', '2023.0'));

    expect(await screen.findByText('Known cause')).toBeInTheDocument();
    expect(fetchMock.mock.calls[0][0]).toBe('/us/taxsim/data/2023/household_causes_2023.json');
    expect(screen.getByText('Federal')).toBeInTheDocument();
    expect(screen.getByText('Capital gains rate amounts')).toBeInTheDocument();
    expect(screen.getByText('State')).toBeInTheDocument();
    expect(screen.getByText('Rounding: AR table')).toBeInTheDocument();
    const link = screen.getByRole('link', { name: /taxsim PR #80/ });
    expect(link).toHaveAttribute('href', 'https://github.com/PolicyEngine/taxsim/pull/80');
    expect(link).toHaveAttribute('target', '_blank');
    expect(screen.queryByText(/No recorded cause yet/)).not.toBeInTheDocument();
  });

  it('offers a new TAXSIM issue when no cause is recorded', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ 99: [] }) })));

    renderAndExpand(mismatched('36', 2024));

    expect(await screen.findByText(/No recorded cause yet/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Report it/ })).toHaveAttribute(
      'href',
      'https://github.com/PolicyEngine/taxsim/issues/new'
    );
  });

  it('treats a missing causes file as no recorded cause', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 404, json: async () => ({}) })));

    renderAndExpand(mismatched('36', 2021));

    expect(await screen.findByText(/No recorded cause yet/)).toBeInTheDocument();
  });

  it('does not load or show causes for a matching household', async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);

    renderAndExpand({ taxsimid: '36', year: 2021, hasMismatches: false, inputData: {}, differences: {} });

    expect(screen.queryByText('Known cause')).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
