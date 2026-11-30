import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import RoleSkillsDialog from './RoleSkillsDialog';

it('saves the selected version and digest against the revision on which the draft was opened', async () => {
  const versions = [
    { version_id: 'v1', package_digest: 'digest-1' },
    { version_id: 'v2', package_digest: 'digest-2' },
  ];
  const api = { getSkillLibrary: async () => ({ skills: [{ skill_id: 'docs', name: 'Docs', versions }] }) };
  const item = { skill_id: 'docs', ...versions[0], activation: 'on_demand', enabled: false, display_name: 'Docs' };
  const role = { role: 'research', label: 'Research', skillBinding: {
    mode: 'custom', subject: 'role:research', bindingRevision: 2, items: [item],
  } };
  const onSubmit = vi.fn();
  const props = { api, projectKey: 'DEMO', role, currentTeamRevision: 8, onSubmit, onClose: vi.fn(), t: (key) => key };
  const view = render(<RoleSkillsDialog {...props} />);
  const select = await screen.findByRole('combobox', { name: 'team.roleSkills.version' });
  fireEvent.change(select, { target: { value: 'v2' } });
  view.rerender(<RoleSkillsDialog {...props} currentTeamRevision={9}
    role={{ ...role, skillBinding: { ...role.skillBinding, bindingRevision: 3 } }} />);
  fireEvent.click(screen.getByRole('button', { name: 'team.roleSkills.save' }));
  expect(onSubmit).toHaveBeenCalledWith({
    kind: 'set_role_skills', subject: 'role:research', mode: 'custom', expected_binding_revision: 2,
    bindings: [{ skill_id: 'docs', ...versions[1], activation: 'on_demand', enabled: false }],
  }, { expectedTeamRevision: 8 });
});
