const { defineConfig } = require('@playwright/test');

module.exports = defineConfig({
  testDir: './tests/e2e',
  fullyParallel: false,
  workers: 1,
  timeout: 30000,
  reporter: 'list',
  use: {
    baseURL: 'http://127.0.0.1:5017',
    headless: true,
    screenshot: 'only-on-failure',
    viewport: { width: 1440, height: 1000 },
  },
  webServer: {
    command: 'python tests/e2e_server.py',
    url: 'http://127.0.0.1:5017/healthz',
    reuseExistingServer: false,
    timeout: 60000,
    env: {
      APP_ENV: 'development',
      PORT: '5017',
      ENABLE_INTERVIEW_REMINDERS: 'false',
      MONGO_URI: '',
      API_TOKEN: '',
      MAIL_SERVER: '',
      SESSION_TYPE: 'secure_cookie',
    },
  },
});
