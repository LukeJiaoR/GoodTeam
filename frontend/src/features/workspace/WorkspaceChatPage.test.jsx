import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Outlet, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, expect, test, vi } from 'vitest';
import { translate } from '../../i18n';
import WorkspaceChatPage from './WorkspaceChatPage';
import { workspaceApi } from './workspaceApi';

function Layout() {
  return <Outlet context={{ language: 'en', t: (key, params) => translate('en', key, params) }} />;
}

function Location() {
  const location = useLocation();
  return <output aria-label="current location">{location.pathname}</output>;
}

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

  render(<MemoryRouter initialEntries={['/']}>
    <Routes>
      <Route element={<Layout />}>
        <Route path="/" element={<WorkspaceChatPage />} />
        <Route path="/projects/:projectKey/work" element={<Location />} />
      </Route>
    </Routes>
  </MemoryRouter>);

  await screen.findByRole('heading', { name: 'Start with the idea' });
  await user.type(screen.getByRole('textbox', { name: 'Message' }), '想做库存工具');
  await user.click(screen.getByRole('button', { name: 'Send' }));
  await screen.findByRole('button', { name: 'Create empty project' });
  expect(screen.getByText('想做库存工具')).toBeInTheDocument();
});
