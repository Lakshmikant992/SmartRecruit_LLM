const { expect, signInAfterInvalidAttempt, test } = require('./support');

test('candidate searches, uploads a resume, applies, and reads back the persisted application', async ({ page }) => {
  await signInAfterInvalidAttempt(page, 'candidate@example.test', '/student');
  await page.goto('/student/jobs');
  await page.getByLabel('Search', { exact: true }).fill('E2E Application Role');
  await page.getByRole('button', { name: 'Apply filters' }).click();
  await expect(page.locator('.job-list')).toContainText('E2E Application Role');
  await page.getByRole('link', { name: 'Apply now' }).click();

  await page.locator('#resume').setInputFiles({
    name: 'candidate-resume.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from(
      'Python backend engineer builds REST APIs and maintains SQL databases, tests, and data workflows.',
    ),
  });
  await page.locator('#cover_note').fill('I have relevant Python API and SQL experience.');
  await page.getByRole('button', { name: 'Submit Application' }).click();

  await expect(page).toHaveURL(/\/student\/applications\/?$/);
  const application = page.locator('.application-card').filter({ hasText: 'E2E Application Role' });
  await expect(application).toContainText('Applied');
  await expect(application).toContainText('Resume match');
  await page.reload();
  await expect(
    page.locator('.application-card').filter({ hasText: 'E2E Application Role' }),
  ).toContainText('Applied');

  const response = await page.request.get('/student/application/9001');
  expect(response.status()).toBe(403);

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/student/applications');
  const hasHorizontalOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  );
  expect(hasHorizontalOverflow).toBe(false);
});
