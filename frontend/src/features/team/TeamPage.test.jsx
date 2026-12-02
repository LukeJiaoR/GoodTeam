import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { createMemoryRouter, Outlet, RouterProvider } from 'react-router-dom';
import { expect, test, vi } from 'vitest';
import { translate } from '../../i18n';
import TeamPage from './TeamPage';

test('a Role permission draft submits the revision that was open when editing began', async () => {
  const t = (key, values) => translate('en', key, values);
  const team = { project_key: 'APP', revision: 7, worker_permissions: { sandbox: 'workspace-write' },
    roles: [{ role: 'qa', label: 'QA', state: 'enabled' }] };
  const api = { getProjectSettings: vi.fn(async () => ({ team: structuredClone(team) })), sendTeamCommands: vi.fn() };
  const router = createMemoryRouter([{ element: <Outlet context={{ t }} />, children: [
    { path: '/projects/:projectKey/team', element: <TeamPage api={api} /> },
  ] }], { initialEntries: ['/projects/APP/team'] });
  render(<RouterProvider router={router} />);
  const qa = within(await screen.findByRole('article', { name: 'QA' }));
  fireEvent.click(qa.getByLabelText(t('team.roleSettings', { name: 'QA' })));
  fireEvent.click(qa.getByRole('button', { name: 'Codex permissions' }));
  const dialog = within(screen.getByRole('dialog'));
  team.revision = 8;
  await act(async () => document.dispatchEvent(new Event('visibilitychange')));
  expect(api.getProjectSettings).toHaveBeenCalledTimes(2);
  fireEvent.change(dialog.getByLabelText('Role policy'), { target: { value: 'manager' } });
  expect(dialog.getByLabelText('Sandbox')).toHaveValue('');
  fireEvent.change(dialog.getByLabelText('Command approval'), { target: { value: 'never' } });
  expect(api.sendTeamCommands).not.toHaveBeenCalled();
  fireEvent.click(dialog.getByRole('button', { name: 'Save permissions' }));
  expect(api.sendTeamCommands).toHaveBeenLastCalledWith('APP', [{ kind: 'set_role_worker_permissions',
    role: 'qa', permissions: { mode: 'manager', values: { approval: 'never' } } }], expect.objectContaining({ expectedTeamRevision: 7 }));
});

test('a delayed history response stays with the project that requested it', async () => {
  const t = (key, values) => translate('en', key, values);
  const first = Promise.withResolvers();
  const events = key => ({ events: [{ id: key, decision_id: key, event: key + ' decision' }] });
  const api = {
    getProjectSettings: async key => ({ team: { project_key: key }, start_context: { project_name: key } }),
    getTeamEvents: async key => key === 'FIRST' ? first.promise : events(key),
  };
  const router = createMemoryRouter([{ element: <Outlet context={{ t }} />, children: [
    { path: '/projects/:projectKey/team', element: <TeamPage api={api} /> },
  ] }], { initialEntries: ['/projects/FIRST/team'] });
  render(<RouterProvider router={router} />);
  const historyButton = () => screen.findByRole('button', { name: t('team.history.button') });
  fireEvent.click(await historyButton());
  await act(async () => router.navigate('/projects/SECOND/team'));
  fireEvent.click(await historyButton());
  const dialog = await screen.findByRole('dialog');
  await within(dialog).findByText('SECOND decision');
  await act(async () => first.resolve(events('FIRST')));
  expect(screen.queryByText('FIRST decision')).not.toBeInTheDocument();
  expect(within(dialog).getByText('SECOND decision')).toBeInTheDocument();
});
