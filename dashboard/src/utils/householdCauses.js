// Known causes of TAXSIM vs PolicyEngine differences per household, written by
// scripts/build_household_causes.py to public/data/<year>/household_causes_<year>.json:
// { "<taxsimid>": [{ side: "fed" | "state", gap, cause, status, links: [{ label, url }] }] }
import { assetUrl } from './basePath';

export const NEW_TAXSIM_ISSUE_URL = 'https://github.com/PolicyEngine/taxsim/issues/new';

// One request per year; every card of that year shares the promise
const causesByYear = new Map();

export const loadHouseholdCauses = (year) => {
  const key = String(year);
  if (!causesByYear.has(key)) {
    const url = assetUrl(`/data/${key}/household_causes_${key}.json`);
    const promise = fetch(url)
      .then((response) => (response.ok ? response.json() : {}))
      // A missing or malformed file means no recorded causes, never a broken page
      .catch(() => ({}))
      .then((data) => (data && typeof data === 'object' && !Array.isArray(data) ? data : {}));
    causesByYear.set(key, promise);
  }
  return causesByYear.get(key);
};

export const clearHouseholdCausesCache = () => {
  causesByYear.clear();
};

export const SIDE_LABELS = { fed: 'Federal', state: 'State' };
