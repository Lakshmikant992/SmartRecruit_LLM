const { expect, signInAfterInvalidAttempt, test } = require('./support');

test('hiring manager sees only assigned jobs and applicants after reload', async ({ page }) => {
  await signInAfterInvalidAttempt(page, 'manager@example.test', '/hiring-manager/dashboard');
  await expect(page.getByRole('heading', { name: 'Hiring manager workspace' })).toBeVisible();
  await expect(page.locator('.hm-job-card').first()).toContainText('Manager Assigned Test Role');
  await expect(page.locator('.hm-table tbody').first()).toContainText('E2E Candidate');
  await expect(page.locator('body')).not.toContainText('Other Manager Private Role');

  await page.reload();
  await expect(page.locator('.hm-job-card').first()).toContainText('Manager Assigned Test Role');
  await expect(page.locator('body')).not.toContainText('Other Manager Private Role');

  await page.goto('/recruiter/applications');
  await expect(page).not.toHaveURL(/\/recruiter\/applications/);
});
