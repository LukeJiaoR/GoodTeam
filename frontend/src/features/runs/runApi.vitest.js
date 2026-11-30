import { afterEach, expect, test, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllGlobals();
});


test('requests bounded Goal history explicitly', async () => {
  const { getProjectState, getGoalHistory } = await import('./runApi');
  const fetch = vi.fn().mockResolvedValue({ ok: true, status: 200, text: async () => '{}' });
  vi.stubGlobal('fetch', fetch);
  const signal = new AbortController().signal;
  await getProjectState('A B', { signal });
  await getProjectState('A B', { signal, goalLimit: 1 });
  await getGoalHistory('A B', 'cursor+1', { signal });
  expect(fetch.mock.calls.map(call => call[0])).toEqual([
    '/api/state?project=A%20B', '/api/state?project=A%20B&goal_limit=1',
    '/api/goal-history?project=A%20B&before=cursor%2B1&goal_limit=10',
  ]);
  expect(fetch.mock.calls.every(call => call[1].signal === signal)).toBe(true);
});

test('posts project commands with their original revision, message body and cancellation signal', async () => {
  const { sendTaskAssistantMessage } = await import('./runApi');
  const { sendTeamCommands } = await import('../settings/settingsApi');
  const fetch = vi.fn().mockResolvedValue({ ok: true, status: 200, text: async () => '{}' });
  vi.stubGlobal('fetch', fetch);
  const signal = new AbortController().signal;
  const message = { message_id: 'reply-1', text: 'Continue the discussion' };
  await sendTaskAssistantMessage('A B', message, { signal });
  await sendTeamCommands('A B', [], { commandKey: 'team-1', expectedTeamRevision: 0 });
  const [[messagePath, request], [teamPath, teamRequest]] = fetch.mock.calls;
  expect(messagePath).toBe('/api/projects/A%20B/task-assistant/messages');
  expect(request).toEqual({ method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(message), signal });
  expect(teamPath).toBe('/api/projects/A%20B/team/commands');
  expect(JSON.parse(teamRequest.body)).toEqual({ commands: [], reason: '', command_key: 'team-1', expected_team_revision: 0 });
});
