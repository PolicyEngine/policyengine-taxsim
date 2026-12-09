import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { loadYearData } from '../../utils/dataLoader';
import DashboardContent from '../DashboardContent';

vi.mock('../GitHubIssues', () => ({ default: () => null }));
vi.mock('../../utils/dataLoader', async (importOriginal) => ({
  ...await importOriginal(),
  loadYearData: vi.fn(),
}));

it('clears a state-0 filter when the selected year has no state-0 row', async () => {
  const stateZero = {
    state: 'State not specified', households: 1, federalPct: 100, statePct: 100,
  };
  const texas = { state: 'TX', households: 2, federalPct: 100, statePct: 100 };
  vi.mocked(loadYearData).mockImplementation(async (year) => {
    const stateBreakdown = year === 2024 ? [texas] : [texas, stateZero];
    return {
      summary: {
        totalRecords: year === 2024 ? 2 : 3,
        federalMatchPct: 100,
        stateMatchPct: 100,
        stateBreakdown,
      },
    };
  });

  render(<DashboardContent />);
  const select = await screen.findByRole('combobox', { name: 'State:' });
  fireEvent.change(select, { target: { value: stateZero.state } });
  expect(screen.getByText('State not specified households')).toBeInTheDocument();

  fireEvent.click(screen.getByRole('button', { name: '2025' }));
  expect(select).toHaveValue(stateZero.state);

  fireEvent.click(screen.getByRole('button', { name: '2024' }));
  expect(select).toHaveValue('');
  expect(screen.getByText('Households compared')).toBeInTheDocument();
});
