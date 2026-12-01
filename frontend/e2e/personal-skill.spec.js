import { expect, test } from '@playwright/test';
import { Buffer } from 'node:buffer';

test('the local owner can enable, tune, pause and take their Skill to another host', async ({ page, request }) => {
  const archiveRequests = [];
  page.on('request', outgoing => {
    if (new URL(outgoing.url()).pathname === '/api/personal-skill') archiveRequests.push(outgoing.method());
  });
  await page.addInitScript(() => localStorage.setItem('gt-language', 'zh-CN'));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/settings');
  await page.getByRole('link', { name: '个人 Skill', exact: true }).click();
  const toggle = page.getByRole('switch', { name: '启用个人 Skill' });
  await expect(toggle).not.toBeChecked();
  await toggle.focus();
  await page.keyboard.press('Space');
  await expect(toggle).toBeChecked();
  await expect(page.getByText(/照常和 Manager 聊项目/)).toBeVisible();
  await expect(toggle).toBeEnabled();
  const seed = await request.post('/api/personal-skill', { data: { action: 'add', expected_revision: 1,
    understanding: '把精力放到当前限制交付的地方', situation: '安排下一轮工程投入时' } });
  expect(seed.ok()).toBe(true);
  await page.reload();
  const entry = page.getByRole('article').filter({ hasText: '把精力放到当前限制交付的地方' });
  await expect(entry.getByRole('button')).toHaveCount(1);
  await expect(page.getByText(/补充一条|查看依据与尝试|写下我的反馈|过去的表述/)).toHaveCount(0);
  await entry.getByRole('button', { name: '微调' }).click();
  await page.getByLabel('适用情境').fill('产品探索期，尤其在安排下一轮投入时');
  await page.getByRole('button', { name: '保存', exact: true }).click();
  await expect(entry).toContainText('产品探索期');
  await toggle.uncheck();
  await expect(page.getByText(/已关闭。开启后/)).toBeVisible();
  await page.reload();
  await expect(toggle).not.toBeChecked();
  await expect(entry).toBeVisible();
  await entry.getByRole('button', { name: '微调' }).click();
  await entry.getByRole('button', { name: '归档' }).click();
  await page.getByText('已归档 (1)', { exact: true }).click();
  await entry.getByRole('button', { name: '恢复使用' }).click();
  await expect(entry).toBeVisible();
  await page.getByText('导出个人 Skill', { exact: true }).click();
  expect(archiveRequests).toEqual([]);
  const downloaded = page.waitForEvent('download');
  await page.getByRole('button', { name: '备份完整记录（JSON）' }).click();
  const file = await downloaded;
  const stream = await file.createReadStream();
  const chunks = [];
  for await (const chunk of stream) chunks.push(chunk);
  const profile = JSON.parse(Buffer.concat(chunks).toString());
  expect(profile).toMatchObject({ schema: 'personal-skill.v1', enabled: false, entries: [{ archived: false }] });
  expect(profile.entries[0].history[0].situation).toBe('安排下一轮工程投入时');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  for (const path of ['/api/personal-skill/current', '/api/personal-skill']) {
    const crossSite = await request.get(path, { headers: { 'Sec-Fetch-Site': 'cross-site' } });
    expect(crossSite.status()).toBe(403);
  }
});
