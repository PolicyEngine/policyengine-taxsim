import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const issue = (number, extra = {}) => ({ number, title: `Issue ${number}`, labels: [], ...extra });

const page = (items) => ({ ok: true, json: async () => items });

// Answer each request from a per-repository list of pages
const fetchByRepo = (pagesByRepo) => vi.fn(async (url) => {
  const [, repo] = url.match(/repos\/PolicyEngine\/([^/]+)\/issues/);
  const pageNumber = Number(new URL(url).searchParams.get('page'));
  const pages = pagesByRepo[repo];
  if (!pages) return { ok: false, status: 500, statusText: 'Server Error' };
  return page(pages[pageNumber - 1] || []);
});

const callsFor = (fetchMock, repo) =>
  fetchMock.mock.calls.map(([url]) => url).filter((url) => url.includes(`/repos/PolicyEngine/${repo}/issues`));

describe('fetchGitHubIssues', () => {
  beforeEach(() => {
    vi.resetModules();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('reads every page of open issues in both repositories and drops pull requests', async () => {
    const first = Array.from({ length: 100 }, (_, k) => issue(400 - k));
    first[5] = issue(395, { pull_request: { url: 'https://example.test/pr' } });
    const second = [issue(300), issue(299), issue(298)];
    const fetchMock = fetchByRepo({
      'policyengine-taxsim': [first, second],
      taxsim: [[issue(30), issue(12, { pull_request: { url: 'https://example.test/pr/12' } })]],
    });
    vi.stubGlobal('fetch', fetchMock);

    const { fetchGitHubIssues } = await import('../githubApi');
    const issues = await fetchGitHubIssues();

    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(callsFor(fetchMock, 'policyengine-taxsim')[1]).toContain('page=2');
    expect(callsFor(fetchMock, 'taxsim')).toHaveLength(1);
    expect(issues).toHaveLength(103);
    expect(issues.some((item) => item.pull_request)).toBe(false);
    expect(issues.map((item) => item.number)).toContain(298);
  });

  it('tags each issue with its repository', async () => {
    vi.stubGlobal('fetch', fetchByRepo({
      'policyengine-taxsim': [[issue(1500)]],
      taxsim: [[issue(30)]],
    }));

    const { fetchGitHubIssues, formatIssue } = await import('../githubApi');
    const issues = await fetchGitHubIssues();
    const repoOf = Object.fromEntries(issues.map((item) => [item.number, formatIssue(item).repo]));

    expect(repoOf).toEqual({ 1500: 'PolicyEngine/policyengine-taxsim', 30: 'PolicyEngine/taxsim' });
  });

  it('stops after one request per repository when the first page is short', async () => {
    const fetchMock = fetchByRepo({
      'policyengine-taxsim': [[issue(2), issue(1)]],
      taxsim: [[issue(3)]],
    });
    vi.stubGlobal('fetch', fetchMock);

    const { fetchGitHubIssues } = await import('../githubApi');
    const issues = await fetchGitHubIssues();

    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(issues).toHaveLength(3);
  });

  it('keeps the issues of one repository when the other fails, and does not cache the result', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const fetchMock = fetchByRepo({ taxsim: [[issue(30)]] });
    vi.stubGlobal('fetch', fetchMock);

    const { fetchGitHubIssues } = await import('../githubApi');
    const issues = await fetchGitHubIssues();
    expect(issues.map((item) => item.number)).toEqual([30]);

    await fetchGitHubIssues();
    expect(fetchMock).toHaveBeenCalledTimes(4);
  });
});

describe('extractStateFromIssue', () => {
  const withLabels = (title, ...names) => ({ title, labels: names.map((name) => ({ name })) });

  it('reads state labels and ignores year and other labels', async () => {
    const { extractStateFromIssue } = await import('../githubApi');
    expect(extractStateFromIssue(withLabels('Does TAXSIM use the 2020 AGI limit?', 'CA', '2021', 'bug'))).toEqual(['CA']);
  });

  it('takes the first state code in the title and skips other capitals', async () => {
    const { extractStateFromIssue } = await import('../githubApi');
    expect(extractStateFromIssue(withLabels('Does TAXSIM use the IT-216 table for NY AGI?'))).toEqual(['NY']);
    expect(extractStateFromIssue(withLabels('AZ 2021 HoH 20Kpwages 5depx'))).toEqual(['AZ']);
    expect(extractStateFromIssue(withLabels('US joint -294Kpsemp 7Kssemp'))).toEqual([]);
  });

  it('reads a full state name when the title has no state code', async () => {
    const { extractStateFromIssue } = await import('../githubApi');
    expect(extractStateFromIssue(withLabels("Does taxsimtest give New York's $100-per-child Empire State child credit minimum?"))).toEqual(['NY']);
    expect(extractStateFromIssue(withLabels('Does TAXSIM use the single limit for joint Michigan seniors?'))).toEqual(['MI']);
    expect(extractStateFromIssue(withLabels('West Virginia 2024 pension exclusion'))).toEqual(['WV']);
    expect(extractStateFromIssue(withLabels('Does taxsimtest skip SECA on pbusinc?'))).toEqual([]);
  });

  it('does not repeat a state found in both the labels and the title', async () => {
    const { extractStateFromIssue } = await import('../githubApi');
    expect(extractStateFromIssue(withLabels('MI 2025 single 66page', 'MI', '2025'))).toEqual(['MI']);
  });
});
