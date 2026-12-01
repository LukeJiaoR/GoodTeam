import { useEffect, useId, useState } from 'react';
import Button from '../../components/ui/Button';
import { postJson, requestJson } from '../../lib/api/client';
import './personalSkill.css';

const endpoint = '/api/personal-skill';

function download(name, content, type) {
  const url = URL.createObjectURL(new Blob([content], { type }));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function EntryForm({ entry, label, busy, onSave, onCancel }) {
  const [understanding, setUnderstanding] = useState(entry?.understanding || '');
  const [situation, setSituation] = useState(entry?.situation || '');
  const [personal, setPersonal] = useState(entry?.personal ?? true);
  return <form className="personal-skill__form" onSubmit={event => {
    event.preventDefault();
    onSave(entry ? { action: 'edit', entry_id: entry.id, understanding, situation, personal }
      : { action: 'add', understanding, situation });
  }}>
    <label>{label('understanding')}<textarea required maxLength={800} value={understanding}
      onChange={e => setUnderstanding(e.target.value)} /></label>
    <label>{label('situation')}<textarea required maxLength={800} value={situation}
      onChange={e => setSituation(e.target.value)} /></label>
    {entry?.project && <label className="personal-skill__check"><input type="checkbox" checked={personal}
      onChange={e => setPersonal(e.target.checked)} />{label('share')}</label>}
    <div className="personal-skill__actions"><Button type="submit" disabled={busy || !understanding.trim() || !situation.trim()}>
      {label('save')}</Button><Button variant="secondary" disabled={busy} onClick={onCancel}>{label('cancel')}</Button></div>
  </form>;
}

function Trial({ trial, entry, label, busy, onSave }) {
  const [responding, setResponding] = useState(false);
  const [reading, setReading] = useState('unclear');
  const [comment, setComment] = useState('');
  const feedback = trial.feedback;
  return <li>
    <strong>{label('prediction')}</strong><p>{trial.prediction}</p>
    {trial.understanding !== entry.understanding && <p>{label('atTrial')} {trial.understanding}</p>}
    {feedback ? <>
      <strong>{label(feedback.kind === 'owner' ? 'directFeedback' : 'yourWords')}</strong><blockquote>{feedback.quote}</blockquote>
      <p>{label(feedback.reading)}{feedback.reason && ' · ' + feedback.reason}</p>
      {feedback.refinement && <p>{label('revised')} {feedback.refinement}</p>}
    </> : <>
      <p>{label('pending')}</p>
      {!entry.archived && (responding ? <form className="personal-skill__form" onSubmit={async event => {
        event.preventDefault();
        if (await onSave({ action: 'respond', entry_id: entry.id, trial_id: trial.id, reading, comment })) setResponding(false);
      }}>
        <label>{label('yourReading')}<select value={reading} onChange={e => setReading(e.target.value)}>
          {['unclear', 'supports', 'challenges'].map(key => <option key={key} value={key}>{label(key)}</option>)}
        </select></label>
        <label>{label('yourReason')}<textarea required maxLength={500} value={comment} onChange={e => setComment(e.target.value)} /></label>
        <div className="personal-skill__actions"><Button type="submit" disabled={busy || !comment.trim()}>{label('save')}</Button>
          <Button variant="secondary" disabled={busy} onClick={() => setResponding(false)}>{label('cancel')}</Button></div>
      </form> : <Button variant="secondary" disabled={busy} onClick={() => setResponding(true)}>{label('respond')}</Button>)}
    </>}
  </li>;
}

function SkillEntry({ entry, label, busy, editing, onEdit, onSave }) {
  const latest = [...entry.trials].reverse().find(trial => trial.feedback)?.feedback;
  const standing = entry.user_edited ? 'owner' : latest?.reading || 'hypothesis';
  return <article className="personal-skill__entry">
    <p className="personal-skill__meta">{label(standing)} · {entry.personal ? label('personal') : entry.project.label}</p>
    <h3>{entry.understanding}</h3><p>{entry.situation}</p>
    <details><summary>{label('evidence')}</summary>
      {entry.origin.kind === 'conversation' ? <><strong>{label('original')} · {entry.project.label}</strong>
        <blockquote>{entry.origin.quote}</blockquote></> : <p>{label('ownerOrigin')}</p>}
      {entry.trials.length > 0 && <ol>{entry.trials.map(trial =>
        <Trial key={trial.id} {...{ trial, entry, label, busy, onSave }} />)}</ol>}
      {entry.history.length > 0 && <details><summary>{label('previous')}</summary>
        <ul>{entry.history.map((version, index) => <li key={index}>{version.understanding} · {version.situation}</li>)}</ul>
      </details>}
    </details>
    {editing ? <EntryForm {...{ entry, label, busy, onSave }} onCancel={() => onEdit('')} /> :
      <div className="personal-skill__actions">
        {!entry.archived && <Button variant="secondary" disabled={busy} onClick={() => onEdit(entry.id)}>{label('edit')}</Button>}
        <Button variant="secondary" disabled={busy} onClick={() => onSave({ action: 'archive', entry_id: entry.id, archived: !entry.archived })}>
          {label(entry.archived ? 'restore' : 'archive')}</Button>
      </div>}
  </article>;
}

export default function PersonalSkillSettings({ t }) {
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const [switchRequest, setSwitchRequest] = useState(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [editing, setEditing] = useState('');
  const switchId = useId();
  const label = key => t('personalSkill.' + key);
  useEffect(() => {
    const abort = new AbortController();
    requestJson(endpoint, { signal: abort.signal }).then(result => {
      if (!abort.signal.aborted) setData(result);
    }).catch(failure => { if (!abort.signal.aborted) setError(failure.message); });
    return () => abort.abort();
  }, [refresh]);
  const reload = () => { setError(''); setNotice(''); setRefresh(v => v + 1); };
  const save = async command => {
    setBusy(true); setError(''); setNotice('');
    try {
      const result = await postJson(endpoint, { ...command, expected_revision: data.profile.revision });
      setData(result);
      if (command.action === 'add' || command.action === 'edit') setEditing('');
      setNotice(label('saved')); return true;
    } catch (failure) { setError(failure.status === 409 ? label('conflict') : failure.message); return false; }
    finally { setBusy(false); }
  };
  const toggle = async enabled => {
    setSwitchRequest(enabled);
    try { await save({ action: 'toggle', enabled }); }
    finally { setSwitchRequest(null); }
  };
  const profile = data?.profile;
  const renderEntry = entry => <SkillEntry key={entry.id} {...{ entry, label, busy }} editing={editing === entry.id}
    onEdit={setEditing} onSave={save} />;
  const archived = profile?.entries.filter(entry => entry.archived) || [];
  const visible = profile?.entries.filter(entry => !entry.archived).slice().reverse() || [];
  return <section className="studio-settings-section personal-skill" aria-labelledby="personal-skill-title">
    <h2 id="personal-skill-title">{t('settings.personalSkill')}</h2>
    <p>{label('intro')}</p>
    {error && <div role="alert"><p>{error}</p><Button variant="secondary" onClick={reload}>{label('reload')}</Button></div>}
    {!profile && !error && <p role="status">{label('loading')}</p>}
    {profile && <>
      <label className="personal-skill__toggle" htmlFor={switchId}>{label('enable')}
        <input id={switchId} type="checkbox" role="switch" switch="" checked={switchRequest ?? profile.enabled} disabled={busy}
          aria-describedby={switchId + '-hint'} onChange={e => toggle(e.target.checked)} />
      </label><p id={switchId + '-hint'}>{switchRequest === null ? label(profile.enabled ? 'on' : 'off') : t('providers.saving')}</p>
      <div className="personal-skill__heading"><h3>{label('entries')}</h3>
        <Button variant="secondary" disabled={busy} onClick={() => setEditing('new')}>{label('add')}</Button></div>
      {editing === 'new' && <EntryForm {...{ label, busy }} onSave={save} onCancel={() => setEditing('')} />}
      {visible.length ? visible.map(renderEntry) : <p>{label('empty')}</p>}
      {archived.length > 0 && <details><summary>{label('archived')} ({archived.length})</summary>{archived.map(renderEntry)}</details>}
      <details className="personal-skill__export"><summary>{label('portable')}</summary>
        <pre>{data.markdown}</pre><div className="personal-skill__actions">
          <Button variant="secondary" onClick={() => download('SKILL.md', data.markdown, 'text/markdown')}>{label('markdown')}</Button>
          <Button variant="secondary" onClick={() => download('profile.v1.json', JSON.stringify(profile, null, 2), 'application/json')}>
            {label('backup')}</Button></div>
      </details>
      <p role="status" className="personal-skill__notice">{notice}</p>
    </>}
  </section>;
}
