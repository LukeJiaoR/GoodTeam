import { useState } from 'react';
import { Pencil, Play, Plus, Replace, Save, X } from 'lucide-react';
import Button from '../../../components/ui/Button';
import './assistantControls.css';
import TaskDelegationSummary from './TaskDelegationSummary';

function PendingChange({ change, busy, resolve, t }) {
  if (!change) return null;
  return <div className="assistant-draft-change">
    <strong>{t(change.kind === 'withdraw' ? 'assistant.withdrawRequested' : 'assistant.changeRequested')}</strong>
    <blockquote>{change.text}</blockquote>
    <div className="assistant-control-actions">
      {change.kind !== 'withdraw' ? <>
        <Button disabled={Boolean(busy)} onClick={() => resolve('append')}><Plus size={14} aria-hidden="true" />{t('assistant.appendTask')}</Button>
        <Button disabled={Boolean(busy)} onClick={() => resolve('replace')}><Replace size={14} aria-hidden="true" />{t('assistant.replaceTask')}</Button>
      </> : null}
      <Button variant="secondary" disabled={Boolean(busy)} onClick={() => resolve('discard')}><X size={14} aria-hidden="true" />{t('assistant.keepDraft')}</Button>
    </div>
  </div>;
}

export default function TaskDraftControls({ draft, busy, resumeReady, readOnly, onAction, onConfirm, language, t }) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(draft?.exact_request || '');
  if (!draft || draft.run_id || draft.status === 'cancelled') return null;
  const identity = { proposal_id: draft.id, expected_revision: draft.revision };
  const retiredSearch = !draft.batch_run_id && draft.web_search != null;
  const resolve = (choice) => onAction?.({ action: 'resolve_draft', ...identity, choice });
  const save = async () => {
    const result = await onAction?.({ action: 'edit_task', ...identity, text, message_id: globalThis.crypto.randomUUID() });
    if (result !== false) setEditing(false);
  };
  return <section className="team-task-proposal" data-proposal-id={draft.id} aria-label={t('work.taskAssistant.proposal')}>
    <strong>{t('work.taskAssistant.proposal')} <small>{t('assistant.revision')} {draft.revision}</small></strong>
    {editing ? <label className="assistant-draft-editor">{t('assistant.taskDraft')}
      <textarea value={text} rows={5} disabled={Boolean(busy)} onChange={(event) => setText(event.target.value)} />
    </label> : <p className="assistant-draft-text">{draft.exact_request}</p>}
    {draft.project_task_id && <TaskDelegationSummary delegation={draft.assignment?.delegation} labels={{
      purpose: t('assistant.delegationPurpose'), context: t('assistant.delegationContext'), scope: t('assistant.delegationScope'),
    }} />}
    {draft.needs_clarification ? <p role="status">{t('assistant.needsClarification')}</p> : null}
    {!readOnly ? <>
      <PendingChange change={draft.pending_change} busy={busy} resolve={resolve} t={t} />
      <div className="assistant-control-actions">
        {editing ? <>
          <Button disabled={Boolean(busy) || !text.trim()} onClick={save}><Save size={14} aria-hidden="true" />{t('assistant.saveDraft')}</Button>
          <Button variant="secondary" disabled={Boolean(busy)} onClick={() => setEditing(false)}><X size={14} aria-hidden="true" />{t('assistant.cancelEdit')}</Button>
        </> : <>
          {retiredSearch ? <Button disabled={Boolean(busy || draft.pending_change)} onClick={() => onAction?.({
            action: 'configure_queued_search', ...identity, confirmed: true, web_search: null,
          })}>{String(language).startsWith('zh') ? '移除已停用的网页搜索' : 'Remove retired Web Search'}</Button> :
          <Button busy={busy === 'task-confirm'} disabled={Boolean(busy || (draft.confirmed && !resumeReady) || draft.pending_change || draft.needs_clarification)} onClick={() => onConfirm?.(draft.id, draft.revision)}>
            <Play size={14} aria-hidden="true" />{t(resumeReady ? 'assistant.resumeTask' : draft.confirmed ? 'work.taskAssistant.preparing' : 'work.taskAssistant.startTask')}
          </Button>}
          {!draft.confirmed ? <>
            <Button variant="secondary" disabled={Boolean(busy)} onClick={() => { setText(draft.exact_request); setEditing(true); }}><Pencil size={14} aria-hidden="true" />{t('assistant.editTask')}</Button>
            <Button variant="secondary" disabled={Boolean(busy)} onClick={() => resolve('withdraw')}><X size={14} aria-hidden="true" />{t('assistant.withdrawDraft')}</Button>
          </> : null}
        </>}
      </div>
    </> : null}
  </section>;
}
