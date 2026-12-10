import { expect, test } from '@playwright/test'

test.use({ baseURL: 'http://127.0.0.1:5173' })

test('runs a read-only query against the isolated Compose sample database', async ({ page, context }) => {
  const password = process.env.EASYQUERY_LIVE_TEST_PASSWORD
  const session = process.env.EASYQUERY_LIVE_TEST_SESSION
  test.skip(!password || !session, 'Requires an isolated Compose stack and a provisioned test session')
  if (!password || !session) throw new Error('Test credentials are required')

  await context.addCookies([{ name: 'easyquery_session', value: session, url: 'http://127.0.0.1:5173' }])
  await page.goto('/')
  await page.getByRole('button', { name: 'Add PostgreSQL connection' }).click()
  await page.getByLabel('Name', { exact: true }).fill('Sample database')
  await page.getByLabel('Host').fill('sample-source')
  await page.getByLabel('Database', { exact: true }).fill('easyquery_sample')
  await page.getByLabel('Username').fill('easyquery_readonly')
  await page.getByLabel('Password').fill(password)
  await page.getByLabel('Allowed objects').fill('analytics.sample_sales')
  await page.getByRole('button', { name: 'Save connection' }).click()
  await expect(page.getByRole('combobox', { name: 'Active connection' })).toHaveValue(/.+/)
  await page.getByRole('button', { name: 'Test connection' }).click()
  await expect(page.getByText('Connected; metadata access verified.')).toBeVisible()
  await page.getByText('Browse database catalog').click()
  await page.getByRole('button', { name: 'analytics (schema)' }).click()
  await page.getByRole('button', { name: 'sample_sales (table)' }).click()
  await expect(page.getByText('sale_id · integer · not null')).toBeVisible()
  await page.getByRole('textbox', { name: 'SQL editor' }).fill(
    'SELECT region, amount, 9223372036854775807::bigint AS big_id FROM analytics.sample_sales ORDER BY sale_id',
  )
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Status:' })).toContainText('succeeded', { timeout: 30000 })
  await expect(page.getByRole('cell', { name: 'north' })).toBeVisible()
  await expect(page.getByRole('cell', { name: '125.50' })).toBeVisible()
  await expect(page.getByRole('cell', { name: '9223372036854775807' })).toHaveCount(3)
  const exportUrl = await page.getByRole('link', { name: 'Download CSV' }).getAttribute('href')
  if (!exportUrl) throw new Error('CSV export URL is missing')
  const csv = await context.request.get(new URL(exportUrl, 'http://127.0.0.1:5173').href)
  expect(csv.ok()).toBe(true)
  expect(await csv.text()).toContain('north,125.50,9223372036854775807')

  await page.getByLabel('Query name').fill('sample sales')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Saved · version 1')).toBeVisible()
  await page.reload()
  await page.getByLabel('Open saved query').selectOption({ label: 'sample_sales' })
  await expect(page.getByRole('textbox', { name: 'SQL editor' })).toContainText('analytics.sample_sales')
  await page.getByRole('textbox', { name: 'SQL editor' }).fill('SELECT 1')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Saved · version 2')).toBeVisible()
  await page.getByRole('button', { name: 'Version history' }).click()
  await expect(page.getByRole('button', { name: 'Open version 1' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open version 2' })).toBeVisible()
  page.once('dialog', (dialog) => dialog.accept())
  await page.getByRole('button', { name: 'Delete saved query' }).click()
  await expect(page.getByRole('button', { name: 'Delete saved query' })).toHaveCount(0)

  await page.getByRole('button', { name: 'Add BigQuery connection' }).click()
  await page.getByLabel('Name', { exact: true }).fill('Sample BigQuery')
  await page.getByLabel('Data project').fill('test-project')
  await page.getByLabel('Billing project').fill('test-project')
  await page.getByLabel('Location').fill('US')
  await page.getByLabel('Allowed datasets').fill('sample_dataset')
  await page.getByLabel('Service-account JSON').setInputFiles({
    name: 'synthetic.json', mimeType: 'application/json',
    buffer: Buffer.from('{"type":"service_account"}'),
  })
  await page.getByRole('button', { name: 'Save connection' }).click()
  await expect(page.getByLabel('Active connection').locator('option:checked')).toHaveText('Sample BigQuery (bigquery)')
  await expect(page.getByRole('button', { name: 'Run SQL' })).toBeEnabled()
})

test('estimates and runs a capped synthetic BigQuery query', async ({ page, context }) => {
  test.setTimeout(90000)
  const session = process.env.EASYQUERY_LIVE_TEST_SESSION
  const secret = process.env.EASYQUERY_BIGQUERY_TEST_SECRET
  test.skip(!session, 'Requires an isolated Compose stack and authorized BigQuery credentials')
  if (!session) throw new Error('Test session is required')
  await context.addCookies([{ name: 'easyquery_session', value: session, url: 'http://127.0.0.1:5173' }])
  await page.goto('/')
  if (secret) {
    await page.getByRole('button', { name: 'Add BigQuery connection' }).click()
    await page.getByLabel('Name', { exact: true }).fill('Live BigQuery')
    await page.getByLabel('Data project').fill('datahop-514819')
    await page.getByLabel('Billing project').fill('datahop-514819')
    await page.getByLabel('Location').fill('US')
    await page.getByLabel('Allowed datasets').fill('easyquery_demo')
    await page.getByLabel('Service-account JSON').setInputFiles({
      name: 'service-account.json', mimeType: 'application/json', buffer: Buffer.from(secret),
    })
    await page.getByRole('button', { name: 'Save connection' }).click()
  } else {
    await page.getByLabel('Active connection').selectOption({ label: 'Live BigQuery (bigquery)' })
  }
  await expect(page.getByLabel('Active connection').locator('option:checked')).toHaveText('Live BigQuery (bigquery)')
  await page.getByRole('button', { name: 'Test connection' }).click()
  await expect(page.getByText('Connected; metadata access verified.')).toBeVisible({ timeout: 30000 })
  await page.getByText('Browse database catalog').click()
  await page.getByRole('button', { name: 'easyquery_demo (dataset)' }).click()
  await expect(page.getByLabel('Database catalog').getByText('Loading catalog…')).toHaveCount(0)
  await expect(page.getByLabel('Database catalog').getByRole('alert')).toHaveCount(0)
  await page.getByLabel('Database catalog').getByRole('button', { name: /\((table|view)\)$/ }).first().click()
  await expect(page.getByLabel('Database catalog').getByText('Loading catalog…')).toHaveCount(0)
  await expect(page.getByLabel('Database catalog').getByRole('alert')).toHaveCount(0)
  await page.getByRole('textbox', { name: 'SQL editor' }).fill(
    "SELECT CAST(9223372036854775807 AS INT64) AS precise_id, CAST('123.456' AS NUMERIC) AS amount",
  )
  const estimate = page.waitForResponse((response) => response.url().endsWith('/estimate') && response.request().method() === 'POST')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  const estimated = await estimate
  expect(estimated.ok()).toBe(true)
  if (process.env.EASYQUERY_EXPECT_BQ_MAX_BYTES) {
    expect((await estimated.json() as { maximum_bytes_billed: number }).maximum_bytes_billed)
      .toBe(Number(process.env.EASYQUERY_EXPECT_BQ_MAX_BYTES))
  }
  await expect(page.getByRole('status').filter({ hasText: 'Status:' })).toContainText('succeeded', { timeout: 60000 })
  await expect(page.getByRole('cell', { name: '9223372036854775807' })).toBeVisible()
  await expect(page.getByRole('cell', { name: '123.456' })).toBeVisible()
})
