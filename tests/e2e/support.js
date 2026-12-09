const { expect, test: base } = require('@playwright/test');

const PASSWORD = 'TestOnlyPassword123!';

const test = base.extend({
  page: async ({ page }, use, testInfo) => {
    const errors = [];
    page.on('console', (message) => {
      if (message.type() === 'error') errors.push(message.text());
    });
    page.on('pageerror', (error) => errors.push(error.message));

    await use(page);

    if (errors.length) {
      await testInfo.attach('browser-console-errors', {
        body: errors.join('\n'),
        contentType: 'text/plain',
      });
    }
    expect(errors, 'Browser console and uncaught page errors').toEqual([]);
  },
});

async function signInAfterInvalidAttempt(page, email, expectedPath) {
  await page.goto('/sign');
  const form = page.locator('.signin-form form');
  await form.locator('[name="email"]').fill(email);
  await form.locator('[name="password"]').fill('invalid-password');
  await form.getByRole('button', { name: 'Signin' }).click();
  await expect(page.locator('.alert.alert-danger')).toContainText('Invalid email or password.');

  await form.locator('[name="email"]').fill(email);
  await form.locator('[name="password"]').fill(PASSWORD);
  await form.getByRole('button', { name: 'Signin' }).click();
  await expect(page).toHaveURL(new RegExp(`${expectedPath.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}/?$`));
}

module.exports = { expect, PASSWORD, signInAfterInvalidAttempt, test };
