/**
 * [INPUT]: Project and Role Codex settings at the Team revision opened by the user.
 * [OUTPUT]: A revision-bound Team command for new Worker assignments.
 * [POS]: Edit Worker permissions in the existing Team dialog.
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { useId, useState } from 'react';
import Button from '../../components/ui/Button';
import ProductError from '../../components/ui/ProductError';
import TeamDialogFrame from './TeamDialogFrame';

const choices = { sandbox: ['read-only', 'workspace-write'], approval: ['never', 'auto_review'] };

export default function WorkerPermissionsDialog({ role, project, revision, saving, error, onClose, onSubmit, t }) {
  const id = useId();
  const [mode, setMode] = useState(role?.workerPermissions?.mode || 'inherit');
  const [values, setValues] = useState(() => role ? role.workerPermissions?.values || {} : project);
  const [conflict, setConflict] = useState(false);
  const fieldsVisible = !role || mode !== 'inherit';
  const effective = { ...(role ? project : {}), ...(fieldsVisible ? values : {}) };
  const incompatible = effective.sandbox === 'read-only' && effective.approval === 'auto_review';
  const submit = (event) => {
    event.preventDefault();
    if (fieldsVisible && incompatible) {
      setConflict(true);
      event.currentTarget.elements.approval.focus();
      return;
    }
    const command = role
      ? { kind: 'set_role_worker_permissions', role: role.role, permissions: { mode, values: fieldsVisible ? values : {} } }
      : { kind: 'set_project_worker_permissions', permissions: values };
    onSubmit(command, revision);
  };
  const changeValue = (field, value) => {
    setConflict(false);
    setValues(current => {
      const next = { ...current, [field]: value };
      if (!value) delete next[field];
      return next;
    });
  };
  return <TeamDialogFrame as="form" onSubmit={submit} onClose={onClose} closeDisabled={saving} dismissLocked={saving}
    title={role ? t('team.permissions.roleTitle', { role: role.label }) : t('team.permissions.projectTitle')}
    description={t('team.permissions.scope')} closeLabel={t('team.dialog.close')}>
    {error ? <ProductError error={error} t={t} /> : null}
    <div className="team-dialog__fields">
      {role ? <div className="team-permission-field">
        <label htmlFor={`${id}-mode`}>{t('team.permissions.mode')}</label>
        <select id={`${id}-mode`} name="mode" value={mode} disabled={saving}
          onChange={event => { setMode(event.target.value); setConflict(false); }}>
          {['inherit', 'custom', 'manager'].map(item => <option key={item} value={item}>{t(`team.permissions.${item}`)}</option>)}
        </select>
      </div> : null}
      {fieldsVisible ? Object.entries(choices).map(([field, options]) => <div key={field} className="team-permission-field">
        <label htmlFor={`${id}-${field}`}>{t(`team.permissions.${field}`)}</label>
        <select id={`${id}-${field}`} name={field} value={values[field] || ''} disabled={saving}
          aria-invalid={field === 'approval' && conflict || undefined}
          aria-describedby={field === 'approval' && conflict ? `${id}-conflict` : undefined}
          onChange={event => changeValue(field, event.target.value)}>
          <option value="">{role && project[field]
            ? t('team.permissions.fromProject', { value: t(`team.permissions.${project[field]}`) })
            : t(role ? 'team.permissions.inherit' : 'team.permissions.default')}</option>
          {options.map(option => <option key={option} value={option}>{t(`team.permissions.${option}`)}</option>)}
        </select>
      </div>) : null}
    </div>
    {fieldsVisible && effective.approval === 'auto_review' ? <p className="team-permissions-help">
      {t('team.permissions.autoReviewScope')}
    </p> : null}
    {conflict ? <p id={`${id}-conflict`} role="alert">{t('team.permissions.incompatible')}</p> : null}
    <footer className="team-dialog__footer">
      <Button variant="secondary" onClick={onClose} disabled={saving}>{t('team.dialog.cancel')}</Button>
      <Button type="submit" busy={saving}>{t('team.permissions.save')}</Button>
    </footer>
  </TeamDialogFrame>;
}
