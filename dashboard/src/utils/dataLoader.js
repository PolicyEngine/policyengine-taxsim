import Papa from 'papaparse';
import { FIPS_TO_STATE, RELATIVE_TOLERANCE_PCT } from '../constants';
import { assetUrl } from './basePath';

// Gross-income proxy used as the denominator for relative-tolerance matching.
// Mirrors the headline TAXSIM input categories that flow into AGI; we use a
// proxy rather than v10 (AGI) because the dashboard CSV does not always carry
// the v10 column. Keeping it as a sum-of-inputs means it is identical for the
// TAXSIM and PolicyEngine rows of the same household, so the denominator is
// stable across the pair.
const num = (v) => {
  const n = parseFloat(v);
  return Number.isFinite(n) ? n : 0;
};

const grossIncome = (row) =>
  num(row.pwages) +
  num(row.swages) +
  num(row.psemp) +
  num(row.ssemp) +
  num(row.intrec) +
  num(row.dividends) +
  Math.max(num(row.stcg), 0) +
  Math.max(num(row.ltcg), 0) +
  num(row.otherprop) +
  num(row.nonprop) +
  num(row.pensions) +
  0.85 * num(row.gssi) +
  num(row.pui) +
  num(row.sui);

// Parse the comparison report text file
const parseComparisonReport = (text) => {
  const lines = text.split('\n');
  
  // Extract total records
  const totalRecordsLine = lines.find(line => line.includes('Total Records Processed:'));
  const totalRecords = totalRecordsLine ? parseInt(totalRecordsLine.split(':')[1].trim().replace(/,/g, '')) : 0;
  
  // Extract federal match data - look for the first "Matches:" line
  const federalMatchLine = lines.find(line => line.includes('Matches:') && line.includes('(') && line.includes('%'));
  const federalMatches = federalMatchLine ? parseFloat(federalMatchLine.split('(')[1].split('%')[0]) : 0;
  
  // Extract state match data - look for the second "Matches:" line by filtering out the first one
  const allMatchLines = lines.filter(line => line.includes('Matches:') && line.includes('(') && line.includes('%'));
  const stateMatchLine = allMatchLines.length > 1 ? allMatchLines[1] : null;
  const stateMatches = stateMatchLine ? parseFloat(stateMatchLine.split('(')[1].split('%')[0]) : 0;
  
  // Parse state breakdown
  const stateBreakdown = [];
  const stateDataStartIndex = lines.findIndex(line => /^State\s+Households\b/.test(line));
  
  if (stateDataStartIndex > -1) {
    for (let i = stateDataStartIndex + 2; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line || line.includes('=====')) break;
      
      const row = line.match(/^(.+?)\s+(\d+)\s+(\d+)\s+(\d+)\s+([\d.]+)\s*%\s+([\d.]+)\s*%$/);
      if (row) {
        const [, state, households, federalMatches, stateMatches, federalPct, statePct] = row;
        stateBreakdown.push({
          state,
          households: Number(households),
          federalMatches: Number(federalMatches),
          stateMatches: Number(stateMatches),
          federalPct: Number(federalPct),
          statePct: Number(statePct),
        });
      }
    }
  }
  
  return {
    totalRecords,
    federalMatchPct: federalMatches,
    stateMatchPct: stateMatches,
    stateBreakdown
  };
};

// Global cache for loaded data
const dataCache = new Map();

// Load CSV data with caching
const loadCSVData = async (url) => {
  // Check cache first
  if (dataCache.has(url)) {
    // Loading from cache
    return dataCache.get(url);
  }

  try {
    // Loading from server
    const response = await fetch(url);
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    const text = await response.text();
    
    return new Promise((resolve, reject) => {
      Papa.parse(text, {
        header: true,
        complete: (results) => {
          if (results.errors.length > 0) {
            console.warn('CSV parsing warnings:', results.errors);
          }
          // Cache the results
          dataCache.set(url, results.data);
          resolve(results.data);
        },
        error: (error) => reject(error)
      });
    });
  } catch (error) {
    console.error(`Error loading CSV from ${url}:`, error);
    throw error;
  }
};

// Load text data with caching
const loadTextData = async (url) => {
  // Check cache first
  if (dataCache.has(url)) {
    // Loading from cache
    return dataCache.get(url);
  }

  try {
    // Loading from server
    const response = await fetch(url);
    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`);
    }
    const text = await response.text();
    // Cache the results
    dataCache.set(url, text);
    return text;
  } catch (error) {
    console.error(`Error loading text from ${url}:`, error);
    throw error;
  }
};

// Main function to load all data for a given year
export const loadYearData = async (year) => {
  const baseUrl = assetUrl(`/data/${year}`);
  
  try {
    // Prefer a precomputed full-eCPS summary (instant, no client-side parse of
    // the 100MB+ raw comparison file). When present, this carries the exact
    // overall + per-state match rates at both tolerances over all records, so
    // the headline reflects the full population while only a small record
    // sample is loaded below for the drill-down browser.
    let summary = {};
    let hasSummaryJson = false;
    try {
      const summaryJson = await loadTextData(`${baseUrl}/summary_${year}.json`);
      summary = JSON.parse(summaryJson);
      hasSummaryJson = true;
    } catch (summaryError) {
      // Fall back to the legacy comparison report, else derive from the CSV.
      try {
        const reportText = await loadTextData(`${baseUrl}/comparison_report_${year}.txt`);
        summary = parseComparisonReport(reportText);
      } catch (reportError) {
        // No report either - will extract summary from consolidated data below.
        summary = {
          totalRecords: 0,
          federalMatchPct: 0,
          stateMatchPct: 0,
          stateBreakdown: []
        };
      }
    }

    // Load consolidated comparison results (new format)
    let consolidatedResults = [];
    let federalMismatches = [];
    let stateMismatches = [];
    let taxsimResults = [];
    let policyengineResults = [];
    
    try {
      consolidatedResults = await loadCSVData(`${baseUrl}/comparison_results_${year}.csv`);
      
      // Extract data from consolidated format for backward compatibility
      if (consolidatedResults.length > 0) {
        // Separate TAXSIM and PolicyEngine records
        taxsimResults = consolidatedResults.filter(row => row.source === 'taxsim');
        policyengineResults = consolidatedResults.filter(row => row.source === 'policyengine');
        
        // Extract mismatches (records where match status is false)
        federalMismatches = consolidatedResults.filter(row => row.federal_match === 'False' || row.federal_match === false);
        stateMismatches = consolidatedResults.filter(row => row.state_match === 'False' || row.state_match === false);
        
        // Successfully loaded consolidated results
        
        // If we don't have a summary report, extract basic stats from consolidated data
        if (!hasSummaryJson && summary.totalRecords === 0 && taxsimResults.length > 0) {
          // Index PolicyEngine rows by taxsimid for pairing with TAXSIM rows.
          const peByTaxsimid = new Map();
          policyengineResults.forEach((row) => {
            if (row.taxsimid !== undefined && row.taxsimid !== null) {
              peByTaxsimid.set(String(row.taxsimid), row);
            }
          });

          const totalRecords = taxsimResults.length;
          const federalMatches = taxsimResults.filter(row => row.federal_match === 'True' || row.federal_match === true).length;
          const stateMatches = taxsimResults.filter(row => row.state_match === 'True' || row.state_match === true).length;

          // Track relative-tolerance counts in the same single pass.
          let federalMatchesRel = 0;
          let stateMatchesRel = 0;
          // Generate state breakdown from consolidated data
          const stateStats = {};

          // Group records by state
          taxsimResults.forEach(row => {
            const state = getRowStateName(row);
            if (!stateStats[state]) {
              stateStats[state] = {
                households: 0,
                federalMatches: 0,
                stateMatches: 0,
                federalMatchesRel: 0,
                stateMatchesRel: 0,
              };
            }

            stateStats[state].households++;
            if (row.federal_match === 'True' || row.federal_match === true) {
              stateStats[state].federalMatches++;
            }
            if (row.state_match === 'True' || row.state_match === true) {
              stateStats[state].stateMatches++;
            }

            // Relative-tolerance check: |PE − TAXSIM| < 1% of gross income.
            // Pairs without a PE counterpart fall back to the boolean flag so
            // the metric still reports a sensible default.
            const peRow = peByTaxsimid.get(String(row.taxsimid));
            const denom = grossIncome(row);
            if (peRow && denom > 0) {
              const fedDiff = Math.abs(num(peRow.fiitax) - num(row.fiitax));
              const stateDiff = Math.abs(num(peRow.siitax) - num(row.siitax));
              const tol = denom * RELATIVE_TOLERANCE_PCT;
              if (fedDiff < tol) {
                federalMatchesRel++;
                stateStats[state].federalMatchesRel++;
              }
              if (stateDiff < tol) {
                stateMatchesRel++;
                stateStats[state].stateMatchesRel++;
              }
            } else {
              if (row.federal_match === 'True' || row.federal_match === true) {
                federalMatchesRel++;
                stateStats[state].federalMatchesRel++;
              }
              if (row.state_match === 'True' || row.state_match === true) {
                stateMatchesRel++;
                stateStats[state].stateMatchesRel++;
              }
            }
          });

          // Convert to array format expected by dashboard
          const stateBreakdown = Object.entries(stateStats).map(([state, stats]) => ({
            state: state,
            households: stats.households,
            federalMatches: stats.federalMatches,
            stateMatches: stats.stateMatches,
            federalPct: Math.round((stats.federalMatches / stats.households) * 100),
            statePct: Math.round((stats.stateMatches / stats.households) * 100),
            federalPctRel: Math.round((stats.federalMatchesRel / stats.households) * 100),
            statePctRel: Math.round((stats.stateMatchesRel / stats.households) * 100),
          }));

          summary = {
            totalRecords: totalRecords,
            federalMatchPct: Math.round((federalMatches / totalRecords) * 100),
            stateMatchPct: Math.round((stateMatches / totalRecords) * 100),
            federalMatchPctRel: Math.round((federalMatchesRel / totalRecords) * 100),
            stateMatchPctRel: Math.round((stateMatchesRel / totalRecords) * 100),
            stateBreakdown: stateBreakdown
          };
          // Generated summary with state breakdown from consolidated data
        }
      }
    } catch (error) {
      // Consolidated results not found, trying legacy format
      
      // Fallback to old format for backward compatibility
      try {
        federalMismatches = await loadCSVData(`${baseUrl}/federal_mismatches_${year}.csv`);
        stateMismatches = await loadCSVData(`${baseUrl}/state_mismatches_${year}.csv`);
        taxsimResults = await loadCSVData(`${baseUrl}/taxsim_results_${year}.csv`);
        policyengineResults = await loadCSVData(`${baseUrl}/policyengine_results_${year}.csv`);
        // Using legacy format files
      } catch (legacyError) {
        // Neither consolidated nor legacy files found
      }
    }
    
    return {
      year,
      summary,
      federalMismatches,
      stateMismatches,
      taxsimResults,
      policyengineResults,
      consolidatedResults
    };
  } catch (error) {
    console.error(`Error loading data for year ${year}:`, error);
    throw error;
  }
};

const NO_STATE_LABEL = 'State not specified';

export const getStateName = (stateCode) => {
  const soiCode = typeof stateCode === 'string' ? Number(stateCode) : stateCode;
  if (soiCode == null || soiCode === 0 || Number.isNaN(stateCode)) return NO_STATE_LABEL;
  if (Number.isNaN(soiCode) && /^[+-]?nan$/i.test(stateCode.trim())) return NO_STATE_LABEL;
  return FIPS_TO_STATE[soiCode] || stateCode;
};

export const getRowStateName = ({ state, state_code: stateCode }) => {
  const rawState = typeof state === 'string' ? state.trim() : state;
  // Older exports could use the Texas calculation proxy as the state-0 label.
  if (rawState != null && rawState !== '' && Number(rawState) === 0) return NO_STATE_LABEL;
  const postalCode = typeof stateCode === 'string' ? stateCode.trim() : stateCode;
  return getStateName(postalCode || rawState);
};

// Utility function to clear cache if needed
export const clearDataCache = () => {
  dataCache.clear();
  // Data cache cleared
};

// Utility function to get cache info
export const getCacheInfo = () => {
  return {
    size: dataCache.size,
    keys: Array.from(dataCache.keys())
  };
};
