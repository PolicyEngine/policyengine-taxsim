import { useMemo } from 'react';
import { OUTPUT_VARIABLES, INPUT_FIELDS, MISMATCH_TOLERANCE } from '../constants';
import { getRowStateName, getStateName } from '../utils/dataLoader';
import { filterHouseholds, sortHouseholds } from '../utils/dataProcessing';
import { cleanId } from '../utils/formatters';

export const useHouseholdData = (data, selectedState, householdFilters) => {
  return useMemo(() => {
    if (!data?.taxsimResults || !data?.policyengineResults || !selectedState) {
      return [];
    }

    const { taxsimResults, policyengineResults, federalMismatches, stateMismatches } = data;
    const stateName = getStateName(selectedState);
    const isSelectedState = (row) => getRowStateName(row) === stateName;
    const filteredTaxsim = taxsimResults.filter(isSelectedState);
    const selectedIds = new Set(filteredTaxsim.map(row => cleanId(row.taxsimid)));
    const filteredPE = policyengineResults.filter(row => selectedIds.has(cleanId(row.taxsimid)));
    const filteredFederalMismatches = federalMismatches?.filter(isSelectedState) || [];
    const filteredStateMismatches = stateMismatches?.filter(isSelectedState) || [];

    // Create a combined mismatch lookup for input data
    const mismatchInputData = new Map();
    
    // Add federal mismatch data (contains input variables)
    filteredFederalMismatches.forEach(item => {
      const id = cleanId(item.taxsimid);
      mismatchInputData.set(id, item);
    });
    
    // Add state mismatch data (contains input variables) - merge with existing
    filteredStateMismatches.forEach(item => {
      const id = cleanId(item.taxsimid);
      if (!mismatchInputData.has(id)) {
        mismatchInputData.set(id, item);
      }
    });

    const households = [];

    filteredTaxsim.forEach(taxsimRecord => {
      // Find matching PolicyEngine record
      const peRecord = filteredPE.find(pe => {
        const peId = cleanId(pe.taxsimid);
        const taxsimId = cleanId(taxsimRecord.taxsimid);
        return peId === taxsimId;
      });

      if (peRecord) {
        // Calculate differences for key variables
        const differences = {};
        let hasFederalMismatch = false;
        let hasStateMismatch = false;
        let federalMismatchAmount = 0;
        let stateMismatchAmount = 0;

        OUTPUT_VARIABLES.forEach(variable => {
          const taxsimValue = parseFloat(taxsimRecord[variable.code]) || 0;
          const peValue = parseFloat(peRecord[variable.code]) || 0;
          const diff = taxsimValue - peValue;
          
          differences[variable.code] = {
            taxsim: taxsimValue,
            policyengine: peValue,
            difference: diff,
            hasMismatch: Math.abs(diff) > MISMATCH_TOLERANCE
          };

          // Track federal and state mismatches separately
          if (variable.code === 'fiitax' && Math.abs(diff) > MISMATCH_TOLERANCE) {
            hasFederalMismatch = true;
            federalMismatchAmount = Math.abs(diff);
          }
          if (variable.code === 'siitax' && Math.abs(diff) > MISMATCH_TOLERANCE) {
            hasStateMismatch = true;
            stateMismatchAmount = Math.abs(diff);
          }
        });

        // Determine if household is a match (no mismatches in either federal or state)
        const hasMismatches = hasFederalMismatch || hasStateMismatch;
        const totalMismatchAmount = federalMismatchAmount + stateMismatchAmount;

        // Get input data from consolidated results or fallback to mismatch files
        const householdId = cleanId(taxsimRecord.taxsimid);
        
        // Use consolidated data first (has input data for all households)
        let inputData = {};
        
        // Copy input fields from the taxsim record
        INPUT_FIELDS.forEach(field => {
          if (taxsimRecord[field] !== undefined) {
            inputData[field] = taxsimRecord[field];
          }
        });
        
        // Fallback to mismatch data if consolidated data is not available or incomplete
        const legacyInputData = mismatchInputData.get(householdId) || {};
        Object.keys(legacyInputData).forEach(key => {
          if (inputData[key] === undefined || inputData[key] === null) {
            inputData[key] = legacyInputData[key];
          }
        });

        households.push({
          taxsimid: taxsimRecord.taxsimid,
          year: taxsimRecord.year,
          state: taxsimRecord.state,
          hasMismatches,
          hasFederalMismatch,
          hasStateMismatch,
          totalMismatchAmount,
          federalMismatchAmount,
          stateMismatchAmount,
          differences,
          taxsimRecord,
          peRecord,
          inputData // Include input variables from mismatch data
        });
      }
    });

    const filteredHouseholds = filterHouseholds(households, householdFilters);
    return sortHouseholds(filteredHouseholds, householdFilters.sortBy, householdFilters.sortOrder);
  }, [data, selectedState, householdFilters]);
};