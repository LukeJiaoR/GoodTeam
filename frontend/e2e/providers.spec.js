import { test, expect } from '@playwright/test';
import http from 'node:http';
import process from 'node:process';

test('shared API protocols, Agent models and memory persist across Settings categories', async ({ page, request }) => {
  test.skip(!process.env.GOODTEAM_DATABASE_URL, 'Requires disposable PostgreSQL');
  const modelRequests = [];
  const provider = http.createServer((req, res) => {
    modelRequests.push({ path: req.url, authorization: req.headers.authorization });
    if (req.url === '/v1/responses' && req.method === 'POST') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ object: 'response', status: 'completed', output: [] }));
      return;
    }
    if (req.url === '/unavailable/models') {
      res.writeHead(503);
      res.end();
      return;
    }
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ data: [{ id: 'fixture-model' }] }));
  });
  await new Promise((resolve) => provider.listen(0, '127.0.0.1', resolve));
  try {
    await page.addInitScript(() => localStorage.setItem('gt-language', 'en'));
    await page.goto('/settings');
    const nav = page.getByRole('navigation', { name: 'Settings categories' });
    await nav.getByRole('link', { name: 'API providers' }).click();
    await page.getByRole('button', { name: 'Add provider' }).click();
    await page.getByLabel('Provider name').fill('Browser fixture');
    await page.getByLabel('Base URL').fill(`http://127.0.0.1:${provider.address().port}/v1`);
    await page.getByLabel('API Key', { exact: true }).fill('browser-fixture-key');
    await page.getByText('Additional compatible protocols').click();
    await page.getByRole('checkbox', { name: 'Anthropic Messages' }).check();
    await page.getByRole('button', { name: 'Fetch models' }).click();
    await expect(page.getByText(/1 model available/)).toBeVisible();
    await page.getByLabel('Test model').fill('fixture-model');
    await page.getByRole('button', { name: 'Test protocol' }).click();
    await expect(page.getByText('OpenAI Responses responded for fixture-model.')).toBeVisible();
    await page.getByRole('button', { name: 'Save provider' }).click();
    const card = page.getByRole('article', { name: 'Browser fixture' });
    await expect(card).toBeVisible();
    const providerId = (await (await request.get('/api/providers')).json()).providers.find(p => p.name === 'Browser fixture').id;
    await nav.getByRole('link', { name: 'Agents' }).click();
    await expect(page.locator('form.agent-connection')).toHaveCount(7);
    for (const agent of ['Codex', 'Claude Code', 'Pi']) {
      const row = page.getByRole('form', { name: agent, exact: true });
      await row.getByLabel(agent + ' provider').selectOption(providerId);
      await row.getByLabel(agent + ' default model').fill('fixture-model');
      await row.getByRole('button', { name: 'Save selection' }).click();
      await expect(row.getByRole('button', { name: 'Save selection' })).toHaveCount(0);
    }
    await expect(page.getByLabel('Gemini CLI provider').locator('option', { hasText: 'Browser fixture' })).toHaveCount(0);
    await page.reload();
    await expect(page.getByLabel('Pi provider')).toHaveValue(providerId);
    await expect(page.getByLabel('Claude Code default model')).toHaveValue('fixture-model');
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: 'test-results/agents-mobile.png', fullPage: true });
    await page.setViewportSize({ width: 1280, height: 900 });
    await nav.getByRole('link', { name: 'API providers' }).click();
    await card.getByRole('button', { name: 'Edit provider' }).click();
    await expect(page.locator('input[type="password"]')).toHaveValue('');
    await page.getByRole('button', { name: 'Fetch models' }).click();
    await expect(page.getByText(/1 model available/)).toBeVisible();
    expect(modelRequests.map(r => r.path)).toEqual(['/v1/models', '/v1/responses', '/v1/models']);
    expect(modelRequests.every(r => r.authorization === 'Bearer browser-fixture-key')).toBe(true);
    const address = page.getByLabel('Base URL');
    await address.fill(`http://127.0.0.1:${provider.address().port}/unavailable`);
    await address.press('Tab');
    await expect(page.getByRole('alert')).toHaveText('Model discovery failed. Check the Base URL and API Key.');
    expect(modelRequests.at(-1)).toEqual({ path: '/unavailable/models', authorization: undefined });
    const publicState = await (await request.get('/api/providers')).json();
    expect(JSON.stringify(publicState)).not.toContain('browser-fixture-key');
    expect(publicState.storage).toBe('postgresql');
    const badOrigin = await request.post('/api/providers', { data: { action: 'activate', id: '', expected_revision: publicState.revision }, headers: { Origin: 'https://untrusted.invalid' } });
    expect(badOrigin.status()).toBe(403);
    const badType = await request.post('/api/providers', { data: '{}', headers: { 'Content-Type': 'text/plain' } });
    expect(badType.status()).toBe(415);
    await nav.getByRole('link', { name: 'Memory retrieval' }).click();
    const memory = page.getByRole('form', { name: 'Project memory retrieval' });
    await memory.getByLabel('Memory provider').selectOption(publicState.active.codex);
    await memory.getByLabel('Embedding model').fill('fixture-embedding');
    await memory.getByRole('button', { name: 'Save memory retrieval' }).click();
    await expect(page.getByText('Memory retrieval saved. New pickups use these settings; existing task inputs remain captured.')).toBeVisible();
    await page.reload();
    await expect(memory.getByLabel('Embedding model')).toHaveValue('fixture-embedding');
    const withMemory = await (await request.get('/api/providers')).json();
    expect(withMemory.active).toEqual(publicState.active);
    expect(withMemory.providers).toEqual(publicState.providers);
    expect(withMemory.embeddings).toMatchObject({ provider_id: publicState.active.codex, model: 'fixture-embedding' });
    expect(JSON.stringify(withMemory)).not.toContain('browser-fixture-key');
    await nav.getByRole('link', { name: 'API providers' }).click();
    await card.getByRole('button', { name: 'Edit provider' }).click();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.getByRole('button', { name: 'Save provider' })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.screenshot({ path: 'test-results/providers-mobile.png', fullPage: true });
  } finally {
    await new Promise((resolve) => provider.close(resolve));
  }
});
