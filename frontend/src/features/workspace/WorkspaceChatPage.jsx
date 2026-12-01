import { ArrowRight, FolderPlus, MessageCircle, Settings2 } from 'lucide-react';
import { useMemo, useState } from 'react';
import { Link, useNavigate, useOutletContext } from 'react-router-dom';
import Button from '../../components/ui/Button';
import InlineNotice from '../../components/ui/InlineNotice';
import ProductError from '../../components/ui/ProductError';
import { useDirectoryPicker } from '../../hooks/useDirectoryPicker';
import { notifyProjectsChanged } from '../projects/useProjectsSnapshot';
import { routes } from '../../lib/routing/routes';
import useWorkspaceConversation from './useWorkspaceConversation';
import { uploadWorkspaceAttachment, workspaceAttachmentUrl } from './workspaceApi';
import { AttachmentList, AttachmentPicker } from '../runs/workspace/ConversationAttachments';
import { useConversationAttachments } from '../runs/workspace/useConversationAttachments';
import { shouldSubmitConversationOnEnter } from '../runs/workspace/conversationFeedback';
import './workspaceEntry.css';

function messageTime(item) {
  if (!item?.created_at) return '';
  const value = new Date(item.created_at);
  return Number.isNaN(value.getTime()) ? '' : value.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function EmptyProjectDialog({ action, messages, defaultParent, busy, onClose, onCreate, t }) {
  const [name, setName] = useState(action?.display_name || '');
  const [parent, setParent] = useState(defaultParent || '');
  const [error, setError] = useState(null);
  const picker = useDirectoryPicker(setParent, setError);
  const [sourceMessageIds, setSourceMessageIds] = useState(action?.source_message_ids || []);
  const currentRequest = messages.at(-1);
  const canStart = Boolean(currentRequest && sourceMessageIds.includes(currentRequest.message_id));
  const [startRequested, setStartRequested] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    if (!name.trim() || !parent.trim()) return;
    setError(null);
    try {
      await onCreate({ name: name.trim(), parent: parent.trim(), displayName: name.trim(),
        sourceMessageIds: messages.filter(message => sourceMessageIds.includes(message.message_id)).map(message => message.message_id),
        startMessageId: canStart && startRequested ? currentRequest.message_id : '' });
    } catch (caught) {
      setError(caught);
    }
  };

  return (
    <div className="workspace-entry-dialog-backdrop" role="presentation">
      <section className="workspace-entry-dialog" role="dialog" aria-modal="true"
        aria-labelledby="workspace-entry-dialog-title" aria-describedby="workspace-entry-dialog-description">
        <header className="workspace-entry-dialog__header">
          <div>
            <p className="workspace-entry-eyebrow">{t('workspaceEntry.dialog.eyebrow')}</p>
            <h2 id="workspace-entry-dialog-title">{t('workspaceEntry.dialog.title')}</h2>
            <p id="workspace-entry-dialog-description">{t('workspaceEntry.dialog.description')}</p>
          </div>
          <button type="button" className="workspace-entry-dialog__close" onClick={onClose} disabled={busy}>
            {t('workspaceEntry.dialog.close')}
          </button>
        </header>
        <form className="workspace-entry-dialog__form" onSubmit={submit}>
          <div className="workspace-entry-field">
            <label htmlFor="workspace-project-name">{t('workspaceEntry.dialog.name')}</label>
            <input id="workspace-project-name" name="project_name" value={name} required maxLength={120}
              onChange={event => setName(event.target.value)} aria-describedby="workspace-project-name-help" />
            <p id="workspace-project-name-help">{t('workspaceEntry.dialog.nameHelp')}</p>
          </div>
          <div className="workspace-entry-field">
            <label htmlFor="workspace-project-parent">{t('workspaceEntry.dialog.parent')}</label>
            <div className="workspace-entry-path-row">
              <input id="workspace-project-parent" name="project_parent" value={parent} required
                onChange={event => setParent(event.target.value)} aria-describedby="workspace-project-parent-help" />
              <Button type="button" variant="secondary" onClick={() => picker.chooseLocalPath({
                mode: 'directory', initialPath: parent, onSelected: setParent,
              })}>{t('workspaceEntry.dialog.browse')}</Button>
            </div>
            <p id="workspace-project-parent-help">{t('workspaceEntry.dialog.parentHelp')}</p>
          </div>
          {messages.length ? <fieldset>
            <legend>{t('workspaceEntry.dialog.sources')}</legend>
            {messages.map(message => (
              <label key={message.message_id}>
                <input type="checkbox" checked={sourceMessageIds.includes(message.message_id)}
                  onChange={event => setSourceMessageIds(ids => event.target.checked
                    ? [...ids, message.message_id] : ids.filter(id => id !== message.message_id))} />
                {message.content}
              </label>
            ))}
          </fieldset> : null}
          {canStart ? <label>
            <input type="checkbox" checked={startRequested} onChange={event => setStartRequested(event.target.checked)} />
            {t('workspaceEntry.dialog.startRequest')}
          </label> : null}
          {error ? <ProductError error={error} t={t} /> : null}
          <footer className="workspace-entry-dialog__footer">
            <Button type="button" variant="secondary" onClick={onClose} disabled={busy}>{t('workspaceEntry.dialog.cancel')}</Button>
            <Button type="submit" busy={busy} disabled={!name.trim() || !parent.trim()}>
              <FolderPlus size={16} aria-hidden="true" />{t(canStart && startRequested ? 'workspaceEntry.dialog.createAndStart' : 'workspaceEntry.dialog.create')}
            </Button>
          </footer>
        </form>
      </section>
      {picker.directoryPickerModal}
    </div>
  );
}

function WorkspaceMessage({ item, t }) {
  const user = item.actor === 'user';
  return (
    <article className={`workspace-entry-message${user ? ' workspace-entry-message--user' : ''}`}>
      <div className="workspace-entry-message__meta">
        <span>{user ? t('workspaceEntry.user') : t('workspaceEntry.bot')}</span>
        <time dateTime={item.created_at}>{messageTime(item)}</time>
      </div>
      <p>{item.content}</p>
      <AttachmentList files={item.attachments} t={t} />
    </article>
  );
}

export default function WorkspaceChatPage() {
  const { t, language } = useOutletContext();
  const navigate = useNavigate();
  const { data, error, status, busy, pendingText, send, createEmptyProject, refresh } = useWorkspaceConversation();
  const [draft, setDraft] = useState(pendingText);
  const attachments = useConversationAttachments({ projectKey: 'workspace', draftKey: 'workspace-entry', t,
    uploadAttachment: uploadWorkspaceAttachment, fileUrl: workspaceAttachmentUrl });
  const [dialogAction, setDialogAction] = useState(null);
  const timeline = useMemo(() => data?.timeline || [], [data?.timeline]);
  const userMessages = timeline.filter(item => item.actor === 'user'
    && (!data?.available_source_message_ids || data.available_source_message_ids.includes(item.message_id)));
  const available = new Set(userMessages.map(item => item.message_id));
  const proposal = [...timeline].reverse().find(item => item.actor === 'assistant')?.details?.entry_action;
  const action = proposal?.source_message_ids?.length && proposal.source_message_ids.every(id => available.has(id))
    ? proposal : null;
  const runtime = data?.runtime || {};

  const sendDraft = async () => {
    const text = draft.trim();
    if (!text || busy || attachments.pending) return;
    try {
      const result = await send(text, attachments.files.map(file => file.id));
      if (result?.accepted) {
        attachments.clear(attachments.files);
        setDraft('');
      }
    } catch { /* The saved draft remains available for the same request. */ }
  };

  const createProject = async (payload) => {
    const result = await createEmptyProject(payload);
    notifyProjectsChanged();
    const projectKey = result?.project?.project_key;
    if (projectKey) navigate(routes.projectWork(projectKey));
  };

  if (status === 'loading' && !data) {
    return <main id="main-content" className="workspace-entry-page product-page" role="status">{t('workspaceEntry.loading')}</main>;
  }

  return (
    <main id="main-content" className="workspace-entry-page product-page" lang={language}>
      <header className="workspace-entry-header">
        <div>
          <p className="workspace-entry-eyebrow">{t('workspaceEntry.eyebrow')}</p>
          <h1>{t('workspaceEntry.title')}</h1>
          <p>{t('workspaceEntry.description')}</p>
        </div>
        <Link className="workspace-entry-projects-link" to={routes.projects()}>
          {t('workspaceEntry.openProjects')}<ArrowRight size={15} aria-hidden="true" />
        </Link>
      </header>

      <section className="workspace-entry-card" aria-labelledby="workspace-entry-conversation-title">
        <div className="workspace-entry-card__topline">
          <h2 id="workspace-entry-conversation-title"><MessageCircle size={18} aria-hidden="true" />{t('workspaceEntry.conversation')}</h2>
          <span className="workspace-entry-scope">{t('workspaceEntry.scope')}</span>
        </div>
        {!runtime.configured ? (
          <InlineNotice tone="info" title={t('workspaceEntry.connection.title')}
            action={<Link className="workspace-entry-settings-link" to={runtime.agent_settings_url || '/settings?section=agents&return=%2F'}><Settings2 size={14} aria-hidden="true" />{t('workspaceEntry.connection.action')}</Link>}>
            {t('workspaceEntry.connection.description')}
          </InlineNotice>
        ) : null}
        <div className="workspace-entry-timeline" role="log" aria-live="polite" aria-label={t('workspaceEntry.history')}>
          {!timeline.length ? <p className="workspace-entry-empty">{t('workspaceEntry.empty')}</p> : null}
          {timeline.map(item => <WorkspaceMessage key={item.message_id} item={item} t={t} />)}
        </div>
        {error ? <ProductError error={error} onRetry={draft.trim() ? sendDraft : refresh} t={t} /> : null}
        {action ? (
          <div className="workspace-entry-action">
            <div>
              <strong>{t('workspaceEntry.action.title')}</strong>
              <p>{t('workspaceEntry.action.description', { count: action.source_message_ids?.length || userMessages.length })}</p>
            </div>
            <Button type="button" onClick={() => setDialogAction(action)} disabled={Boolean(busy)}>
              <FolderPlus size={16} aria-hidden="true" />{t('workspaceEntry.action.create')}
            </Button>
          </div>
        ) : null}
        {!action ? (
          <div className="workspace-entry-shortcut">
            <Button type="button" variant="secondary" onClick={() => setDialogAction({
              kind: 'create_empty_project', display_name: '', source_message_ids: userMessages.map(item => item.message_id),
            })} disabled={Boolean(busy)}>
              <FolderPlus size={16} aria-hidden="true" />{t('workspaceEntry.shortcut')}
            </Button>
          </div>
        ) : null}
        <form className="workspace-entry-composer" onSubmit={event => { event.preventDefault(); void sendDraft(); }}>
          <label htmlFor="workspace-entry-message">{t('workspaceEntry.messageLabel')}</label>
          <textarea id="workspace-entry-message" name="workspace_message" rows="3" value={draft}
            placeholder={t('workspaceEntry.placeholder')} required disabled={Boolean(busy)}
            onChange={event => setDraft(event.target.value)}
            onKeyDown={event => {
              if (!shouldSubmitConversationOnEnter(event)) return;
              event.preventDefault();
              event.currentTarget.form?.requestSubmit();
            }} />
          <AttachmentList files={attachments.files} onRemove={attachments.remove} onRetry={attachments.retry}
            disabled={Boolean(busy)} t={t} />
          {attachments.error ? <p role="alert">{attachments.error}</p> : null}
          <div className="workspace-entry-composer__footer">
            <AttachmentPicker onAdd={attachments.add} disabled={Boolean(busy)} t={t} />
            <span>{t('workspaceEntry.keyboardHint')}</span>
            <Button type="submit" busy={busy === 'message'} disabled={!draft.trim() || Boolean(busy) || attachments.pending}>{t('workspaceEntry.send')}</Button>
          </div>
        </form>
      </section>

      {dialogAction ? <EmptyProjectDialog action={dialogAction} messages={userMessages} defaultParent={data?.default_parent} busy={busy === 'create_project'}
        onClose={() => setDialogAction(null)} onCreate={createProject} t={t} /> : null}
    </main>
  );
}
