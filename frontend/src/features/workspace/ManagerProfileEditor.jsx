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
  const usernameInput = useRef(null);
  const invalidName = error?.code === 'invalid_manager_display_name';
  const invalidUsername = error?.code === 'invalid_manager_username';
  useEffect(() => { displayNameInput.current?.focus(); }, []);
  useEffect(() => {
    if (invalidName) displayNameInput.current?.focus();
    if (invalidUsername) usernameInput.current?.focus();
  }, [invalidName, invalidUsername]);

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
        aria-invalid={invalidName || undefined}
        aria-describedby={invalidName ? id + '-error' : undefined}
        onChange={event => {
          event.currentTarget.setCustomValidity('');
          if (invalidName) setError(null);
          setDisplayName(event.target.value);
        }} />
    </div>
    <div className="workspace-entry-field">
      <label htmlFor={id + '-username'}>{t('managerProfile.username')}</label>
      <input ref={usernameInput} id={id + '-username'} name="username" autoComplete="off" autoCapitalize="none" spellCheck={false}
        aria-invalid={invalidUsername || undefined}
        aria-describedby={invalidUsername ? id + '-username-hint ' + id + '-error' : id + '-username-hint'}
        value={username} onChange={event => {
          if (invalidUsername) setError(null);
          setUsername(event.target.value);
        }} />
      <p id={id + '-username-hint'}>{t('managerProfile.usernameHint')}</p>
    </div>
    {error ? <div id={id + '-error'}><ProductError error={error} t={t} /></div> : null}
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
