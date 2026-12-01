import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, expect, test, vi } from 'vitest';
import { createProductRoutes } from '../../app/AppRouter';
import { workspaceApi } from './workspaceApi';

afterEach(() => vi.restoreAllMocks());

test('workspace chat preserves the idea and opens the empty-project entry action', async () => {
  const user = userEvent.setup();
  const initial = {
    session_id: 'workspace-test',
    timeline: [],
    runtime: { configured: false, agent_settings_url: '/settings?section=agents&return=%2F' },
    default_parent: '/tmp',
  };
  vi.spyOn(workspaceApi, 'getWorkspaceConversation').mockResolvedValue(initial);
  vi.spyOn(workspaceApi, 'sendWorkspaceMessage').mockResolvedValue({
    accepted: true,
    session: {
      ...initial,
      timeline: [
        { message_id: 'm1', actor: 'user', content: '想做库存工具', created_at: '2026-12-02T00:00:00Z' },
        { message_id: 'reply:m1', actor: 'assistant', content: '我记下了这个方向。', details: {
          entry_action: { kind: 'create_empty_project', display_name: '库存工具', source_message_ids: ['m1'] },
        }, created_at: '2026-12-02T00:00:01Z' },
      ],
    },
  });

  const router = createMemoryRouter(createProductRoutes(), { initialEntries: ['/'] });
  render(<RouterProvider router={router} />);

  await screen.findByRole('heading', { name: 'Start with the idea' });
  await user.type(screen.getByRole('textbox', { name: 'Message' }), '想做库存工具');
  await user.click(screen.getByRole('button', { name: 'Send' }));
  await user.click(await screen.findByRole('button', { name: 'Create empty project' }));
  expect(screen.getByRole('checkbox', { name: '想做库存工具' })).toBeChecked();
  expect(screen.getByRole('dialog', { name: 'Create an empty project' })).toBeInTheDocument();
});
