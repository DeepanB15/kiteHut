import { expect, test } from '@playwright/test';

const repositoryList = '**/api/v1/repositories';
const repositoryUrl = 'https://github.com/example/sample-project';

test.beforeEach(async ({ page }) => {
  await page.route('**/api/v1/notifications**', async (route) => {
    await route.fulfill({ json: { notifications: [], total: 0, unread_count: 0 } });
  });
});

test('starts with KiteHut branding and navigates to an empty repository state', async ({ page }) => {
  await page.route(repositoryList, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 250));
    await route.fulfill({ json: { repositories: [] } });
  });

  await page.goto('/');
  await expect(page).toHaveTitle('KiteHut | Repository Intelligence');
  await expect(page.getByRole('heading', { name: 'KiteHut' })).toBeVisible();
  await page.getByRole('link', { name: 'Repositories' }).click();

  await expect(page.getByText('Loading repositories...')).toBeVisible();
  await expect(page.getByText('No repositories analyzed yet. Go to Analyze to get started.')).toBeVisible();
});

test('lists a repository and starts an analysis with visible progress', async ({ page }) => {
  await page.route(repositoryList, async (route) => {
    await route.fulfill({
      json: {
        repositories: [{
          id: 7,
          github_url: repositoryUrl,
          owner: 'example',
          name: 'sample-project',
          default_branch: 'main',
          first_analyzed_at: null,
          last_analyzed_at: null,
          analysis_count: 2,
        }],
      },
    });
  });

  await page.route('**/api/v1/analyze', async (route) => {
    expect(route.request().method()).toBe('POST');
    expect(route.request().postDataJSON().repository_url).toBe(repositoryUrl);
    await route.fulfill({
      status: 202,
      json: { job_id: 'job-123', repository_url: repositoryUrl, status: 'PENDING', created_at: new Date().toISOString() },
    });
  });
  await page.route('**/api/v1/jobs/job-123', async (route) => {
    await route.fulfill({
      json: {
        job_id: 'job-123',
        repository_url: repositoryUrl,
        job_type: 'REPOSITORY',
        status: 'SCANNING',
        current_stage: 'SCANNING',
        message: 'Scanning repository files',
        error_message: null,
        analysis_run_id: null,
        pr_analysis_id: null,
        created_at: new Date().toISOString(),
        updated_at: new Date().toISOString(),
        completed_at: null,
      },
    });
  });

  await page.goto('/repositories');
  await expect(page.getByRole('link', { name: 'example/sample-project' })).toBeVisible();
  await page.getByRole('link', { name: 'Analyze', exact: true }).click();
  await page.getByPlaceholder('https://github.com/owner/repo').fill(repositoryUrl);
  await page.getByRole('button', { name: 'Analyze Repository' }).click();

  await expect(page).toHaveURL(/\/jobs\/job-123$/);
  await expect(page.getByText('Scanning repository files')).toBeVisible();
  await expect(page.getByText('Scanning', { exact: true })).toBeVisible();
});

test('shows analysis request errors to the user', async ({ page }) => {
  await page.route('**/api/v1/analyze', async (route) => {
    await route.fulfill({ status: 400, json: { detail: 'Repository URL is not allowed.' } });
  });

  await page.goto('/');
  await page.getByPlaceholder('https://github.com/owner/repo').fill(repositoryUrl);
  await page.getByRole('button', { name: 'Analyze Repository' }).click();

  await expect(page.getByText('Repository URL is not allowed.')).toBeVisible();
});

test('shows a clear backend unavailable state for repository listing', async ({ page }) => {
  await page.route(repositoryList, async (route) => {
    await route.fulfill({ status: 503, json: { detail: 'Backend unavailable' } });
  });

  await page.goto('/repositories');
  await expect(page.getByText('Failed to load repositories')).toBeVisible();
});
