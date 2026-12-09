const { expect, PASSWORD, signInAfterInvalidAttempt, test } = require('./support');

test('admin creates a user, verifies persistence, and protects the admin dashboard', async ({ page }) => {
  await signInAfterInvalidAttempt(page, 'admin@example.test', '/admin');
  await expect(page.getByRole('heading', { name: 'Admin control center' })).toBeVisible();

  await page.goto('/admin?section=users');
  await expect(page.getByRole('heading', { name: 'User management' })).toBeVisible();
  const email = `e2e-user-${Date.now()}@example.test`;
  const form = page.locator('.create-form');
  await form.locator('[name="first_name"]').fill('Browser');
  await form.locator('[name="last_name"]').fill('Created');
  await form.locator('[name="email"]').fill(email);
  await form.locator('[name="phone_number"]').fill('5551234567');
  await form.locator('[name="birthday"]').fill('2000-02-02');
  await form.locator('[name="company_name"]').fill('E2E University');
  await form.locator('[name="role"]').selectOption('student');
  await form.locator('[name="password"]').fill(PASSWORD);
  await form.getByRole('button', { name: 'Create user' }).click();

  await expect(page.locator('.table-wrap')).toContainText(email);
  await page.reload();
  await expect(page.locator('.table-wrap')).toContainText(email);

  await page.goto('/logout');
  await page.goto('/admin');
  await expect(page).toHaveURL(/\/sign(?:\?|$)/);
});
