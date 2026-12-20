// FinPilot Collect UI tests: static server + mocked /api/v1 (see tests/browser/collect.spec.cjs).
const {defineConfig} = require('@playwright/test');

module.exports = defineConfig({
  testDir: './tests/browser',
  testMatch: '**/collect*.spec.cjs',
  outputDir: 'artifacts/collect-ui',
  workers: 1,
  retries: 0,
  timeout: 90000,
  expect: {timeout: 10000},
  reporter: 'list',
  metadata: {collectEntry: '/collect.html'},
  use: {
    baseURL: 'http://127.0.0.1:8031',
    viewport: {width: 1920, height: 1080},
    timezoneId: 'Asia/Kolkata',
    locale: 'en-GB',
    screenshot: 'only-on-failure',
    trace: 'retain-on-failure',
  },
  webServer: {
    command: '.venv/bin/python -m http.server 8031 --bind 127.0.0.1 --directory prototype',
    url: 'http://127.0.0.1:8031/collect.html',
    reuseExistingServer: !process.env.CI,
    timeout: 30000,
  },
});
