/**
 * [INPUT]: 隔离项目与 Team 命令 API。
 * [OUTPUT]: 验证角色、Worker 及 Codex 权限配置的保存与重试。
 * [POS]: 检查角色配置的写入范围。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { expect, expectNoWorkerJobs, importProject, test } from './fixtures.js';

test('project and Role Codex permission settings survive reload without dispatching a job', async ({ page, fixture }) => {
  await importProject(page, fixture);
  await page.goto(`/projects/${fixture.key}/team`);
  const defaults = page.getByRole('button', { name: 'Codex Worker defaults' });
  await defaults.click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Sandbox', { exact: true }).selectOption('workspace-write');
  await dialog.getByLabel('Command approval', { exact: true }).selectOption('auto_review');
  await expect(dialog).toContainText('outside its sandbox');
  await dialog.getByRole('button', { name: 'Save permissions' }).click();
  await expect(dialog).toHaveCount(0);
  const state = async () => {
    const res = await page.request.get(`/api/state?project=${fixture.key}`);
    expect(res.ok()).toBeTruthy();
    return res.json();
  };
  const qa = (await state()).team.roles.find(role => role.role === 'qa');
  const qaRow = page.getByRole('article', { name: qa.label, exact: true });
  await qaRow.locator('details > summary').click();
  await qaRow.getByRole('button', { name: 'Codex permissions' }).click();
  await dialog.getByLabel('Role policy', { exact: true }).selectOption('manager');
  await dialog.getByLabel('Command approval', { exact: true }).selectOption('never');
  await dialog.getByRole('button', { name: 'Save permissions' }).click();
  await expect(dialog).toHaveCount(0);
  await page.reload();
  const snapshot = await state();
  expect(snapshot.team.worker_permissions).toEqual({ sandbox: 'workspace-write', approval: 'auto_review' });
  expect(snapshot.team.roles.find(role => role.role === 'qa').worker_permissions).toEqual({ mode: 'manager', values: { approval: 'never' } });
  expectNoWorkerJobs(fixture.root);
});

test('team settings opens the selected project and saves a worker without dispatching work', async ({ page, fixture }, testInfo) => {
  await importProject(page, fixture);
  await page.goto('/settings');
  const categories = page.getByRole('navigation', { name: 'Settings categories' });
  await categories.getByRole('link', { name: 'Team and execution' }).click();
  await page.getByRole('main').getByRole('link', { name: new RegExp(fixture.name) }).click();
  await expect(page).toHaveURL(new RegExp('/projects/' + fixture.key + '/settings\\?section=team$'));
  await expect(page.getByRole('heading', { level: 2, name: 'Team and execution' })).toBeVisible();
  await expect(page.getByRole('main')).toHaveCount(1);
  await expect(page.getByRole('button', { name: 'Configure assistant' })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('team-settings-desktop.png') });
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('team-settings-mobile.png') });
  await page.getByRole('button', { name: 'Worker management', exact: true }).click();
  await page.getByRole('button', { name: 'Add worker', exact: true }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Role', { exact: true }).selectOption('research');
  await dialog.getByLabel('Name', { exact: true }).fill('Default Codex Worker');
  await dialog.getByLabel('Agent', { exact: true }).selectOption('codex');
  await expect(dialog.getByLabel('Model', { exact: true })).toHaveValue('gpt-5.6-sol');
  await dialog.getByRole('button', { name: 'Add worker', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await page.reload();
  await expect(categories.getByRole('link', { name: 'Team and execution' })).toHaveAttribute('aria-current', 'page');
  const response = await page.request.get(`/api/state?project=${fixture.key}`);
  expect(response.ok()).toBeTruthy();
  const state = await response.json();
  const worker = state.team.roles.find((role) => role.role === 'research').workers.find((item) => item.name === 'Default Codex Worker');
  expect(worker).toMatchObject({ provider: 'codex', model: 'gpt-5.6-sol', reasoning_depth: 'default' });
  expect(state.active_run).toBeFalsy();
});

test('role settings persist and keep paused workers, individual instructions and other roles intact', async ({ page, fixture }) => {
  await importProject(page, fixture);
  await page.goto(`/projects/${fixture.key}/team`);
  const readTeam = async () => {
    const response = await page.request.get(`/api/state?project=${fixture.key}`);
    expect(response.ok()).toBeTruthy();
    return (await response.json()).team;
  };
  const team = await readTeam();
  const role = team.roles.find((item) => item.role === 'implementation');
  const worker = role.workers[0];
  const otherRoles = team.roles.filter((item) => item.role !== role.role);

  await page.getByRole('button', { name: 'Worker management', exact: true }).click();
  await expect(page.getByRole('article')).toHaveCount(team.roles.length);
  const roleRow = page.getByRole('article', { name: role.label, exact: true });
  await roleRow.locator('.team-member > summary').click();
  await roleRow.getByRole('button', { name: `Pause ${role.label} / ${worker.name} (${worker.id})`, exact: true }).click();
  await expect(roleRow.getByRole('button', { name: `Activate ${role.label} / ${worker.name} (${worker.id})`, exact: true })).toBeVisible();
  await roleRow.getByRole('button', { name: `Edit ${role.label} / ${worker.name} (${worker.id})`, exact: true }).click();
  let dialog = page.getByRole('dialog');
  await dialog.getByText('Additional instructions (optional)', { exact: true }).click();
  await dialog.getByLabel('Additional instructions', { exact: true }).fill('Keep this worker-specific instruction.');
  const endpoint = `**/api/projects/${fixture.key}/team/commands`;
  const failedRequests = [];
  await page.route(endpoint, async route => {
    failedRequests.push(route.request().postDataJSON());
    await route.fulfill({ status: 503, json: { code: 'offline', message: 'Configuration save interrupted' } });
  });
  await dialog.getByRole('button', { name: 'Save worker', exact: true }).click();
  await expect(dialog.getByRole('alert')).toBeVisible();
  await expect(dialog.getByLabel('Additional instructions', { exact: true })).toHaveValue('Keep this worker-specific instruction.');
  await page.unroute(endpoint);
  const retried = page.waitForResponse(response => response.request().method() === 'POST' && response.url().endsWith('/team/commands'));
  await dialog.getByRole('button', { name: 'Save worker', exact: true }).click();
  expect((await retried).request().postDataJSON()).toEqual(failedRequests[0]);
  await expect(dialog).toHaveCount(0);
  expect(fixture.errors.filter(error => error.includes('503 (Service Unavailable)'))).toHaveLength(1);
  fixture.errors.splice(fixture.errors.findIndex(error => error.includes('503 (Service Unavailable)')), 1);

  await page.getByRole('button', { name: 'Team responsibilities', exact: true }).click();
  await roleRow.getByRole('button', { name: `Configure ${role.label}`, exact: true }).click();
  dialog = page.getByRole('dialog', { name: `Configure ${role.label}` });
  await dialog.getByLabel('Agent', { exact: true }).selectOption('fake');
  await dialog.getByRole('button', { name: 'Enter model ID', exact: true }).click();
  await dialog.getByLabel('Model', { exact: true }).fill('isolated-role-model');
  await dialog.getByRole('button', { name: 'Apply configuration', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  expect((await readTeam()).roles.find((item) => item.role === role.role).workers[0]).toMatchObject({
    provider: 'fake', model: 'isolated-role-model', lifecycle: 'inactive',
  });

  await page.getByRole('button', { name: 'Bulk configure', exact: true }).click();
  dialog = page.getByRole('dialog');
  await dialog.getByRole('button', { name: 'Clear selection', exact: true }).click();
  await expect(dialog.getByRole('button', { name: 'Apply configuration', exact: true })).toBeDisabled();
  await dialog.getByRole('button', { name: 'Show roles in Design & implementation', exact: true }).click();
  await dialog.getByRole('checkbox', { name: /Implementation/ }).check();
  await dialog.getByLabel('Agent', { exact: true }).selectOption('fake');
  await dialog.getByRole('button', { name: 'Enter model ID', exact: true }).click();
  await dialog.getByLabel('Model', { exact: true }).fill('isolated-test-model');
  await expect(dialog.getByRole('region', { name: 'Changes to apply' })).toContainText('Selected roles · 1');
  await expect(dialog).not.toContainText(/Worker/i);
  await dialog.getByRole('button', { name: 'Apply configuration', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await page.reload();
  await roleRow.getByRole('button', { name: `Configure ${role.label}`, exact: true }).click();
  await expect(page.getByRole('dialog').getByLabel('Model', { exact: true })).toHaveValue('isolated-test-model');

  const saved = await readTeam();
  expect(saved.roles.find((item) => item.role === role.role).workers[0]).toMatchObject({
    id: worker.id, name: worker.name, lifecycle: 'inactive', provider: 'fake', model: 'isolated-test-model',
    reasoning_depth: 'default', additional_prompt: 'Keep this worker-specific instruction.',
  });
  expect(saved.manager).toEqual(team.manager);
  expect(saved.roles.filter((item) => item.role !== role.role)).toEqual(otherRoles);
  const events = await page.request.get(`/api/projects/${fixture.key}/team/events`);
  const bulkEvents = (await events.json()).events.filter((event) => event.reason === 'Configure workers in selected roles');
  expect(bulkEvents).toHaveLength(1);
  expect(bulkEvents[0].target.id).toBe(worker.id);
  expect(fixture.errors).toEqual([]);
});
