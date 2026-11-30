import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { createMemoryRouter, Outlet, RouterProvider } from 'react-router-dom';
import { expect, test } from 'vitest';
import { translate } from '../../i18n';
import TeamPage from './TeamPage';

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
