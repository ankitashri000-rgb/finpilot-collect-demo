const {test, expect} = require('@playwright/test');
const path = require('node:path');

test('payment cases distinguish selected files, uploads, and the next available action', async ({page}) => {
  await page.goto('/workspace');
  await page.locator('#login-user').fill('admin');
  await page.locator('#login-password').fill('Local-browser-test-password-381!');
  await page.getByRole('button', {name: 'Sign in', exact: true}).click();
  await page.getByRole('button', {name: 'Payment Review', exact: true}).click();
  await page.getByRole('button', {name: 'New synthetic case'}).click();
  await expect(page.locator('#payment-case')).toBeVisible();

  const upload = page.getByRole('button', {name: 'Upload documents'});
  const extract = page.getByRole('button', {name: 'Extract contractual terms'});
  await expect(upload).toBeDisabled();
  await expect(extract).toBeDisabled();

  const fixtures = path.resolve(__dirname, '../../prototype/assets/payment-demo');
  await page.getByLabel('Agreement', {exact: true}).setInputFiles(path.join(fixtures, 'supplier-agreement.pdf'));
  await expect(page.locator('#payment-agreement-status')).toContainText('Selected: supplier-agreement.pdf');
  await expect(page.locator('#payment-document-next')).toContainText('Upload documents');
  await expect(upload).toBeEnabled();
  await expect(extract).toBeDisabled();

  await page.route('**/payment-cases/*/documents', async (route) => {
    await expect(page.locator('#payment-document-feedback [role="status"]')).toHaveText('Uploading documents…');
    await route.continue();
  });
  await upload.click();
  await expect(page.locator('#payment-agreement-status')).toHaveText('Uploaded: supplier-agreement.pdf');
  await expect(extract).toBeDisabled();
  await expect(page.locator('#payment-document-next')).toContainText('Upload both');

  await page.getByLabel('Invoice', {exact: true}).setInputFiles({
    name: 'empty.txt', mimeType: 'text/plain', buffer: Buffer.from('  '),
  });
  await upload.click();
  await expect(page.locator('#payment-document-feedback [role="status"]')).toContainText('No usable text');
  await expect(page.locator('#payment-invoice-status')).toContainText('Selected: empty.txt');
  await expect(extract).toBeDisabled();

  await page.getByLabel('Invoice', {exact: true}).setInputFiles(path.join(fixtures, 'supplier-invoice.pdf'));
  await upload.click();
  await expect(page.locator('#payment-invoice-status')).toHaveText('Uploaded: supplier-invoice.pdf');
  await expect(page.locator('#payment-document-next')).toContainText('Both documents uploaded');
  await expect(extract).toBeEnabled();
  await expect(page.getByRole('button', {name: 'Run payment analysis'})).toBeDisabled();
  await expect(page.locator('#payment-analysis-next')).toContainText('Verify the extracted supplier terms');
});
