/**
 * [INPUT]: 接收项目对话、待办和现有任务操作。
 * [OUTPUT]: 提供项目对话界面，最新提问可通过原消息入口提交选择。
 * [POS]: 在工作台主栏呈现当前对话范围、消息和输入框。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { focusWorkContext } from './currentWorkContext.js';
import { useRef } from 'react';
import { readingChangeSummary, readingCopy, readingScope } from './conversationReading';
import useConversationReading from './useConversationReading';
import { timelineCopy } from './timelineCopy';
import { ChevronRight, Settings } from 'lucide-react';
import ProductError from '../../../components/ui/ProductError';
import StatusBadge from '../../../components/ui/StatusBadge';
import { useManagerProfile } from '../../workspace/managerProfile';
import { TimelineItem } from './ConversationTimeline';
import { ProjectPreparationAttention } from './TaskAttention';
import AssistantControls from './AssistantControls';
import AssistantPendingReply from './AssistantPendingReply';
import ConversationComposer from './ConversationComposer';
import TaskDraftControls from './TaskDraftControls';
import ProjectIterationSuggestion from './ProjectIterationSuggestion';
import ProjectContinuationControls from './ProjectContinuationControls';
import ProjectQuestionBoard from './ProjectQuestionBoard';

function ConversationReadingFrame({ scope, timeline, attentionKey, deliveryKey, assistantFocusKey, visible, language, hasPendingItems, hasPendingAttention, t, children }) {
  const conversationRef = useRef(null);
  const reading = useConversationReading({ scope, conversationRef, timeline, attentionKey, deliveryKey, assistantFocusKey, visible });
  const copy = readingCopy(language);
  const sourceDescription = item => {
    const text = String(timelineCopy(item, t) || '').replace(/\s+/g, ' ').trim();
    return text.length > 140 ? `${text.slice(0, 139)}…` : text;
  };
  const viewPendingItems = () => {
    if (hasPendingItems) {
      const root = conversationRef.current?.closest('.product-work-page');
      const continuation = root?.querySelector('.project-continuation-controls[data-needs-input="true"]');
      if (continuation && !hasPendingAttention) focusWorkContext(root, 'continuation');
      else reading.inspect(conversationRef.current?.querySelector('.project-conversation-attention'));
    }
  };
  return <>
      {reading.paused ? <div className="project-conversation-follow" role="region" aria-label={copy.label}>
        <div className="project-conversation-follow__summary">
          <span>{t(hasPendingItems ? 'assistant.project.readingPending' : 'assistant.project.readingHistory')}</span>
          {reading.unread.items.length ? <span className="project-conversation-follow__changes">
            <strong>{copy.unread(reading.unread.items.length)}</strong>
            <span>{readingChangeSummary(reading.unread.items, language)}</span>
          </span> : null}
          {reading.unread.items.length ? <ol className="project-conversation-follow__events">
            {reading.unread.items.slice(0, 3).map(item => <li key={item.id || item.message_id}>
              <button type="button" onClick={() => reading.inspectEvent(item)}>{sourceDescription(item)}</button>
            </li>)}
          </ol> : null}
          {hasPendingItems && reading.attentionKey !== attentionKey ? <span>{copy.changed}</span> : null}
          {reading.stale || reading.unread.unavailable ? <span>{reading.stale ? copy.stale : copy.unavailable}</span> : null}
        </div>
        {reading.unread.items.length ? <button type="button" onClick={reading.readNewUpdates}>{copy.open}</button> : null}
        {hasPendingItems ? <button type="button" onClick={viewPendingItems}>{t('assistant.project.viewPending')}</button> : null}
        <button type="button" onClick={reading.returnToLatest}>{t('assistant.project.returnLatest')}</button>
      </div> : null}
      <div className="team-manager-conversation" onScroll={reading.handleScroll} ref={conversationRef} tabIndex={-1}>
        {children}
      </div>
  </>;
}

export default function ProjectConversation({
  onConfigureRuntime, canManageTasks = false,
  taskManagementOpen = false, onManageTasks,
  assistantState,
  onAssistantAction,
  onAnswerQuestion,
  questionBoard,
  attention, acceptedMessage,
  busy,
  assistantBusy = busy,
  error,
  language,
  mission,
  onConfirmTask,
  onContinuePreparation,
  onStart,
  projectKey,
  sectionProps,
  timeline,
  t,
  suggestions,
  proposedTask,
  iterationBacklog,
  iterationChoice,
  queuedTasks = [],
  iterationSession,
  canPlanIteration = false,
  onQueueTask,
}) {
  const requestStatus = Object.values(assistantState?.assistant_requests || {}).find((request) => request.status === 'running')?.status
    || Object.values(assistantState?.assistant_requests || {}).find((request) => ['failed', 'interrupted'].includes(request.status))?.status;
  const continuationNotice = iterationSession?.project_continuation_notice;
  const responding = ['message', 'retry_message'].includes(assistantBusy) || assistantState?.status === 'running' || requestStatus === 'running';
  const needsAssistantAttention = ['failed', 'interrupted'].includes(requestStatus)
    || ['pending', 'stale', 'failed'].includes(assistantState?.pending_team_decision?.status);
  const needsAttention = needsAssistantAttention || Boolean(continuationNotice?.kind);
  const managerTone = responding ? 'active' : needsAttention ? 'warning' : 'neutral';
  const { profile } = useManagerProfile();
  const managerStatus = t(responding ? 'assistant.project.responding' : needsAttention ? 'assistant.project.needsAttention' : 'assistant.project.available');
  const deliveryKey = (timeline || []).find((item) => item.delivery_status === 'sending')?.id || '';
  const lastTurn = timeline?.findLast(item => item.actor === 'user'
    ? !['sending', 'unconfirmed'].includes(item.delivery_status)
    : ['task_assistant', 'manager', 'assistant'].includes(item.actor)
      && (!item.event || ['conversation_replied', 'intent_clarification_requested'].includes(item.event)));
  const scope = readingScope(projectKey, mission);
  const hasPendingAttention = Boolean(attention
    || needsAssistantAttention || Object.values(assistantState?.assistant_requests || {}).some(request => ['failed', 'interrupted'].includes(request.status))
    || (proposedTask?.needs_clarification && !proposedTask.run_id && proposedTask.status !== 'cancelled'));
  const hasPendingItems = hasPendingAttention || Boolean(continuationNotice?.kind);
  const attentionKey = JSON.stringify([
    hasPendingItems ? [attention?.kind || '', attention?.id || '', attention?.step_id || ''] : [],
    assistantState?.pending_team_decision ? [assistantState.pending_team_decision.id, assistantState.pending_team_decision.status] : [],
    Object.entries(assistantState?.assistant_requests || {}).filter(([, request]) => ['failed', 'interrupted'].includes(request.status))
      .map(([id, request]) => [id, request.status, request.attempt]).sort(),
    proposedTask?.needs_clarification ? [proposedTask.id, proposedTask.revision] : [],
    continuationNotice?.kind ? continuationNotice.id : '',
  ]);

  return (
    <section className="team-pane team-pane--manager" aria-label={profile.display_name || t('work.manager.name')} {...sectionProps}>
      <header className="project-conversation-toolbar">
        <div className="project-conversation-scope">
          <h2><bdi>{profile.display_name || t('assistant.project.projectContext')}</bdi></h2>
          {profile.username ? <bdi>@{profile.username}</bdi> : null}
        </div>
        <div className="project-conversation-toolbar__actions">
          <StatusBadge tone={managerTone}>{managerStatus}</StatusBadge>
          {canManageTasks ? <button type="button" aria-expanded={taskManagementOpen} aria-controls="project-task-navigation" onClick={event => {
            onManageTasks?.();
            focusWorkContext(event.currentTarget.closest('.product-work-page'), onManageTasks ? 'tasks' : 'execution');
          }}>{t('work.manager.manageTasks')}</button> : null}
          {onConfigureRuntime ? <button type="button" className="project-assistant-settings"
            aria-label={t('assistant.configure')} title={t('assistant.configure')} onClick={onConfigureRuntime}>
            <Settings size={18} aria-hidden="true" />
          </button> : null}
        </div>
      </header>
      <ProjectQuestionBoard board={questionBoard ?? iterationSession?.question_board}
        onAnswerQuestion={onAnswerQuestion} t={t} />
      <ConversationReadingFrame key={scope} scope={scope} timeline={timeline || []} attentionKey={attentionKey}
        deliveryKey={deliveryKey} assistantFocusKey={`${assistantState?.pending_team_decision?.id || ''}:${requestStatus || ''}`}
        visible={!sectionProps?.hidden} language={language} hasPendingItems={hasPendingItems}
        hasPendingAttention={hasPendingAttention} t={t}>
        <>
            {(iterationBacklog?.schema_version === 'project_iteration_backlog.v1'
              || iterationSession?.project_continuation || Object.keys(iterationSession?.project_task_batches || {}).length > 0) ? (
              <details className="project-conversation-planning">
                <summary><ChevronRight size={14} aria-hidden="true" /><strong>{t('work.projectPlanning.title')}</strong><span>{t('work.projectPlanning.description')}</span></summary>
                <ProjectIterationSuggestion snapshot={iterationBacklog} choice={iterationChoice}
                  queuedTasks={queuedTasks} onPlan={onAssistantAction} onQueue={onAssistantAction} onInspect={onStart}
                  disabled={!canPlanIteration || Boolean(busy) || Boolean(assistantBusy)} language={language} />
                <ProjectContinuationControls key={iterationSession?.project_continuation?.id || 'new'}
                  snapshot={iterationBacklog} session={iterationSession} projectKey={projectKey}
                  onAction={onAssistantAction} canStart={canPlanIteration} disabled={Boolean(busy) || Boolean(assistantBusy)} language={language} />
              </details>
            ) : null}
            {error && !(error.code === 'manager_execution_failed' && requestStatus) ? <ProductError error={error} t={t} /> : null}
            {!timeline?.length && !hasPendingItems && !responding && !error ? <div className="project-conversation-welcome">
              <h3>{t('work.conversationWelcome.title')}</h3>
              <p>{t('work.conversationWelcome.description')}</p>
            </div> : null}
            <ol className="team-manager-timeline" aria-label={t('assistant.project.history')}>
              {(timeline || []).map((item) => <TimelineItem item={item} key={item.id || item.message_id} language={language} t={t}
                onReplyChoices={item === lastTurn && item.actor !== 'user' && !mission?.read_only ? onStart : undefined}
                managerName={profile.display_name}
                replyBusy={assistantBusy}
                continuationNoticeId={continuationNotice?.kind ? continuationNotice.id : undefined} />)}
              {Object.entries(assistantState?.assistant_requests || {}).filter(([, request]) => request.status === 'running').map(([id, request]) => (
                <AssistantPendingReply key={`${id}:${request.attempt}`} request={request} t={t} managerName={profile.display_name}
                  onStop={onAssistantAction && ['model', 'applying'].includes(request.phase)
                    ? () => onAssistantAction({ action: 'stop_manager_request', message_id: id, expected_attempt: request.attempt }) : undefined} />
              ))}
            </ol>
            <div className="project-conversation-attention" tabIndex={-1} role="region" aria-label={t('assistant.project.viewPending')}>
            <AssistantControls
              showRuntime={false}
              runtime={assistantState?.runtime}
              requests={assistantState?.assistant_requests}
              pending={assistantState?.pending_team_decision}
              busy={assistantBusy}
              readOnly={false}
              onAction={onAssistantAction}
              projectKey={projectKey}
              t={t}
            />
            <TaskDraftControls
              key={`${proposedTask?.id}:${proposedTask?.revision}`}
              draft={proposedTask}
              busy={busy || assistantBusy || Object.values(assistantState?.assistant_requests || {}).some((request) => request.status === 'running')}
              resumeReady={attention?.kind === 'task_start_resume'}
              readOnly={mission?.read_only}
              onAction={onAssistantAction}
              onConfirm={onConfirmTask}
              t={t}
            />
            {attention?.kind === 'project_preparation' ? (
              <ProjectPreparationAttention
                attention={attention}
                busy={busy}
                key={attention.id}
                onContinue={onContinuePreparation}
                t={t}
              />
            ) : null}
            </div>
        </>
      </ConversationReadingFrame>
      {!mission?.read_only || onStart ? (
        <footer className="team-manager-dock">
          <ConversationComposer
            projectKey={projectKey}
            acceptedMessage={acceptedMessage}
            awaitingReply={Object.values(assistantState?.assistant_requests || {}).some(request => request.status === 'running')}
            key={projectKey}
            draftKey={JSON.stringify([projectKey, 'project-conversation'])}
            busy={Boolean(assistantBusy)}
            onStart={onStart}
            onQueueTask={onQueueTask}
            suggestions={suggestions}
            t={t}
          />
        </footer>
      ) : null}
    </section>
  );
}
