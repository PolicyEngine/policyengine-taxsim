import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import HouseholdCard from '../HouseholdCard';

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
