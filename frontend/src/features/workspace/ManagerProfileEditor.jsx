import { useEffect, useId, useRef, useState } from 'react';
import Button from '../../components/ui/Button';
import ProductError from '../../components/ui/ProductError';
import { useManagerProfile } from './managerProfile';

function ProfileForm({ profile, save, onCancel, t }) {
  const id = useId();
  const [displayName, setDisplayName] = useState(profile.display_name);
  const [username, setUsername] = useState(profile.username);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const displayNameInput = useRef(null);
  useEffect(() => { displayNameInput.current?.focus(); }, []);

  const submit = async event => {
    event.preventDefault();
    if (busy) return;
    const name = displayName.trim();
    if (!name) {
      const input = event.currentTarget.elements.display_name;
      input.setCustomValidity(t('managerProfile.nameRequired'));
      input.reportValidity();
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await save({ display_name: name, username: username.trim() });
      onCancel();
    } catch (caught) {
      setError(caught);
    } finally {
      setBusy(false);
    }
  };

  return <form className="workspace-manager-profile__form" aria-labelledby={id + '-title'} onSubmit={submit}>
    <h3 id={id + '-title'}>{t('managerProfile.settings')}</h3>
    <div className="workspace-entry-field">
      <label htmlFor={id + '-name'}>{t('managerProfile.displayName')}</label>
      <input ref={displayNameInput} id={id + '-name'} name="display_name" required autoComplete="off" value={displayName}
        onChange={event => {
          event.currentTarget.setCustomValidity('');
          setDisplayName(event.target.value);
        }} />
    </div>
    <div className="workspace-entry-field">
      <label htmlFor={id + '-username'}>{t('managerProfile.username')}</label>
      <input id={id + '-username'} name="username" autoComplete="off" autoCapitalize="none" spellCheck={false}
        value={username} onChange={event => setUsername(event.target.value)} />
    </div>
    {error ? <ProductError error={error} t={t} /> : null}
    <div className="workspace-manager-profile__actions">
      <Button type="button" variant="secondary" disabled={busy} onClick={onCancel}>{t('workspaceEntry.dialog.cancel')}</Button>
      <Button type="submit" busy={busy} disabled={busy}>{t('managerProfile.save')}</Button>
    </div>
  </form>;
}

export default function ManagerProfileEditor({ t }) {
  const { profile, status, retry, save } = useManagerProfile();
  const [editing, setEditing] = useState(false);
  const action = useRef(null);
  const returnFocus = useRef(false);
  useEffect(() => {
    if (!editing && returnFocus.current) {
      action.current?.focus();
      returnFocus.current = false;
    }
  }, [editing]);
  if (status === 'error') return <Button type="button" variant="secondary" onClick={retry}>{t('managerProfile.retry')}</Button>;
  if (editing) return <ProfileForm profile={profile} save={save} onCancel={() => {
    returnFocus.current = true;
    setEditing(false);
  }} t={t} />;
  return <div className="workspace-manager-profile__actions">
    <Button ref={action} type="button" variant="secondary" disabled={status !== 'ready'} onClick={() => setEditing(true)}>
      {t(profile.display_name ? 'managerProfile.settings' : 'managerProfile.nameAction')}
    </Button>
  </div>;
}
