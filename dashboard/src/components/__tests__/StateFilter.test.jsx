import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import StateFilter from '../StateFilter';

it('allows selecting and displaying the available state-0 label', () => {
  const onStateChange = vi.fn();
  const availableStates = ['TX', 'State not specified'];
  const { rerender } = render(
    <StateFilter selectedState={null} onStateChange={onStateChange} availableStates={availableStates} />
  );
  const select = screen.getByRole('combobox', { name: 'State:' });
  const option = screen.getByRole('option', { name: 'State not specified' });

  fireEvent.change(select, { target: { value: option.value } });
  expect(onStateChange).toHaveBeenCalledWith('State not specified');
  rerender(
    <StateFilter selectedState="State not specified" onStateChange={onStateChange} availableStates={availableStates} />
  );
  expect(select).toHaveValue('State not specified');
  expect(screen.getAllByRole('option', { name: 'Texas' })).toHaveLength(1);
});
