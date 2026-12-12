/**
 * [INPUT]: 接收对话记录、系统事件和来源证据。
 * [OUTPUT]: 提供消息行、可回答的选择题、历史扫描覆盖和系统事件凭据。
 * [POS]: 区分助手回复、用户消息和系统事件。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import {
  AlertTriangle,
  Bot,
  ChevronDown,
  GitPullRequest,
  Layers,
} from 'lucide-react';
import { timelineReadingId } from './conversationReading';
import MarkdownView from '../../../components/ui/MarkdownView';
import { timelineCopy } from './timelineCopy';
import { deliveryLabel } from './conversationFeedback';
import { focusWorkContext } from './currentWorkContext';
import { AttachmentList } from './ConversationAttachments';
import ConversationChoiceForm from './ConversationChoiceForm';

// Persisted conversations can still contain historical Worker and PR events.
const SYSTEM_TIMELINE_EVENTS = new Set([
  'deliverable_ready',
  'verification_updated',
  'review_updated',
  'work_progressed',
  'work_dispatched',
  'progress',
  'mission_organized',
  'work_blocked',
  'attention_required',
  'work_retry_converged',
  'work_retry_blocked',
  'work_retry_ambiguous',
  'team_decision_failed',
  'project_continuation_authorized',
  'project_continuation_batch_started',
]);

function getSystemEventMeta(event, kind) {
  switch (event) {
    case 'project_continuation_authorized':
    case 'project_continuation_batch_started':
    case 'project_continuation_environment_changed':
    case 'project_continuation_environment_unavailable':
      return { Icon: Layers, tone: 'info' };
    case 'deliverable_ready':
    case 'implementation_completed':
      return { Icon: GitPullRequest, tone: 'success' };
    case 'work_blocked':
    case 'work_retry_blocked':
    case 'work_retry_ambiguous':
    case 'attention_required':
    case 'team_decision_failed':
      return { Icon: AlertTriangle, tone: 'warning' };
    default:
      if (kind === 'outcome') return { Icon: GitPullRequest, tone: 'success' };
      if (kind === 'attention') return { Icon: AlertTriangle, tone: 'warning' };
      return { Icon: Layers, tone: 'neutral' };
  }
}

function extractSystemDetails(item, copy) {
  const details = item.details || {};
  const entries = [];
  if (details.phase) entries.push({ label: 'Phase', value: String(details.phase) });
  if (details.transition) entries.push({ label: 'Transition', value: String(details.transition) });
  if (details.pr_number) entries.push({ label: 'PR', value: `#${details.pr_number}` });
  if (details.decision) entries.push({ label: 'Decision', value: String(details.decision) });
  if (details.gate) entries.push({ label: 'Gate', value: String(details.gate) });
  if (details.ci_state) entries.push({ label: 'CI', value: String(details.ci_state) });
  if (details.artifact) entries.push({ label: 'Artifact', value: String(details.artifact) });
  if (Array.isArray(details.task_ids) && details.task_ids.length > 0) {
    entries.push({ label: 'Tasks', value: details.task_ids.join(', ') });
  }
  if (Array.isArray(item.refs) && item.refs.length > 0) {
    entries.push({ label: 'Refs', value: item.refs.join(', ') });
  }
  if (details.attempt_count) entries.push({ label: 'Attempts', value: String(details.attempt_count) });
  if (details.retry_count) entries.push({ label: 'Retries', value: String(details.retry_count) });
  if (details.max_batches != null) entries.push({ label: 'Max Batches', value: String(details.max_batches) });
  if (details.max_manager_calls != null) entries.push({ label: 'Max Calls', value: String(details.max_manager_calls) });
  const extraContent = (item.content && item.content.trim() && item.content.trim() !== String(copy || '').trim())
    ? item.content : null;
  return { entries, extraContent, hasDetails: entries.length > 0 || Boolean(extraContent) };
}

function SystemTimelineItem({ item, copy, metadata }) {
  const meta = getSystemEventMeta(item.event, item.kind);
  const Icon = meta.Icon;
  const { entries, extraContent, hasDetails } = extractSystemDetails(item, copy);

  const chipContent = (
    <div className="team-manager-system-chip" data-tone={meta.tone}>
      <span className="team-manager-system-chip__icon" aria-hidden="true">
        <Icon size={12} strokeWidth={2.2} />
      </span>
      <span className="team-manager-system-chip__text" title={copy}>{copy}</span>
      {item.details?.pr_number ? (
        <span className="team-system-tag">#{item.details.pr_number}</span>
      ) : null}
      {metadata}
      {hasDetails ? (
        <span className="team-system-card__toggle" aria-hidden="true">
          <ChevronDown size={12} strokeWidth={2.2} />
        </span>
      ) : null}
    </div>
  );

  if (!hasDetails) {
    return (
      <li data-reading-id={timelineReadingId(item)} tabIndex={-1} className="team-manager-event team-manager-event--system" data-actor={item.actor} data-kind={item.kind} data-system="true">
        {chipContent}
      </li>
    );
  }

  return (
    <li data-reading-id={timelineReadingId(item)} tabIndex={-1} className="team-manager-event team-manager-event--system team-manager-event--has-details" data-actor={item.actor} data-kind={item.kind} data-system="true">
      <details className="team-system-card">
        <summary className="team-system-card__summary">
          {chipContent}
        </summary>
        <div className="team-system-card__body">
          {copy ? (
            <p className="team-system-card__summary-text">{copy}</p>
          ) : null}
          {entries.length > 0 ? (
            <dl className="team-system-card__params">
              {entries.map(({ label, value }) => (
                <div key={label} className="team-system-card__param">
                  <dt>{label}</dt>
                  <dd title={value}>{value}</dd>
                </div>
              ))}
            </dl>
          ) : null}
          {extraContent ? (
            <pre className="team-system-card__output">{extraContent}</pre>
          ) : null}
        </div>
      </details>
    </li>
  );
}

export function TimelineItem({ item, language, t, continuationNoticeId, onReplyChoices, replyBusy, managerName }) {
  const itemTimestamp = item.timestamp || item.created_at || '';
  const timestamp = Date.parse(itemTimestamp);
  const formatted = Number.isFinite(timestamp)
    ? new Intl.DateTimeFormat(language, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(timestamp))
    : '';
  const timeOnly = Number.isFinite(timestamp)
    ? new Intl.DateTimeFormat(language, { hour: '2-digit', minute: '2-digit' }).format(new Date(timestamp))
    : '';
  const actorLabel = item.actor === 'user' ? t('work.manager.you') : (managerName || t('work.manager.name'));
  const copy = timelineCopy(item, t);
  const isContinuationHandoff = item.event === 'project_continuation_handoff' && item.details?.phase;
  const isHistoricalInventory = ['project_understanding_ready', 'project_understanding_incomplete'].includes(item.event);
  const inventory = item.details?.inventory_scan;
  const isSystem = item.actor === 'system' || (item.actor !== 'user' && SYSTEM_TIMELINE_EVENTS.has(item.event));
  const metadata = formatted ? (
    <div className="conversation-message-metadata">
      <time className="conversation-message-time" dateTime={itemTimestamp} title={`${actorLabel} · ${formatted}`}>{timeOnly || formatted}</time>
    </div>
  ) : null;
  const hasDoubleContent = Boolean(item.content && copy && !isContinuationHandoff && copy !== item.content);

  if (isSystem) {
    return (
      <SystemTimelineItem
        item={item}
        copy={copy}
        metadata={metadata}
      />
    );
  }

  const renderChoices = onReplyChoices && ((questions, key) => (
    <ConversationChoiceForm key={key} questions={questions} onReply={onReplyChoices} busy={replyBusy} language={language} t={t} />
  ));

  return (
    <li data-reading-id={timelineReadingId(item)} tabIndex={-1} className="team-manager-event" data-actor={item.actor} data-kind={item.kind} data-delivery={item.delivery_status}>
      <div className="team-manager-event__bubble">
        {item.actor === 'user' ? <strong className="sr-only">{actorLabel}</strong> : (
          <div className="conversation-author"><Bot size={14} aria-hidden="true" /><strong><bdi>{actorLabel}</bdi></strong></div>
        )}
        <AttachmentList files={item.attachments} t={t} />
        {hasDoubleContent ? (
          <div className="team-manager-event__note">{copy}</div>
        ) : (
          <MarkdownView content={copy} interactive language={language} renderChoices={renderChoices} />
        )}
        {hasDoubleContent ? (
          <MarkdownView content={item.content} interactive language={language} renderChoices={renderChoices} />
        ) : null}
        {isHistoricalInventory ? <p>{t('assistant.understanding.scope')}</p> : null}
        {isHistoricalInventory && typeof inventory?.complete === 'boolean' ? <p>{t(
          `assistant.understanding.coverage.${inventory.complete ? 'complete' : 'incomplete'}`,
          { files: inventory.files_seen ?? 0, directories: inventory.directories_seen ?? 0, omitted: inventory.snapshot_omitted_files ?? 0 },
        )}</p> : null}
        {isContinuationHandoff && continuationNoticeId && item.details?.id === continuationNoticeId ? <button type="button"
          onClick={event => focusWorkContext(event.currentTarget.closest('.product-work-page'), 'continuation', {
            matches: node => node.dataset.noticeId === continuationNoticeId,
          })}>{t('work.manager.continuation.open')}</button> : null}
        <div className="team-manager-event__meta">
          {item.delivery_status ? <span role="status">{deliveryLabel(language, item.delivery_status)}</span> : null}
          {metadata}
        </div>
      </div>
    </li>
  );
}
