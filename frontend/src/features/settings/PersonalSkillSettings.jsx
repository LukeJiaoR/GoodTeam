import { useEffect, useId, useState } from 'react';
import Button from '../../components/ui/Button';
import { postJson, requestJson } from '../../lib/api/client';
import './personalSkill.css';

const archiveEndpoint = '/api/personal-skill';
const currentEndpoint = archiveEndpoint + '/current';

function download(name, content, type) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function EntryForm({ entry, label, busy, onSave, onCancel }) {
  const [understanding, setUnderstanding] = useState(entry.understanding);
  const [situation, setSituation] = useState(entry.situation);
  const [personal, setPersonal] = useState(entry.personal);
  return <form className="personal-skill__form" onSubmit={event => {
    event.preventDefault();
    onSave({ action: 'edit', entry_id: entry.id, understanding, situation, personal });
  }}>
    <label>{label('understanding')}<textarea required maxLength={800} value={understanding}
      onChange={event => setUnderstanding(event.target.value)} /></label>
    <label>{label('situation')}<textarea required maxLength={800} value={situation}
      onChange={event => setSituation(event.target.value)} /></label>
    {entry.project && <label className="personal-skill__check"><input type="checkbox" checked={personal}
      onChange={event => setPersonal(event.target.checked)} />{label('share')}</label>}
    <div className="personal-skill__actions">
      <Button type="submit" disabled={busy || !understanding.trim() || !situation.trim()}>{label('save')}</Button>
      <Button variant="secondary" disabled={busy} onClick={onCancel}>{label('cancel')}</Button>
      <Button variant="secondary" disabled={busy} onClick={() => onSave({ action: 'archive', entry_id: entry.id, archived: true })}>
        {label('archive')}
      </Button>
    </div>
  </form>;
}

function SkillEntry({ entry, label, busy, editing, onEdit, onSave }) {
  return <article className="personal-skill__entry">
    <h4>{entry.understanding}</h4>
    <p>{entry.situation} · {entry.personal ? label('personal') : entry.project}</p>
    {entry.local_wording.map(note => <p key={note.project_id}>{note.project} · {note.understanding}</p>)}
    {editing ? <EntryForm {...{ entry, label, busy, onSave }} onCancel={() => onEdit('')} /> :
      <Button variant="secondary" disabled={busy} onClick={() => entry.archived
        ? onSave({ action: 'archive', entry_id: entry.id, archived: false }) : onEdit(entry.id)}>
        {label(entry.archived ? 'restore' : 'edit')}
      </Button>}
  </article>;
}

export default function PersonalSkillSettings({ t }) {
  const [profile, setProfile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [pendingToggle, setPendingToggle] = useState(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [editing, setEditing] = useState('');
  const switchId = useId();
  const label = key => t('personalSkill.' + key);
  useEffect(() => {
    const abort = new AbortController();
    requestJson(currentEndpoint, { signal: abort.signal }).then(result => {
      if (!abort.signal.aborted) setProfile(result);
    }).catch(failure => { if (!abort.signal.aborted) setError(failure.message); });
    return () => abort.abort();
  }, [refresh]);
  const reload = () => { setError(''); setNotice(''); setRefresh(value => value + 1); };
  const save = async command => {
    setBusy(true); setError(''); setNotice('');
    if (command.action === 'toggle') setPendingToggle(command.enabled);
    try {
      setProfile(await postJson(currentEndpoint, { ...command, expected_revision: profile.revision }));
      if (command.action !== 'toggle') setEditing('');
      setNotice(label('saved'));
    } catch (failure) { setError(failure.status === 409 ? label('conflict') : failure.message); }
    finally { setBusy(false); setPendingToggle(null); }
  };
  const exportSkill = async format => {
    setBusy(true); setError('');
    try {
      const archive = await requestJson(archiveEndpoint);
      if (format === 'markdown') download('SKILL.md', archive.markdown, 'text/markdown');
      else download('profile.v1.json', JSON.stringify(archive.profile, null, 2), 'application/json');
    } catch (failure) { setError(failure.message); }
    finally { setBusy(false); }
  };
  const renderEntry = entry => <SkillEntry key={entry.id} {...{ entry, label, busy }} editing={editing === entry.id}
    onEdit={setEditing} onSave={save} />;
  const archived = profile?.entries.filter(entry => entry.archived) || [];
  const visible = profile?.entries.filter(entry => !entry.archived).reverse() || [];
  return <section className="studio-settings-section personal-skill" aria-labelledby="personal-skill-title">
    <h2 id="personal-skill-title">{t('settings.personalSkill')}</h2>
    {error && <div role="alert"><p>{error}</p><Button variant="secondary" onClick={reload}>{label('reload')}</Button></div>}
    {!profile && !error && <p role="status">{label('loading')}</p>}
    {profile && <>
      <label className="personal-skill__toggle" htmlFor={switchId}>{label('enable')}
        <input id={switchId} type="checkbox" role="switch" switch="" checked={pendingToggle ?? profile.enabled} disabled={busy}
          aria-describedby={switchId + '-hint'} onChange={event => save({ action: 'toggle', enabled: event.target.checked })} />
      </label>
      <p id={switchId + '-hint'}>{pendingToggle === null ? label(profile.enabled ? 'on' : 'off') : t('providers.saving')}</p>
      <h3 className="personal-skill__heading">{label('entries')}</h3>
      {visible.length ? visible.map(renderEntry) : <p>{label('empty')}</p>}
      {archived.length > 0 && <details><summary>{label('archived')} ({archived.length})</summary>{archived.map(renderEntry)}</details>}
      <details className="personal-skill__export"><summary>{label('portable')}</summary>
        <div className="personal-skill__actions">
          <Button variant="secondary" disabled={busy} onClick={() => exportSkill('markdown')}>{label('markdown')}</Button>
          <Button variant="secondary" disabled={busy} onClick={() => exportSkill('json')}>{label('backup')}</Button>
        </div>
      </details>
      <p role="status" className="personal-skill__notice">{notice}</p>
    </>}
  </section>;
}
