import { PackageOpen, RefreshCw } from 'lucide-react';
import { useRef, useState } from 'react';
import Button from '../../components/ui/Button';
import ProductError from '../../components/ui/ProductError';
import TeamDialogFrame from './TeamDialogFrame';
import useSkillLibrary from './useSkillLibrary';

function commandKey() {
  return globalThis.crypto?.randomUUID?.() || `skill-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function fileSummary(manifest = {}) {
  const files = Array.isArray(manifest.files) ? manifest.files : [];
  return {
    count: files.length,
    bytes: files.reduce((total, item) => total + Number(item?.size || 0), 0),
  };
}

export default function SkillLibraryPanel({ api, onClose, t }) {
  const previewAttempt = useRef(null);
  const {
    ready: libraryReady, loading: libraryLoading, error: libraryError, skills, hasSnapshot, reload,
  } = useSkillLibrary(api);
  const [sourcePath, setSourcePath] = useState('');
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState('');
  const mutating = busy === 'preview' || busy === 'install';

  const controlsBusy = Boolean(busy) || libraryLoading;

  const submitPreview = async (event) => {
    event.preventDefault();
    const path = sourcePath.trim();
    if (!path || controlsBusy) return;
    setError(null);
    setBusy('preview');
    if (previewAttempt.current?.path !== path) {
      previewAttempt.current = { path, key: commandKey() };
    }
    try {
      const result = await api.previewLocalSkill(path, { commandKey: previewAttempt.current.key });
      setPreview(result);
    } catch (caught) {
      if (caught?.code === 'proposal_expired') previewAttempt.current = null;
      setError(caught);
    } finally {
      setBusy('');
    }
  };

  const install = async () => {
    if (!preview?.proposal_id || controlsBusy) return;
    setBusy('install');
    setError(null);
    try {
      const result = await api.installLocalSkill(preview.proposal_id);
      setPreview(result);
      // Installation succeeded even if the follow-up library read fails.
      reload();
    } catch (caught) {
      if (caught?.code === 'proposal_expired') {
        previewAttempt.current = null;
        setPreview(null);
      }
      setError(caught);
    } finally {
      setBusy('');
    }
  };

  const summary = fileSummary(preview?.manifest);

  return (
    <TeamDialogFrame className="team-dialog skill-library" onClose={onClose}
      title={t('team.skills.title')} eyebrow={t('team.skills.eyebrow')} description={t('team.skills.description')}
      closeLabel={t('team.skills.close')} closeDisabled={mutating} dismissLocked={mutating}>
      <div className="skill-library__body">
        {error ? <ProductError error={error} t={t} /> : null}

        <form className="skill-library__import" onSubmit={submitPreview}>
          <div>
            <h3>{t('team.skills.importTitle')}</h3>
            <p>{t('team.skills.importDescription')}</p>
          </div>
          <label>
            <span>{t('team.skills.path')}</span>
            <input
              value={sourcePath}
              onChange={(event) => {
                setSourcePath(event.target.value);
                setPreview(null);
                if (previewAttempt.current?.path !== event.target.value.trim()) previewAttempt.current = null;
              }}
              placeholder={t('team.skills.pathPlaceholder')}
              disabled={controlsBusy}
              autoComplete="off"
            />
          </label>
          <Button type="submit" disabled={!sourcePath.trim() || controlsBusy} busy={busy === 'preview'}>
            {t('team.skills.preview')}
          </Button>
        </form>

        {preview ? (
          <section className="skill-library__preview" aria-label={t('team.skills.previewTitle')}>
            <div className="skill-library__preview-header">
              <div>
                <h3>{preview.metadata?.name || t('team.skills.unnamed')}</h3>
                <p>{preview.metadata?.description || ''}</p>
              </div>
              <code>{String(preview.package_digest || '').slice(0, 19)}…</code>
            </div>
            <dl>
              <div><dt>{t('team.skills.source')}</dt><dd>{preview.source?.label || preview.source?.kind}</dd></div>
              <div><dt>{t('team.skills.files')}</dt><dd>{summary.count}</dd></div>
              <div><dt>{t('team.skills.size')}</dt><dd>{summary.bytes} B</dd></div>
              {preview.metadata?.license ? <div><dt>{t('team.skills.license')}</dt><dd>{String(preview.metadata.license)}</dd></div> : null}
              {preview.metadata?.author ? <div><dt>{t('team.skills.author')}</dt><dd>{String(preview.metadata.author)}</dd></div> : null}
            </dl>
            <div className="skill-library__files">
              <strong>{t('team.skills.fileList')}</strong>
              <ul>
                {(preview.manifest?.files || []).map((item) => (
                  <li key={item.path}><code>{item.path}</code><span>{Number(item.size || 0)} B</span></li>
                ))}
              </ul>
            </div>
            {preview.diagnostics?.length ? (
              <ul className="skill-library__diagnostics">
                {preview.diagnostics.map((item, index) => <li key={`${item.code}-${index}`}>{item.message}</li>)}
              </ul>
            ) : null}
            {preview.status === 'installed' ? (
              <p className="skill-library__installed" role="status">{t('team.skills.installedNotBound')}</p>
            ) : (
              <Button onClick={install} disabled={controlsBusy} busy={busy === 'install'}>{t('team.skills.install')}</Button>
            )}
          </section>
        ) : null}

        <section className="skill-library__list" aria-labelledby="skill-library-installed">
          <div className="skill-library__list-heading">
            <div>
              <h3 id="skill-library-installed">{t('team.skills.installedTitle')}</h3>
              <p>{t('team.skills.installedDescription')}</p>
            </div>
            <button className="team-icon-button" type="button" disabled={controlsBusy} onClick={reload} aria-label={t('team.skills.refresh')}>
              <RefreshCw aria-hidden="true" size={15} />
            </button>
          </div>
          {libraryLoading ? <p role="status">{t('product.states.loading')}</p> : null}
          {!libraryReady && hasSnapshot ? <p role="status">{t('team.skills.libraryStale')}</p> : null}
          {libraryError ? <ProductError error={libraryError} onRetry={!controlsBusy ? reload : undefined} t={t} /> : null}
          {libraryReady && !skills.length ? <p className="skill-library__empty">{t('team.skills.empty')}</p> : null}
          <ul>
            {skills.map((skill) => {
              const version = skill.versions?.at(-1);
              return (
                <li key={skill.skill_id}>
                  <span className="skill-library__icon"><PackageOpen aria-hidden="true" size={16} /></span>
                  <div>
                    <strong>{skill.name}</strong>
                    <p>{version?.metadata?.description || ''}</p>
                    <small>{skill.source?.label || skill.source?.kind} · {skill.versions?.length || 0} {t('team.skills.versions')}</small>
                    {version?.version_id ? <code className="skill-library__version">{version.version_id}</code> : null}
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      </div>

      <footer className="team-dialog__footer">
        <Button variant="secondary" disabled={mutating} onClick={onClose}>{t('team.skills.close')}</Button>
      </footer>
    </TeamDialogFrame>
  );
}
