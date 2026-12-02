import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider, useOutletContext } from 'react-router-dom';
import { afterEach, expect, test, vi } from 'vitest';
import { createProductRoutes } from '../../app/AppRouter';
import ProjectConversation from '../runs/workspace/ProjectConversation';
import { workspaceApi } from './workspaceApi';

afterEach(() => {
  sessionStorage.clear();
  vi.restoreAllMocks();
});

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

test.each(['tab storage', 'server receipt'])('create-and-start recovers after reload through %s', async recovery => {
  const useServerReceipt = recovery === 'server receipt';
  const user = userEvent.setup();
  const original = { message_id: 'm1', actor: 'user', content: 'Only record inbound stock', created_at: '2026-12-02T00:00:00Z' };
  const initial = {
    session_id: 'workspace-test',
    timeline: [original],
    runtime: { configured: false },
    default_parent: '/tmp',
    available_source_message_ids: ['m1'],
  };
  const later = { ...original, message_id: 'm2', content: 'Build a monthly report' };
  let snapshot = initial;
  vi.spyOn(workspaceApi, 'getWorkspaceConversation').mockImplementation(async () => snapshot);
  const submit = vi.spyOn(workspaceApi, 'createEmptyWorkspaceProject')
    .mockImplementationOnce(async request => {
      snapshot = { ...initial, timeline: [original, later], available_source_message_ids: ['m2'],
        entry_operations: { [request.operation_id]: { ...request, kind: 'create_empty_project',
          status: 'completed', start_request_accepted: !useServerReceipt } } };
      throw new Error('Response lost after registration');
    })
    .mockImplementation(async request => ({
      accepted: true,
      session: { ...snapshot, entry_operations: { [request.operation_id]: {
        ...snapshot.entry_operations[request.operation_id], start_request_accepted: true,
      } } },
    }));

  function mount() {
    const router = createMemoryRouter(createProductRoutes(), { initialEntries: ['/'] });
    return render(<RouterProvider router={router} />);
  }

  const first = mount();
  await user.click(await screen.findByRole('button', { name: 'Create an empty project' }));
  await user.type(screen.getByRole('textbox', { name: 'Project name' }), 'inventory');
  await user.click(screen.getByRole('checkbox', { name: 'Start work on the latest selected message after creating the project' }));
  await user.click(screen.getByRole('button', { name: 'Create and start' }));
  await screen.findByRole('alert');
  first.unmount();
  if (useServerReceipt) sessionStorage.clear();

  mount();
  await user.click(await screen.findByRole('button', { name: 'Resume project setup' }));
  expect(submit).toHaveBeenCalledTimes(2);
  expect(submit.mock.calls[1][0]).toEqual(submit.mock.calls[0][0]);
  expect(submit.mock.calls[1][0]).toMatchObject({
    name: 'inventory', source_message_ids: ['m1'], start_message_id: 'm1',
  });
  expect(screen.queryByRole('button', { name: 'Resume project setup' })).not.toBeInTheDocument();
  await user.click(await screen.findByRole('button', { name: 'Create an empty project' }));
  expect(screen.queryByRole('checkbox', { name: original.content })).not.toBeInTheDocument();
  expect(screen.getByRole('checkbox', { name: later.content })).toBeChecked();
});

test('resubmitting an exact form without browser storage uses its empty-project receipt', async () => {
  const user = userEvent.setup();
  const fields = { parent: '/tmp', name: 'inventory', display_name: 'inventory',
    source_message_ids: [], start_message_id: '' };
  const recorded = (operation_id, kind, values = {}) => ({
    ...fields, ...values, operation_id, kind, status: 'creating',
  });
  const initial = {
    session_id: 'workspace-test', timeline: [], default_parent: '/tmp',
    entry_operations: {
      local: recorded('local', 'import_local_project'),
      otherSource: recorded('other-source', 'create_empty_project', { source_message_ids: ['unrelated'] }),
      original: recorded('original', 'create_empty_project'),
    },
  };
  vi.spyOn(workspaceApi, 'getWorkspaceConversation').mockResolvedValue(initial);
  const submit = vi.spyOn(workspaceApi, 'createEmptyWorkspaceProject')
    .mockResolvedValue({ accepted: true, session: initial });

  const router = createMemoryRouter(createProductRoutes(), { initialEntries: ['/'] });
  render(<RouterProvider router={router} />);
  await user.click(await screen.findByRole('button', { name: 'Create an empty project' }));
  await user.type(screen.getByRole('textbox', { name: 'Project name' }), 'inventory');
  await user.click(screen.getByRole('button', { name: 'Create and open' }));
  expect(submit).toHaveBeenCalledExactlyOnceWith({ operation_id: 'original', ...fields });
});

test('the workspace names its Manager optionally and direct Work visits load the same profile', async () => {
  const user = userEvent.setup();
  const reply = { message_id: 'manager-reply', actor: 'assistant', content: 'I can help with that.',
    created_at: '2026-12-02T00:00:00Z' };
  let profile = { display_name: '', username: '' };
  const load = vi.spyOn(workspaceApi, 'getManagerProfile').mockImplementation(async () => profile);
  const save = vi.spyOn(workspaceApi, 'saveManagerProfile')
    .mockRejectedValueOnce(new Error('Service unavailable'))
    .mockRejectedValueOnce(Object.assign(new Error('Use an optional leading @ and no spaces.'), {
      code: 'invalid_manager_username',
    }))
    .mockImplementation(async fields => (profile = { ...fields, username: fields.username.replace(/^@/, '') }));
  vi.spyOn(workspaceApi, 'getWorkspaceConversation').mockResolvedValue({
    session_id: 'workspace-test', timeline: [reply], runtime: { configured: true },
  });
  function Work() {
    const { t, language } = useOutletContext();
    return <ProjectConversation projectKey="DEMO" language={language} t={t} timeline={[reply]} />;
  }
  function open(path) {
    const router = createMemoryRouter(createProductRoutes({ WorkComponent: Work }), { initialEntries: [path] });
    return { router, view: render(<RouterProvider router={router} />) };
  }

  const { router, view } = open('/');
  await screen.findByRole('heading', { name: 'Talk with the Bot' });
  expect(screen.getByText('Bot')).toBeVisible();
  expect(screen.getByRole('textbox', { name: 'Message' })).toBeEnabled();
  await user.click(await screen.findByRole('button', { name: 'Name your Manager' }));
  const name = screen.getByRole('textbox', { name: 'Display name' });
  const username = screen.getByRole('textbox', { name: 'Username (optional)' });
  expect(name).toHaveFocus();
  expect(username).toHaveValue('');
  await user.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(save).not.toHaveBeenCalled();
  await user.type(name, '小满');
  await user.type(username, 'Bad handle');
  await user.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(await screen.findByText('Service unavailable')).toBeVisible();
  expect(screen.getByRole('heading', { name: 'Talk with the Bot' })).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(await screen.findByText('Use an optional leading @ and no spaces.')).toBeVisible();
  expect(username).toHaveFocus();
  expect(username).toHaveAttribute('aria-invalid', 'true');
  await user.clear(username);
  await user.type(username, '@Blend');
  await user.click(screen.getByRole('button', { name: 'Save profile' }));
  await screen.findByRole('heading', { name: '小满' });
  expect(within(screen.getByRole('log')).getByText('小满')).toBeVisible();
  expect(screen.getByText('@Blend')).toBeVisible();

  await act(() => router.navigate('/projects/DEMO/work'));
  expect(screen.getByRole('heading', { name: '小满' })).toBeVisible();
  expect(screen.getAllByText('小满')).toHaveLength(2);
  expect(load).toHaveBeenCalledTimes(1);
  view.unmount();

  const direct = open('/projects/DEMO/work');
  await screen.findByRole('heading', { name: '小满' });
  expect(screen.getByText('@Blend')).toBeVisible();
  await act(() => direct.router.navigate('/'));
  await user.click(await screen.findByRole('button', { name: 'Manager profile' }));
  await user.clear(screen.getByRole('textbox', { name: 'Display name' }));
  await user.type(screen.getByRole('textbox', { name: 'Display name' }), '谷雨');
  await user.clear(screen.getByRole('textbox', { name: 'Username (optional)' }));
  await user.click(screen.getByRole('button', { name: 'Save profile' }));
  expect(await screen.findByRole('heading', { name: '谷雨' })).toBeVisible();
  expect(screen.queryByText('@Blend')).not.toBeInTheDocument();
  expect(save).toHaveBeenLastCalledWith({ display_name: '谷雨', username: '' });
  await act(() => direct.router.navigate('/projects/DEMO/work'));
  expect(screen.getByRole('heading', { name: '谷雨' })).toBeVisible();
  expect(screen.queryByText('@Blend')).not.toBeInTheDocument();
});
