// GitHub API utility for fetching open issues from the TAXSIM repositories:
// PolicyEngine/taxsim (TAXSIM source and issues since 2026-12-05) and
// PolicyEngine/policyengine-taxsim (the emulator)
import { GITHUB_CONFIG, STATE_TO_FIPS } from '../constants';

// Cache for GitHub issues to avoid repeated API calls
let issuesCache = null;
let cacheTimestamp = null;

// Read every page of open issues (not pull requests) of one repository and
// tag each issue with its "owner/name" repository.
const fetchRepoIssues = async (repoName) => {
  const repo = `${GITHUB_CONFIG.REPO_OWNER}/${repoName}`;
  const issues = [];
  // The API returns at most 100 issues per page, so read pages until a short one
  for (let page = 1; page <= GITHUB_CONFIG.MAX_ISSUE_PAGES; page += 1) {
    const response = await fetch(`${GITHUB_CONFIG.API_BASE}/repos/${repo}/issues?state=open&per_page=${GITHUB_CONFIG.ISSUES_PER_PAGE}&page=${page}`);

    if (!response.ok) {
      throw new Error(`GitHub API error for ${repo}: ${response.status} ${response.statusText}`);
    }

    const batch = await response.json();
    // The issues endpoint also lists pull requests
    issues.push(...batch.filter((item) => !item.pull_request).map((item) => ({ ...item, repo })));
    if (batch.length < GITHUB_CONFIG.ISSUES_PER_PAGE) {
      break;
    }
  }
  return issues;
};

export const fetchGitHubIssues = async () => {
  // Check cache first
  if (issuesCache && cacheTimestamp && (Date.now() - cacheTimestamp) < GITHUB_CONFIG.CACHE_DURATION) {
    return issuesCache;
  }

  // A failure in one repository must not hide the issues of the other
  const results = await Promise.allSettled(GITHUB_CONFIG.REPO_NAMES.map(fetchRepoIssues));
  const issues = [];
  let failures = 0;
  results.forEach((result) => {
    if (result.status === 'fulfilled') {
      issues.push(...result.value);
    } else {
      failures += 1;
      console.error('Error fetching GitHub issues:', result.reason);
    }
  });

  // Cache only a complete result, so a failed repository is retried
  if (failures === 0) {
    issuesCache = issues;
    cacheTimestamp = Date.now();
  }

  return issues;
};

// Full state names, for titles that spell the state out
const STATE_NAME_TO_CODE = {
  'Alabama': 'AL',
  'Alaska': 'AK',
  'Arizona': 'AZ',
  'Arkansas': 'AR',
  'California': 'CA',
  'Colorado': 'CO',
  'Connecticut': 'CT',
  'Delaware': 'DE',
  'District of Columbia': 'DC',
  'Florida': 'FL',
  'Georgia': 'GA',
  'Hawaii': 'HI',
  'Idaho': 'ID',
  'Illinois': 'IL',
  'Indiana': 'IN',
  'Iowa': 'IA',
  'Kansas': 'KS',
  'Kentucky': 'KY',
  'Louisiana': 'LA',
  'Maine': 'ME',
  'Maryland': 'MD',
  'Massachusetts': 'MA',
  'Michigan': 'MI',
  'Minnesota': 'MN',
  'Mississippi': 'MS',
  'Missouri': 'MO',
  'Montana': 'MT',
  'Nebraska': 'NE',
  'Nevada': 'NV',
  'New Hampshire': 'NH',
  'New Jersey': 'NJ',
  'New Mexico': 'NM',
  'New York': 'NY',
  'North Carolina': 'NC',
  'North Dakota': 'ND',
  'Ohio': 'OH',
  'Oklahoma': 'OK',
  'Oregon': 'OR',
  'Pennsylvania': 'PA',
  'Rhode Island': 'RI',
  'South Carolina': 'SC',
  'South Dakota': 'SD',
  'Tennessee': 'TN',
  'Texas': 'TX',
  'Utah': 'UT',
  'Vermont': 'VT',
  'Virginia': 'VA',
  'Washington': 'WA',
  'West Virginia': 'WV',
  'Wisconsin': 'WI',
  'Wyoming': 'WY',
};
// Longest names first, so "West Virginia" wins over "Virginia"
const STATE_NAME_PATTERN = new RegExp(
  `\\b(${Object.keys(STATE_NAME_TO_CODE).sort((a, b) => b.length - a.length).join('|')})\\b`,
);

const isStateCode = (code) => Object.prototype.hasOwnProperty.call(STATE_TO_FIPS, code);

// Extract state codes from issue labels and title
export const extractStateFromIssue = (issue) => {
  const stateLabels = issue.labels
    .map(label => label.name)
    .filter(isStateCode);

  // Also check the title for a state code, skipping other capitals such as "IT-214" or "US",
  // then for a full state name ("New York's", "Michigan"), as PolicyEngine/taxsim titles use
  const titleState =
    (issue.title.match(/\b[A-Z]{2}\b/g) || []).find(isStateCode) ||
    STATE_NAME_TO_CODE[(issue.title.match(STATE_NAME_PATTERN) || [])[0]];
  if (titleState && !stateLabels.includes(titleState)) {
    stateLabels.push(titleState);
  }

  return stateLabels;
};

// Group issues by state
export const groupIssuesByState = (issues) => {
  const stateIssues = {};
  
  issues.forEach(issue => {
    const states = extractStateFromIssue(issue);
    
    if (states.length === 0) {
      // Issues without state labels go to 'N/A' category
      if (!stateIssues['N/A']) {
        stateIssues['N/A'] = [];
      }
      stateIssues['N/A'].push(issue);
    } else {
      // Add issue to each state it's associated with
      states.forEach(state => {
        if (!stateIssues[state]) {
          stateIssues[state] = [];
        }
        stateIssues[state].push(issue);
      });
    }
  });
  
  return stateIssues;
};

// Get issues for a specific state
export const getIssuesForState = (issues, stateCode) => {
  if (!stateCode) return [];
  
  return issues.filter(issue => {
    const states = extractStateFromIssue(issue);
    return states.includes(stateCode);
  });
};

// Format issue data for display
export const formatIssue = (issue) => {
  return {
    id: issue.id,
    number: issue.number,
    title: issue.title,
    body: issue.body,
    state: issue.state,
    created_at: issue.created_at,
    updated_at: issue.updated_at,
    html_url: issue.html_url,
    repo: issue.repo,
    labels: issue.labels.map(label => label.name),
    assignee: issue.assignee?.login,
    author: issue.user?.login
  };
};
