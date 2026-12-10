import { useEffect, useState } from 'react';
import { loadHouseholdCauses } from '../utils/householdCauses';

// Recorded causes for one household: undefined while loading, else an array
// (empty when nothing is recorded or the year's file is missing).
export const useHouseholdCauses = (year, taxsimid, enabled = true) => {
  const [causes, setCauses] = useState(undefined);

  useEffect(() => {
    if (!enabled || year === undefined || year === null || year === '') {
      return undefined;
    }
    let active = true;
    loadHouseholdCauses(parseInt(year, 10)).then((byId) => {
      if (active) setCauses(byId[taxsimid] || []);
    });
    return () => {
      active = false;
    };
  }, [year, taxsimid, enabled]);

  return causes;
};
