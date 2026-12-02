import { ArrowRight, FolderPlus, MessageCircle, Settings2 } from 'lucide-react';
import { useMemo, useState } from 'react';
import { Link, useNavigate, useOutletContext } from 'react-router-dom';
import Button from '../../components/ui/Button';
import InlineNotice from '../../components/ui/InlineNotice';
import ProductError from '../../components/ui/ProductError';
import { useDirectoryPicker } from '../../hooks/useDirectoryPicker';
import GitCloneStatus from '../projects/GitCloneStatus';
import useProjectsSnapshot, { notifyProjectsChanged } from '../projects/useProjectsSnapshot';
import { projectApi } from '../projects/projectApi';
import { routes } from '../../lib/routing/routes';
import useWorkspaceConversation from './useWorkspaceConversation';
import { uploadWorkspaceAttachment, workspaceAttachmentUrl } from './workspaceApi';
import { AttachmentList, AttachmentPicker } from '../runs/workspace/ConversationAttachments';
import { useConversationAttachments } from '../runs/workspace/useConversationAttachments';
import { shouldSubmitConversationOnEnter } from '../runs/workspace/conversationFeedback';
import ManagerProfileEditor from './ManagerProfileEditor';
import { useManagerProfile } from './managerProfile';
import './workspaceEntry.css';

function messageTime(item) {
  if (!item?.created_at) return '';
  const value = new Date(item.created_at);
  return Number.isNaN(value.getTime()) ? '' : value.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

const entryActions = [
  ['create_empty_project', 'workspaceEntry.shortcut'],
  ['clone_git_project', 'workspaceEntry.shortcutGit'],
  ['import_local_project', 'workspaceEntry.shortcutLocal'],
  ['open_registered_project', 'workspaceEntry.shortcutOpen'],
];

function ProjectEntryDialog({ action, messages, defaultParent, busy, onClose, onCreate, t }) {
  const kind = action.kind;
  const empty = kind === 'create_empty_project';
  const git = kind === 'clone_git_project';
  const local = kind === 'import_local_project';
  const open = kind === 'open_registered_project';
  const [name, setName] = useState(action?.display_name || '');
  const [parent, setParent] = useState((local ? action.root : defaultParent) || '');
  const [source, setSource] = useState(action.source || '');
  const [branch, setBranch] = useState('');
  const [projectKey, setProjectKey] = useState('');
  const [error, setError] = useState(null);
  const picker = useDirectoryPicker(setParent, setError);
  const { projects, status, error: projectsError, refresh: refreshProjects } = useProjectsSnapshot(projectApi);
  const [sourceMessageIds, setSourceMessageIds] = useState(action?.source_message_ids || []);
  const currentRequest = messages.at(-1);
  const canStart = Boolean(empty && currentRequest && sourceMessageIds.includes(currentRequest.message_id));
  const [startRequested, setStartRequested] = useState(false);

  const submit = async (event) => {
    event.preventDefault();
    setError(null);
    try {
      const selected = messages.filter(message => sourceMessageIds.includes(message.message_id)).map(message => message.message_id);
      if (empty) {
        await onCreate({ name: name.trim(), parent: parent.trim(), displayName: name.trim(), sourceMessageIds: selected,
          startMessageId: canStart && startRequested ? currentRequest.message_id : '' });
      } else {
        const payload = { action: kind, source_message_ids: selected };
        if (git) Object.assign(payload, { source: source.trim(), branch: branch.trim(),
          destination: `${parent.trim().replace(/\/+$/, '')}/${name.trim()}`, display_name: name.trim() });
        if (local) payload.root = parent.trim();
        if (open) payload.project_key = projectKey;
        await onCreate(payload);
      }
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
            <h2 id="workspace-entry-dialog-title">{t(empty ? 'workspaceEntry.dialog.title' : `workspaceEntry.dialog.${kind}.title`)}</h2>
            <p id="workspace-entry-dialog-description">{t(empty ? 'workspaceEntry.dialog.description' : `workspaceEntry.dialog.${kind}.description`)}</p>
          </div>
          <button type="button" className="workspace-entry-dialog__close" onClick={onClose} disabled={busy}>
            {t('workspaceEntry.dialog.close')}
          </button>
        </header>
        <form className="workspace-entry-dialog__form" aria-labelledby="workspace-entry-dialog-title" onSubmit={submit}>
          {git ? <div className="workspace-entry-field">
            <label htmlFor="workspace-git-source">{t('workspaceEntry.dialog.gitSource')}</label>
            <input id="workspace-git-source" name="source" value={source} required spellCheck={false} autoCapitalize="none"
              onChange={event => setSource(event.target.value)} />
          </div> : null}
          {open ? <div className="workspace-entry-field">
            <label htmlFor="workspace-open-project">{t('workspaceEntry.dialog.registeredProject')}</label>
            <select id="workspace-open-project" name="project_key" value={projectKey} required
              onChange={event => setProjectKey(event.target.value)}>
              <option value="">{t('workspaceEntry.dialog.chooseProject')}</option>
              {projects.map(({ project }) => <option key={project.project_key} value={project.project_key}>{project.display_name}</option>)}
            </select>
            {status === 'ready' && !projects.length ? <p>{t('workspaceEntry.dialog.noProjects')}</p> : null}
            {projectsError ? <ProductError error={projectsError} onRetry={refreshProjects} t={t} /> : null}
          </div> : null}
          {empty || git ? <div className="workspace-entry-field">
            <label htmlFor="workspace-project-name">{t('workspaceEntry.dialog.name')}</label>
            <input id="workspace-project-name" name="project_name" value={name} required maxLength={120}
              onChange={event => setName(event.target.value)} aria-describedby="workspace-project-name-help" />
            <p id="workspace-project-name-help">{t('workspaceEntry.dialog.nameHelp')}</p>
          </div> : null}
          {!open ? <div className="workspace-entry-field">
            <label htmlFor="workspace-project-parent">{t(local ? 'workspaceEntry.dialog.localRoot' : 'workspaceEntry.dialog.parent')}</label>
            <div className="workspace-entry-path-row">
              <input id="workspace-project-parent" name="project_parent" value={parent} required spellCheck={false}
                onChange={event => setParent(event.target.value)} aria-describedby={local ? undefined : 'workspace-project-parent-help'} />
              <Button type="button" variant="secondary" onClick={() => picker.chooseLocalPath({
                mode: 'directory', initialPath: parent, onSelected: setParent,
              })}>{t('workspaceEntry.dialog.browse')}</Button>
            </div>
            {!local ? <p id="workspace-project-parent-help">{t('workspaceEntry.dialog.parentHelp')}</p> : null}
          </div> : null}
          {git ? <div className="workspace-entry-field">
            <label htmlFor="workspace-git-branch">{t('workspaceEntry.dialog.gitBranch')}</label>
            <input id="workspace-git-branch" name="branch" value={branch} spellCheck={false} onChange={event => setBranch(event.target.value)} />
          </div> : null}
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
            <Button type="submit" busy={busy} disabled={busy}>
              <FolderPlus size={16} aria-hidden="true" />{t(empty
                ? (canStart && startRequested ? 'workspaceEntry.dialog.createAndStart' : 'workspaceEntry.dialog.create')
                : `workspaceEntry.dialog.${kind}.submit`)}
            </Button>
          </footer>
        </form>
      </section>
      {picker.directoryPickerModal}
    </div>
  );
}

function WorkspaceMessage({ item, t, managerName }) {
  const user = item.actor === 'user';
  return (
    <article className={`workspace-entry-message${user ? ' workspace-entry-message--user' : ''}`}>
      <div className="workspace-entry-message__meta">
        <span><bdi>{user ? t('workspaceEntry.user') : managerName}</bdi></span>
        <time dateTime={item.created_at}>{messageTime(item)}</time>
      </div>
      <p>{item.content}</p>
      <AttachmentList files={item.attachments} t={t} />
    </article>
  );
}

export default function WorkspaceChatPage() {
  const { t, language } = useOutletContext();
  const { profile } = useManagerProfile();
  const navigate = useNavigate();
  const { data, error, status, busy, pendingText, send, createEmptyProject, pendingEmptyProjectName,
    resumeEmptyProject, importProject, git, gitError, changeGit,
    refresh } = useWorkspaceConversation();
  const [draft, setDraft] = useState(pendingText);
  const attachments = useConversationAttachments({ projectKey: 'workspace', draftKey: 'workspace-entry', t,
    uploadAttachment: uploadWorkspaceAttachment, fileUrl: workspaceAttachmentUrl });
  const [dialogAction, setDialogAction] = useState(null);
  const [resumeError, setResumeError] = useState(null);
  const timeline = useMemo(() => data?.timeline || [], [data?.timeline]);
  const userMessages = timeline.filter(item => item.actor === 'user'
    && (!data?.available_source_message_ids || data.available_source_message_ids.includes(item.message_id)));
  const available = new Set(userMessages.map(item => item.message_id));
  const proposal = [...timeline].reverse().find(item => item.actor === 'assistant')?.details?.entry_action;
  const action = entryActions.some(([kind]) => kind === proposal?.kind)
    && proposal?.source_message_ids?.length && proposal.source_message_ids.every(id => available.has(id))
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

  const openProject = result => {
    const projectKey = result?.project?.project_key;
    if (projectKey) {
      notifyProjectsChanged(projectApi);
      navigate(routes.projectWork(projectKey));
    }
  };
  const createProject = async (payload) => {
    const result = await (payload.action ? importProject(payload) : createEmptyProject(payload));
    if (result?.accepted) setDialogAction(null);
    openProject(result);
  };
  const resumeProject = async () => {
    setResumeError(null);
    try {
      openProject(await resumeEmptyProject());
    } catch (caught) {
      setResumeError(caught);
    }
  };
  const gitActive = ['starting', 'cloning', 'verifying'].includes(git?.clone?.status);
  const changeClone = async (id, actionName) => {
    openProject(await changeGit(id, actionName));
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
          <h2 id="workspace-entry-conversation-title"><MessageCircle size={18} aria-hidden="true" />
            <bdi>{profile.display_name || t('workspaceEntry.conversation')}</bdi>
          </h2>
          <span className="workspace-entry-scope">{t('workspaceEntry.scope')}</span>
        </div>
        {profile.username ? <bdi className="workspace-manager-profile__username">@{profile.username}</bdi> : null}
        <ManagerProfileEditor t={t} />
        {!runtime.configured ? (
          <InlineNotice tone="info" title={t('workspaceEntry.connection.title')}
            action={<Link className="workspace-entry-settings-link" to={runtime.agent_settings_url || '/settings?section=agents&return=%2F'}><Settings2 size={14} aria-hidden="true" />{t('workspaceEntry.connection.action')}</Link>}>
            {t('workspaceEntry.connection.description')}
          </InlineNotice>
        ) : null}
        <div className="workspace-entry-timeline" role="log" aria-live="polite" aria-label={t('workspaceEntry.history')}>
          {!timeline.length ? <p className="workspace-entry-empty">{t('workspaceEntry.empty')}</p> : null}
          {timeline.map(item => <WorkspaceMessage key={item.message_id} item={item} t={t} managerName={profile.display_name || t('workspaceEntry.bot')} />)}
        </div>
        {error ? <ProductError error={error} onRetry={draft.trim() ? sendDraft : refresh} t={t} /> : null}
        {pendingEmptyProjectName && !dialogAction ? (
          <InlineNotice title={t('workspaceEntry.resume.title')} role="status"
            action={<Button type="button" onClick={resumeProject} disabled={Boolean(busy)}>
              {t('workspaceEntry.resume.action')}
            </Button>}>
            {t('workspaceEntry.resume.description', { name: pendingEmptyProjectName })}
          </InlineNotice>
        ) : null}
        {resumeError && !dialogAction ? <ProductError error={resumeError} t={t} /> : null}
        {action ? (
          <div className="workspace-entry-action">
            <div>
              <strong>{t('workspaceEntry.action.title')}</strong>
              <p>{t('workspaceEntry.action.description', { count: action.source_message_ids?.length || userMessages.length })}</p>
            </div>
            <Button type="button" onClick={() => setDialogAction(action)} disabled={Boolean(busy) || (action.kind === 'clone_git_project' && gitActive)}>
              <FolderPlus size={16} aria-hidden="true" />{t(action.kind === 'create_empty_project'
                ? 'workspaceEntry.action.create' : entryActions.find(([kind]) => kind === action.kind)[1])}
            </Button>
          </div>
        ) : null}
        <div className="workspace-entry-shortcut">
          {entryActions.filter(([kind]) => kind !== action?.kind).map(([kind, label]) => (
            <Button key={kind} type="button" variant="secondary" onClick={() => setDialogAction({
              kind, display_name: '', source_message_ids: userMessages.map(item => item.message_id),
            })} disabled={Boolean(busy) || (kind === 'clone_git_project' && gitActive)}>
              <FolderPlus size={16} aria-hidden="true" />{t(label)}
            </Button>
          ))}
        </div>
        {git?.clone && git.operation?.status !== 'completed' ? (
          <div className="workspace-entry-action">
            <GitCloneStatus receipt={git.clone} language={language} busy={Boolean(busy)}
              onStop={id => changeClone(id, 'cancel')} onRetry={id => changeClone(id, 'retry')} />
            {git.clone.status === 'cloned' ? <Button type="button" disabled={Boolean(busy)}
              onClick={() => changeClone(git.operation.operation_id, 'complete')}>{t('workspaceEntry.dialog.openCheckout')}</Button> : null}
          </div>
        ) : null}
        {gitError ? <ProductError error={gitError} t={t} /> : null}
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

      {dialogAction ? <ProjectEntryDialog action={dialogAction} messages={userMessages} defaultParent={data?.default_parent} busy={busy === 'create_project'}
        onClose={() => setDialogAction(null)} onCreate={createProject} t={t} /> : null}
    </main>
  );
}
