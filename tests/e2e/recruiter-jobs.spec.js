const { expect, signInAfterInvalidAttempt, test } = require('./support');

test('recruiter creates and edits an assigned job with changes persisted', async ({ page }) => {
  await signInAfterInvalidAttempt(page, 'recruiter@example.test', '/dashboard');
  await page.goto('/create_job');

  const jobTitle = `E2E Engineer ${Date.now()}`;
  await page.locator('#job-title').fill(jobTitle);
  await page.locator('#job-description').fill(
    'Build and maintain Python APIs, review code, and write automated tests for recruitment workflows.',
  );
  await page.locator('#job-role').fill('Engineering');
  await page.locator('#job-type').selectOption('Full-time');
  await page.locator('#job-location').selectOption('Remote');
  await page.locator('#job-experience').selectOption('Mid level');
  await page.locator('#job-salary').fill('135000');
  await page.locator('#hiring-manager').selectOption({ label: 'E2E Manager · manager@example.test' });
  await page.getByRole('button', { name: 'Create Job' }).click();

  await expect(page).toHaveURL(/\/my_jobs\/?$/);
  await expect(page.locator('#jobs-list')).toContainText(jobTitle);
  await page.reload();
  await expect(page.locator('#jobs-list')).toContainText(jobTitle);

  await page.getByRole('link', { name: 'Edit' }).last().click();
  await expect(page.locator('#hiring-manager')).toHaveValue(/.+/);
  const revisedTitle = `${jobTitle} Updated`;
  await page.locator('#job-title').fill(revisedTitle);
  await page.getByRole('button', { name: 'Update Job' }).click();
  await expect(page.locator('#jobs-list')).toContainText(revisedTitle);
  await page.reload();
  await expect(page.locator('#jobs-list')).toContainText(revisedTitle);
});
