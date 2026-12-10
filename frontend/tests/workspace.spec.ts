import { expect, test, type Page } from '@playwright/test'

async function setup(page: Page) {
  await page.route('**/auth/session', (route) => route.fulfill({ json: { name: 'Test user', email: null } }))
  await page.route('**/api/organizations', (route) => route.fulfill({
    json: [{ id: 'org-1', name: 'Test organization', role: 'admin' }],
  }))
  await page.route('**/api/organizations/org-1/connections', (route) => route.fulfill({
    json: [{ id: 'connection-1', name: 'Test PostgreSQL', dialect: 'postgres', can_manage: true }],
  }))
  await page.route('**/api/organizations/org-1/saved-queries', (route) => route.fulfill({ json: [] }))
}

test('keeps the workbench usable on desktop and narrow screens', async ({ page }) => {
  await setup(page)
  await page.setViewportSize({ width: 1200, height: 800 })
  await page.goto('/')
  const sidebar = page.locator('.workspace-sidebar')
  const editor = page.getByRole('textbox', { name: 'SQL editor' })
  await expect(page.getByRole('heading', { name: 'SQL workbench' })).toBeVisible()
  await expect(editor).toBeVisible()
  const desktopSidebar = await sidebar.boundingBox()
  const desktopEditor = await editor.boundingBox()
  expect(desktopSidebar && desktopEditor && desktopSidebar.x + desktopSidebar.width).toBeLessThanOrEqual(desktopEditor!.x)
  await page.setViewportSize({ width: 390, height: 844 })
  const mobileSidebar = await sidebar.boundingBox()
  const mobileEditor = await editor.boundingBox()
  expect(mobileSidebar && mobileEditor && mobileSidebar.y + mobileSidebar.height).toBeLessThanOrEqual(mobileEditor!.y)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('browses catalog lazily with pagination and column details', async ({ page }) => {
  await setup(page)
  const requests: string[] = []
  await page.route('**/connections/connection-1/catalog?**', (route) => {
    const url = new URL(route.request().url())
    const path = url.searchParams.getAll('path')
    const token = url.searchParams.get('page_token')
    requests.push(`${path.join('/')}:${token ?? ''}`)
    let nodes: object[]
    let next: string | null = null
    if (path.length === 0) {
      nodes = [{ kind: 'schema', name: 'public', path: ['public'], type: null, nullable: null }]
    } else if (path.length === 1 && !token) {
      nodes = [{ kind: 'table', name: 'orders', path: ['public', 'orders'], type: null, nullable: null }]
      next = 'orders'
    } else if (path.length === 1) {
      nodes = [{ kind: 'table', name: 'sales', path: ['public', 'sales'], type: null, nullable: null }]
    } else {
      nodes = [{ kind: 'column', name: 'id', path: ['public', 'orders', 'id'], type: 'bigint', nullable: false }]
    }
    return route.fulfill({ json: { nodes, next_page_token: next } })
  })
  await page.goto('/')
  await expect(page.getByRole('combobox', { name: 'Active connection' })).toHaveValue('connection-1')
  expect(requests).toEqual([])
  await page.getByText('Browse database catalog').click()
  await page.getByRole('button', { name: 'public (schema)' }).click()
  await page.getByRole('button', { name: 'Next catalog page' }).click()
  await expect(page.getByRole('button', { name: 'sales (table)' })).toBeVisible()
  await page.getByRole('button', { name: 'Previous catalog page' }).click()
  await page.getByRole('button', { name: 'orders (table)' }).click()
  await expect(page.getByText('id · bigint · not null')).toBeVisible()
  await page.getByRole('button', { name: 'Back' }).click()
  await expect(page.getByRole('button', { name: 'orders (table)' })).toBeVisible()
})

test('completes objects from the visible catalog page and clears them on navigation', async ({ page }) => {
  await setup(page)
  await page.route('**/connections/connection-1/catalog?**', (route) => {
    const path = new URL(route.request().url()).searchParams.getAll('path')
    const nodes = path.length === 0
      ? [{ kind: 'schema', name: 'public', path: ['public'], type: null, nullable: null }]
      : path.length === 1
        ? [{ kind: 'table', name: 'orders', path: ['public', 'orders'], type: null, nullable: null }]
        : [{ kind: 'column', name: 'invoice_id', path: ['public', 'orders', 'invoice_id'], type: 'bigint', nullable: false }]
    return route.fulfill({ json: { nodes, next_page_token: null } })
  })
  await page.goto('/')
  await page.getByText('Browse database catalog').click()
  await page.getByRole('button', { name: 'public (schema)' }).click()
  await expect(page.getByRole('button', { name: 'orders (table)' })).toBeVisible()
  const editor = page.getByRole('textbox', { name: 'SQL editor' })
  await editor.fill('SELECT * FROM public.ord')
  await page.keyboard.press('Control+Space')
  await expect(page.locator('.cm-tooltip-autocomplete')).toContainText('orders')
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: 'orders (table)' }).click()
  await expect(page.getByText('invoice_id · bigint · not null')).toBeVisible()
  await editor.fill('SELECT invoice_')
  await page.keyboard.press('Control+Space')
  await expect(page.locator('.cm-tooltip-autocomplete')).toContainText('invoice_id')
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: 'Back' }).click()
  await expect(page.getByRole('button', { name: 'orders (table)' })).toBeVisible()
  await editor.click()
  await page.keyboard.press('Control+Space')
  await expect(page.locator('.cm-tooltip-autocomplete li').filter({ hasText: 'invoice_id' })).toHaveCount(0)
})

test('completes BigQuery columns from the catalog and clears them on connection switch', async ({ page }) => {
  await setup(page)
  await page.route('**/api/organizations/org-1/connections', (route) => route.fulfill({
    json: [
      { id: 'bq', name: 'BigQuery', dialect: 'bigquery', can_manage: true },
      { id: 'pg', name: 'PostgreSQL', dialect: 'postgres', can_manage: true },
    ],
  }))
  await page.route('**/connections/*/catalog?**', (route) => {
    const url = new URL(route.request().url())
    const path = url.searchParams.getAll('path')
    const nodes = url.pathname.includes('/bq/')
      ? path.length === 0
        ? [{ kind: 'dataset', name: 'demo', path: ['demo'], type: null, nullable: null }]
        : path.length === 1
          ? [{ kind: 'table', name: 'sales', path: ['demo', 'sales'], type: null, nullable: null }]
          : [{ kind: 'column', name: 'revenue', path: ['demo', 'sales', 'revenue'], type: 'NUMERIC', nullable: true }]
      : []
    return route.fulfill({ json: { nodes, next_page_token: null } })
  })
  await page.goto('/')
  await page.getByText('Browse database catalog').click()
  await page.getByRole('button', { name: 'demo (dataset)' }).click()
  await page.getByRole('button', { name: 'sales (table)' }).click()
  await expect(page.getByText('revenue · NUMERIC')).toBeVisible()
  const editor = page.getByRole('textbox', { name: 'SQL editor' })
  await editor.fill('SELECT reven')
  await page.keyboard.press('Control+Space')
  await expect(page.locator('.cm-tooltip-autocomplete')).toContainText('revenue')
  await page.getByRole('combobox', { name: 'Active connection' }).selectOption('pg')
  await expect(page.getByText('No visible objects on this page.')).toBeVisible()
  await expect(page.locator('.cm-tooltip-autocomplete li').filter({ hasText: 'revenue' })).toHaveCount(0)
  await editor.click()
  await page.keyboard.press('Control+Space')
  await expect(page.locator('.cm-tooltip-autocomplete li').filter({ hasText: 'revenue' })).toHaveCount(0)
})

test('reports connection test failures and successful metadata access', async ({ page }) => {
  await setup(page)
  let attempts = 0
  await page.route('**/connections/connection-1/catalog?page_size=1', (route) => {
    attempts += 1
    return attempts === 1
      ? route.fulfill({ status: 502, json: { detail: 'Source catalog request failed' } })
      : route.fulfill({ json: { nodes: [], next_page_token: null } })
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Test connection' }).click()
  await expect(page.getByRole('status')).toContainText('Connection test failed')
  await page.getByRole('button', { name: 'Test connection' }).click()
  await expect(page.getByRole('status')).toContainText('metadata access verified')
})

test('replaces credentials and preserves SQL when deletion is blocked or succeeds', async ({ page }) => {
  await setup(page)
  let replacement = ''
  await page.route('**/connections/connection-1/secret', (route) => {
    replacement = (route.request().postDataJSON() as { secret: string }).secret
    return route.fulfill({ status: 204 })
  })
  let attempts = 0
  await page.route('**/connections/connection-1', (route) => {
    attempts++
    return attempts === 1
      ? route.fulfill({ status: 409, json: { detail: { message: 'Connection cannot be deleted while query history exists' } } })
      : route.fulfill({ status: 204 })
  })
  await page.goto('/')
  const editor = page.getByRole('textbox', { name: 'SQL editor' })
  await editor.fill('SELECT 1')
  await page.getByRole('button', { name: 'Replace credential' }).click()
  await page.getByLabel('New password').fill('new-test-password')
  await page.getByRole('button', { name: 'Save credential' }).click()
  await expect(page.getByText('Connection credential replaced.', { exact: false })).toBeVisible()
  expect(replacement).toBe('new-test-password')
  await expect(page.getByLabel('New password')).toHaveCount(0)
  page.once('dialog', (dialog) => dialog.accept())
  await page.getByRole('button', { name: 'Delete connection' }).click()
  await expect(page.getByRole('alert')).toContainText('query history exists')
  await expect(editor).toContainText('SELECT 1')
  page.once('dialog', (dialog) => dialog.accept())
  await page.getByRole('button', { name: 'Delete connection' }).click()
  await expect(page.getByRole('combobox', { name: 'Active connection' })).toHaveValue('')
  await expect(editor).toContainText('SELECT 1')
})

test('does not offer management for a shared connection', async ({ page }) => {
  await setup(page)
  await page.route('**/api/organizations/org-1/connections', (route) => route.fulfill({
    json: [{ id: 'shared', name: 'Shared', dialect: 'postgres', can_manage: false }],
  }))
  await page.goto('/')
  await expect(page.getByRole('combobox', { name: 'Active connection' })).toHaveValue('shared')
  await expect(page.getByRole('button', { name: 'Replace credential' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Delete connection' })).toHaveCount(0)
})

test('runs selected SQL and pages captured results without rerunning the query', async ({ page }) => {
  await setup(page)
  const submissions: { sql: string }[] = []
  await page.route('**/api/organizations/org-1/queries', async (route) => {
    submissions.push(route.request().postDataJSON() as { sql: string })
    await route.fulfill({ status: 202, json: { id: 'job-1', status: 'queued', error_code: null } })
  })
  await page.route('**/api/organizations/org-1/queries/job-1', (route) => route.fulfill({
    json: { id: 'job-1', status: 'succeeded', error_code: null, elapsed_ms: 12345 },
  }))
  await page.route('**/api/organizations/org-1/queries/job-1/rows?**', (route) => {
    const offset = Number(new URL(route.request().url()).searchParams.get('offset'))
    return route.fulfill({ json: {
      schema: [{ name: 'value', type: 'numeric' }, { name: 'value', type: 'text' }],
      rows: offset === 0 ? [['12345678901234567890', null]] : [['second page', 'text']],
      offset, row_count: 101, truncated: true, has_more: offset === 0,
    } })
  })
  await page.route('**/api/organizations/org-1/queries/job-1/export', (route) => route.fulfill({
    contentType: 'text/csv',
    headers: { 'Content-Disposition': 'attachment; filename="result.csv"' },
    body: 'value,value\n12345678901234567890,\n',
  }))

  await page.goto('/')
  const editor = page.getByRole('textbox', { name: 'SQL editor' })
  await editor.fill('SELECT 1;\nSELECT 2;')
  await editor.press('ControlOrMeta+Home')
  await editor.press('Shift+End')
  await page.getByRole('button', { name: 'Run selection' }).click()
  await expect(page.getByText('12345678901234567890')).toBeVisible()
  await expect(page.getByText('Elapsed since submission: 12.3 s (includes queue time).')).toBeVisible()
  expect(submissions.map((item) => item.sql)).toEqual(['SELECT 1;'])
  await expect(page.getByRole('columnheader', { name: 'value' })).toHaveCount(2)
  await expect(page.getByText('partial result (limit reached)', { exact: false })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Download CSV' })).toHaveAttribute(
    'href', '/api/organizations/org-1/queries/job-1/export',
  )
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByText('second page')).toBeVisible()
  const downloadPromise = page.waitForEvent('download')
  await page.getByRole('link', { name: 'Download CSV' }).click()
  expect((await downloadPromise).suggestedFilename()).toBe('result.csv')
  expect(submissions).toHaveLength(1)
})

test('pages a large captured result without executing SQL again', async ({ page }) => {
  await setup(page)
  let submissions = 0
  await page.route('**/api/organizations/org-1/queries', (route) => {
    submissions++
    return route.fulfill({ status: 202, json: { id: 'large-job', status: 'succeeded', error_code: null, elapsed_ms: 100 } })
  })
  await page.route('**/api/organizations/org-1/queries/large-job/rows?**', (route) => {
    const offset = Number(new URL(route.request().url()).searchParams.get('offset'))
    const length = Math.min(100, 250 - offset)
    return route.fulfill({ json: {
      schema: [{ name: 'row_number', type: 'int64' }],
      rows: Array.from({ length }, (_, index) => [String(offset + index + 1)]),
      offset, row_count: 250, truncated: false, has_more: offset + length < 250,
    } })
  })
  await page.goto('/')
  await page.getByRole('textbox', { name: 'SQL editor' }).fill('SELECT 1')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await expect(page.getByText('Rows 1–100')).toBeVisible()
  await expect(page.getByRole('row')).toHaveCount(101)
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByText('Rows 101–200')).toBeVisible()
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByText('Rows 201–250')).toBeVisible()
  await expect(page.getByRole('row')).toHaveCount(51)
  await expect(page.getByRole('button', { name: 'Next' })).toBeDisabled()
  await page.getByRole('button', { name: 'Previous' }).click()
  await expect(page.getByText('Rows 101–200')).toBeVisible()
  expect(submissions).toBe(1)
})

test('shows failed job status without requesting rows or exposing export', async ({ page }) => {
  await setup(page)
  let rowsRequested = false
  await page.route('**/api/organizations/org-1/queries', (route) => route.fulfill({
    status: 202, json: { id: 'failed-job', status: 'failed', error_code: 'query_timeout', elapsed_ms: 3000 },
  }))
  await page.route('**/api/organizations/org-1/queries/failed-job/rows?**', (route) => {
    rowsRequested = true
    return route.fulfill({ status: 500 })
  })
  await page.goto('/')
  await page.getByRole('textbox', { name: 'SQL editor' }).fill('SELECT 1')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await expect(page.getByRole('status')).toContainText('failed (query_timeout)')
  await expect(page.getByRole('link', { name: 'Download CSV' })).toHaveCount(0)
  expect(rowsRequested).toBe(false)
})

test('retries an interrupted submission with the same idempotency key', async ({ page }) => {
  await setup(page)
  const keys: string[] = []
  await page.route('**/api/organizations/org-1/queries', async (route) => {
    keys.push((route.request().postDataJSON() as { idempotency_key: string }).idempotency_key)
    if (keys.length === 1) return route.abort('failed')
    return route.fulfill({ status: 202, json: { id: 'job-1', status: 'queued', error_code: null } })
  })
  await page.route('**/api/organizations/org-1/queries/job-1', (route) => route.fulfill({
    json: { id: 'job-1', status: 'running', error_code: null },
  }))
  await page.goto('/')
  await page.getByRole('textbox', { name: 'SQL editor' }).fill('SELECT 1')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await expect(page.getByRole('alert')).toContainText('retry the same SQL')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await expect(page.getByRole('status')).toContainText('queued')
  expect(keys).toHaveLength(2)
  expect(keys[1]).toBe(keys[0])
})

test('cancels the active query', async ({ page }) => {
  await setup(page)
  await page.route('**/api/organizations/org-1/queries', (route) => route.fulfill({
    status: 202, json: { id: 'job-1', status: 'running', error_code: null },
  }))
  await page.route('**/api/organizations/org-1/queries/job-1', (route) => route.fulfill({
    json: { id: 'job-1', status: 'running', error_code: null },
  }))
  let cancelled = false
  await page.route('**/api/organizations/org-1/queries/job-1/cancel', (route) => {
    cancelled = route.request().method() === 'POST'
    return route.fulfill({ json: { id: 'job-1', status: 'cancelled', error_code: 'cancelled' } })
  })
  await page.goto('/')
  await page.getByRole('textbox', { name: 'SQL editor' }).fill('SELECT 1')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await page.getByRole('button', { name: 'Cancel query' }).click()
  await expect(page.getByRole('status')).toContainText('cancelled')
  expect(cancelled).toBe(true)
})

test('surfaces and retries result-storage failures without resubmitting SQL', async ({ page }) => {
  await setup(page)
  let submissions = 0
  await page.route('**/api/organizations/org-1/queries', (route) => {
    submissions++
    return route.fulfill({ status: 202, json: { id: 'job-1', status: 'succeeded', error_code: null } })
  })
  let attempts = 0
  await page.route('**/api/organizations/org-1/queries/job-1/rows?**', (route) => {
    attempts++
    if (attempts === 1) return route.fulfill({ status: 503, json: { detail: 'Stored result unavailable' } })
    return route.fulfill({ json: {
      schema: [{ name: 'value', type: 'integer' }], rows: [], offset: 0,
      row_count: 0, truncated: false, has_more: false,
    } })
  })
  await page.goto('/')
  await page.getByRole('textbox', { name: 'SQL editor' }).fill('SELECT 1 WHERE FALSE')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await expect(page.getByRole('alert')).toContainText('Stored result unavailable')
  await page.getByRole('button', { name: 'Retry loading results' }).click()
  await expect(page.getByText('The query returned no rows.')).toBeVisible()
  expect(attempts).toBe(2)
  expect(submissions).toBe(1)
})

test('saves SQL, preserves drafts on conflict and loads history', async ({ page }) => {
  await setup(page)
  let created: Record<string, unknown> | undefined
  await page.route('**/api/organizations/org-1/saved-queries', async (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ json: [] })
    created = route.request().postDataJSON() as Record<string, unknown>
    return route.fulfill({ status: 201, json: {
      id: 'saved-1', name: 'my_query', version: 1, sql: created.sql,
      dialect: 'postgres', connection_id: 'connection-1',
    } })
  })
  await page.route('**/api/organizations/org-1/saved-queries/saved-1', (route) => route.fulfill({
    status: 409, json: { detail: 'Saved query has changed; reload before saving.' },
  }))
  await page.route('**/api/organizations/org-1/saved-queries/saved-1/versions', (route) => route.fulfill({
    json: [{ version: 1, sql: 'SELECT 1', saved_at: '2026-01-01T00:00:00Z' }],
  }))
  await page.goto('/')
  const editor = page.getByRole('textbox', { name: 'SQL editor' })
  await editor.fill('SELECT 1')
  await page.getByLabel('Query name').fill('My Query')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByText('Saved · version 1')).toBeVisible()
  expect(created).toMatchObject({ name: 'My Query', sql: 'SELECT 1', connection_id: 'connection-1' })
  await editor.fill('SELECT 2')
  await page.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Saved query has changed')
  await expect(editor).toHaveText('SELECT 2')
  await expect(page.getByText('Unsaved changes · version 1')).toBeVisible()
  await page.getByRole('button', { name: 'Version history' }).click()
  await page.getByRole('button', { name: 'Open version 1' }).click()
  await expect(editor).toHaveText('SELECT 1')
})

test('does not discard a draft when opening another query is declined', async ({ page }) => {
  await setup(page)
  await page.route('**/api/organizations/org-1/saved-queries', (route) => route.fulfill({
    json: [{ id: 'saved-1', name: 'existing', version: 1 }],
  }))
  await page.goto('/')
  const editor = page.getByRole('textbox', { name: 'SQL editor' })
  await editor.fill('SELECT 42')
  page.once('dialog', (dialog) => dialog.dismiss())
  await page.getByLabel('Open saved query').selectOption('saved-1')
  await expect(editor).toHaveText('SELECT 42')
  await expect(page.getByLabel('Open saved query')).toHaveValue('')
})

test('preserves a draft when changing organizations is declined or sign-out fails', async ({ page }) => {
  await setup(page)
  await page.route('**/api/organizations', (route) => route.fulfill({ json: [
    { id: 'org-1', name: 'Test organization', role: 'admin' },
    { id: 'org-2', name: 'Another organization', role: 'member' },
  ] }))
  await page.route('**/auth/logout', (route) => route.fulfill({ status: 503 }))
  await page.goto('/')
  const editor = page.getByRole('textbox', { name: 'SQL editor' })
  await editor.fill('SELECT 42')
  page.once('dialog', (dialog) => dialog.dismiss())
  await page.getByLabel('IDE organization').selectOption('org-2')
  await expect(page.getByLabel('IDE organization')).toHaveValue('org-1')
  page.once('dialog', (dialog) => dialog.accept())
  await page.getByRole('button', { name: 'Sign out of the IDE' }).click()
  await expect(page.getByRole('alert')).toContainText('Unable to sign out')
  await expect(editor).toHaveText('SELECT 42')
})

test('searches saved queries without losing the open query selection', async ({ page }) => {
  await setup(page)
  await page.route('**/api/organizations/org-1/saved-queries?**', (route) => {
    expect(new URL(route.request().url()).searchParams.get('q')).toBe('sales')
    return route.fulfill({ json: [{ id: 'saved-2', name: 'sales', version: 1 }] })
  })
  await page.route('**/api/organizations/org-1/saved-queries/saved-2', (route) => route.fulfill({
    json: { id: 'saved-2', name: 'sales', version: 1, sql: 'SELECT 1', dialect: 'postgres', connection_id: null },
  }))
  await page.goto('/')
  await page.getByLabel('Search saved queries').fill('sales')
  await page.getByRole('button', { name: 'Search', exact: true }).click()
  await page.getByLabel('Open saved query').selectOption('saved-2')
  await expect(page.getByRole('textbox', { name: 'SQL editor' })).toHaveText('SELECT 1')
})

test('creates a BigQuery connection without allowing execution during profile creation', async ({ page }) => {
  await setup(page)
  let submitted: Record<string, unknown> | undefined
  let release: (() => void) | undefined
  const pending = new Promise<void>((resolve) => { release = resolve })
  await page.route('**/api/organizations/org-1/connections', async (route) => {
    if (route.request().method() === 'GET') return route.fulfill({
      json: [{ id: 'connection-1', name: 'Test PostgreSQL', dialect: 'postgres' }],
    })
    submitted = route.request().postDataJSON() as Record<string, unknown>
    await pending
    return route.fulfill({ status: 201, json: { id: 'bigquery-1', name: 'Warehouse', dialect: 'bigquery' } })
  })
  await page.goto('/')
  await page.getByRole('textbox', { name: 'SQL editor' }).fill('SELECT 1')
  await page.getByRole('button', { name: 'Add BigQuery connection' }).click()
  await page.getByLabel('Name', { exact: true }).fill('Warehouse')
  await page.getByLabel('Data project').fill('data-project')
  await page.getByLabel('Billing project').fill('billing-project')
  await page.getByLabel('Location').fill('US')
  await page.getByLabel('Allowed datasets').fill('sales, reporting')
  await page.getByLabel('Service-account JSON').setInputFiles({
    name: 'test.json', mimeType: 'application/json',
    buffer: Buffer.from('{"type":"service_account"}'),
  })
  await page.getByRole('button', { name: 'Save connection' }).click()
  await expect(page.getByLabel('Data project')).toBeDisabled()
  await expect(page.getByLabel('Active connection')).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Run SQL' })).toBeDisabled()
  if (!release) throw new Error('Pending request was not initialized')
  release()
  await expect(page.getByLabel('Active connection')).toHaveValue('bigquery-1')
  expect(submitted).toMatchObject({
    dialect: 'bigquery', project_id: 'data-project', billing_project: 'billing-project',
    location: 'US', datasets: ['sales', 'reporting'], secret: '{"type":"service_account"}',
  })
  await expect(page.getByRole('button', { name: 'Run SQL' })).toBeEnabled()
})

test('confirms BigQuery scan estimates and submits only the approved SQL', async ({ page }) => {
  await setup(page)
  await page.route('**/api/organizations/org-1/connections', (route) => route.fulfill({
    json: [{ id: 'bq-1', name: 'Warehouse', dialect: 'bigquery' }],
  }))
  const statements: string[] = []
  await page.route('**/api/organizations/org-1/connections/bq-1/estimate', (route) => {
    statements.push((route.request().postDataJSON() as { sql: string }).sql)
    return route.fulfill({ json: {
      bytes_processed: 12000000000, maximum_bytes_billed: 100000000000,
      confirmation_required: true, receipt: 'receipt-1',
    } })
  })
  const submissions: Record<string, unknown>[] = []
  await page.route('**/api/organizations/org-1/queries', (route) => {
    submissions.push(route.request().postDataJSON() as Record<string, unknown>)
    return route.fulfill({ status: 202, json: { id: 'job-1', status: 'failed', error_code: 'estimate_changed' } })
  })
  await page.goto('/')
  const editor = page.getByRole('textbox', { name: 'SQL editor' })
  await editor.fill('SELECT 1')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await expect(page.getByRole('region', { name: 'Confirm BigQuery scan' })).toContainText('12,000,000,000')
  expect(submissions).toHaveLength(0)
  await page.getByRole('button', { name: 'Confirm and run' }).click()
  expect(submissions[0]).toMatchObject({
    connection_id: 'bq-1', sql: 'SELECT 1', estimate_receipt: 'receipt-1', confirmed: true,
  })
  await expect(page.getByText('The BigQuery estimate changed.', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await editor.fill('SELECT 2')
  await page.getByRole('button', { name: 'Confirm and run' }).click()
  await expect(page.getByRole('alert')).toContainText('SQL or connection changed')
  expect(statements).toEqual(['SELECT 1', 'SELECT 1'])
  expect(submissions).toHaveLength(1)
})

test('does not execute BigQuery when its scan estimate is unknown', async ({ page }) => {
  await setup(page)
  await page.route('**/api/organizations/org-1/connections', (route) => route.fulfill({
    json: [{ id: 'bq-1', name: 'Warehouse', dialect: 'bigquery' }],
  }))
  await page.route('**/api/organizations/org-1/connections/bq-1/estimate', (route) => route.fulfill({
    json: { bytes_processed: null, maximum_bytes_billed: 100000000000, confirmation_required: false, receipt: null },
  }))
  let submissions = 0
  await page.route('**/api/organizations/org-1/queries', (route) => {
    submissions++
    return route.abort()
  })
  await page.goto('/')
  await page.getByRole('textbox', { name: 'SQL editor' }).fill('SELECT 1')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await expect(page.getByRole('alert')).toContainText('could not estimate')
  expect(submissions).toBe(0)
})

test('checks an uncertain BigQuery job without resubmitting SQL', async ({ page }) => {
  await setup(page)
  await page.route('**/api/organizations/org-1/connections', (route) => route.fulfill({
    json: [{ id: 'bq-1', name: 'Warehouse', dialect: 'bigquery' }],
  }))
  await page.route('**/api/organizations/org-1/connections/bq-1/estimate', (route) => route.fulfill({
    json: { bytes_processed: 0, maximum_bytes_billed: 1000000, confirmation_required: false, receipt: 'receipt' },
  }))
  let submissions = 0
  await page.route('**/api/organizations/org-1/queries', (route) => {
    submissions++
    return route.fulfill({ status: 202, json: { id: 'job-1', status: 'unknown', error_code: 'execution_outcome_unknown', elapsed_ms: 5000 } })
  })
  await page.route('**/api/organizations/org-1/queries/job-1/provider-status', (route) => route.fulfill({
    json: { job_id: 'easyquery_example', status: 'succeeded' },
  }))
  await page.goto('/')
  await page.getByRole('textbox', { name: 'SQL editor' }).fill('SELECT 1')
  await page.getByRole('button', { name: 'Run SQL' }).click()
  await expect(page.getByText('Elapsed since submission: 5.0 s (includes queue time; measured until the outcome became unknown).')).toBeVisible()
  await page.getByRole('button', { name: 'Check BigQuery job' }).click()
  await expect(page.getByText('BigQuery job easyquery_example: succeeded.', { exact: false })).toBeVisible()
  await expect(page.getByText('This does not restore captured results', { exact: false })).toBeVisible()
  expect(submissions).toBe(1)
})
