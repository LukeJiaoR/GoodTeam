import { useId } from 'react';
import Button from '../../components/ui/Button';
import { translate } from '../../i18n';
import { projectErrorMessage } from './projectPresentation';

const liveStages = new Set(['starting', 'cloning', 'verifying']);
const retryableErrors = new Set(['clone_auth_required', 'clone_failed', 'clone_timeout', 'clone_cancelled', 'clone_interrupted']);
const gitPhases = {
  'Receiving objects': 'receiving',
  'Resolving deltas': 'resolving',
  'Updating files': 'checkout',
  'Checking out files': 'checkout',
};

export default function GitCloneStatus({ receipt, language, onStop, onRetry, busy = false }) {
  const stageId = useId();
  if (!receipt) return null;
  const t = (key) => translate(language, key);
  const live = liveStages.has(receipt.status);
  const stopping = live && receipt.stop_requested;
  const stage = stopping ? 'stopping' : receipt.status;
  const phase = gitPhases[receipt.progress?.phase];
  const percent = receipt.progress?.percent;
  const measured = phase && Number.isInteger(percent) && percent >= 0 && percent <= 100;
  const facts = [
    ['source', receipt.source], ['destination', receipt.root],
    ['branch', receipt.branch], ['commit', receipt.revision],
  ];

  return (
    <section className="projects-clone-status" aria-labelledby={stageId}>
      <strong id={stageId} role="status">{t('projects.clone.' + stage)}</strong>
      {receipt.status === 'cloning' && !stopping && (
        <div>
          {measured && <span>{t('projects.clone.' + phase)} · {percent}%</span>}
          <progress max={100} value={measured ? percent : undefined}
            aria-label={t('projects.clone.' + (phase || 'cloning'))} />
        </div>
      )}
      <dl>
        {facts.filter(([, value]) => value).map(([key, value]) => (
          <div key={key}>
            <dt>{t('projects.clone.' + key)}</dt>
            <dd><code dir="auto">{value}</code></dd>
          </div>
        ))}
      </dl>
      {receipt.error && receipt.status !== 'cancelled' && (
        <p>{projectErrorMessage(receipt.error, t)}</p>
      )}
      {live && onStop && (
        <Button variant="secondary" disabled={stopping || busy} onClick={() => onStop(receipt.request_id)}>
          {t('projects.clone.stop')}
        </Button>
      )}
      {!live && onRetry && retryableErrors.has(receipt.error) && (
        <Button variant="secondary" busy={busy} onClick={() => onRetry(receipt.request_id)}>
          {t('projects.clone.retry')}
        </Button>
      )}
    </section>
  );
}
