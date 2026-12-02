/**
 * [INPUT]: 项目团队快照、运行配置目录与团队命令 API。
 * [OUTPUT]: 在团队页及项目设置中配置角色、任务助手、Worker 和 Codex 任务权限。
 * [POS]: 连接角色、任务助手和 Worker 的配置对话框，按项目保留编辑状态和历史读取。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import useAgentCatalog from './useAgentCatalog';
import { AlertTriangle, Bot, ChevronDown, History, PackageOpen, Pause, Pencil, Play, Plus, Settings2, Trash2, UserRoundCog } from 'lucide-react';
import { useCallback, useMemo, useRef, useState } from 'react';
import { Link, useOutletContext, useParams } from 'react-router-dom';
import CollectionToolbar from '../../components/ui/CollectionToolbar';
import Button from '../../components/ui/Button';
import ProductError from '../../components/ui/ProductError';
import PageHeading from '../../components/ui/PageHeading';
import StatusBadge from '../../components/ui/StatusBadge';
import useProjectState from '../runs/useProjectState';
import useApiSnapshot from '../../hooks/useApiSnapshot';
import { settingsApi } from '../settings/settingsApi';
import './team.css';
import BatchWorkerDialog from './BatchWorkerDialog';
import WorkerDialog from './WorkerDialog';
import WorkerPermissionsDialog from './WorkerPermissionsDialog';
import { saveAssistantRuntime } from './saveAssistantRuntime';
import ResponsibilityGroup from './ResponsibilityGroup';
import RoleSkillsDialog from './RoleSkillsDialog';
import SkillLibraryPanel from './SkillLibraryPanel';
import TeamDialogFrame from './TeamDialogFrame';
import { buildTeamModel, capabilityCounts, groupTeamRoles } from './teamModel';

function newCommandKey() {
  return globalThis.crypto?.randomUUID?.() || `team-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

function closeDetailsOnEscape(event) {
  if (event.key === 'Escape' && event.currentTarget.open) {
    event.preventDefault();
    event.currentTarget.open = false;
    event.currentTarget.querySelector('summary').focus();
  }
}

function WorkerRosterRole({ role, saving, openDialog, runCommands, t }) {
  return (
    <article className="team-worker" aria-labelledby={`team-worker-role-${role.role}`}>
      <div className="team-worker__identity"><h3 id={`team-worker-role-${role.role}`}>{role.label}</h3></div>
      <div className="team-worker__workers">
        {role.workers.length ? (
          <ul className="team-role-workers">
            {role.workers.map((worker) => {
              const name = `${role.label} / ${worker.name} (${worker.id})`;
              const active = worker.lifecycle === 'active';
              const action = active ? 'pause' : 'activate';
              const LifecycleIcon = active ? Pause : Play;
              return (
                <li key={worker.id}>
                  <details className="team-member" onKeyDown={closeDetailsOnEscape}>
                    <summary aria-label={t('team.workerSettings', { name })}>
                      <strong>{worker.name}</strong>
                      <span className="team-role-workers__runtime">{worker.provider} · {worker.model || t('team.dialog.inheritModel')}</span>
                      <StatusBadge tone={worker.dispatchable && role.state === 'enabled' ? 'active' : 'neutral'}>
                        {t(role.state === 'disabled' ? 'team.availability.disabled' : worker.lifecycle !== 'active' ? 'team.availability.inactive' : worker.dispatchable ? 'team.availability.ready' : 'team.availability.unavailable')}
                      </StatusBadge>
                      <span className="team-member__toggle">{t('team.configuration')}<ChevronDown aria-hidden="true" size={14} /></span>
                    </summary>
                    <div className="team-member__details">
                      <dl>
                        <div><dt>Worker ID</dt><dd>{worker.id}</dd></div>
                        <div><dt>{t('team.dialog.reasoning')}</dt><dd>{worker.reasoningDepth === 'default' ? t('team.dialog.reasoningDefault') : worker.reasoningDepth}</dd></div>
                        {worker.additionalPrompt ? <div className="team-member__prompt"><dt>{t('team.dialog.additionalPrompt')}</dt><dd>{worker.additionalPrompt}</dd></div> : null}
                      </dl>
                      <span className="team-role-workers__actions">
                        <button type="button" className="product-button product-button--secondary team-edit-button" aria-label={t('team.actions.editAria', { name })} disabled={saving} onClick={() => openDialog({ type: 'worker', worker })}>
                          <Pencil aria-hidden="true" size={14} />{t('team.config.edit')}
                        </button>
                        <button type="button" className="team-icon-button" key={action} title={t(`team.actions.${action}`)} aria-label={t(`team.actions.${action}Aria`, { name })} disabled={saving}
                          onClick={() => runCommands([{ kind: active ? 'inactivate_worker' : 'activate_worker', worker_id: worker.id }], { reason: `${active ? 'Pause' : 'Activate'} ${worker.name}` })}>
                          <LifecycleIcon aria-hidden="true" size={14} />
                        </button>
                        <button type="button" className="team-icon-button" title={t('team.actions.delete')} aria-label={t('team.actions.deleteAria', { name })} disabled={saving} onClick={() => runCommands([{ kind: 'delete_worker', worker_id: worker.id }], { reason: `Delete ${worker.name}` })}>
                          <Trash2 aria-hidden="true" size={14} />
                        </button>
                      </span>
                    </div>
                  </details>
                </li>
              );
            })}
          </ul>
        ) : <p className="team-worker__empty">{t('team.noWorkers')}</p>}
      </div>
    </article>
  );
}

function HistoryPanel({ api, projectKey, onClose, t }) {
  const readEvents = useCallback((key, signal) => api.getTeamEvents(key, { signal }), [api]);
  const { data, loading, error, refresh } = useApiSnapshot(projectKey, readEvents);
  const actorLabels = {
    user: t('team.actor.user'),
    manager: t('team.actor.manager'),
    system: t('team.actor.system'),
    migration: t('team.actor.migration'),
  };
  const surfaceLabels = {
    manager_conversation: t('team.surface.chat'),
    team_ui: t('team.surface.teamUi'),
    api: t('team.surface.api'),
    migration: t('team.surface.migration'),
  };
  const decisions = useMemo(() => {
    const grouped = new Map();
    for (const event of Array.isArray(data?.events) ? data.events : []) {
      const key = event.decision_id || event.id;
      if (!grouped.has(key)) grouped.set(key, []);
      grouped.get(key).push(event);
    }
    return [...grouped.values()];
  }, [data]);

  return (
    <TeamDialogFrame className="team-dialog team-history" onClose={onClose}
      title={t('team.history.title')} eyebrow={t('team.history.eyebrow')} description={t('team.history.description')}
      closeLabel={t('team.history.close')}>
      <div className="team-history__list">
        {loading ? <p role="status">{t('product.states.loading')}</p> : null}
        {error ? <ProductError error={error} onRetry={refresh} t={t} /> : null}
        {!loading && !error && decisions.length === 0 ? <p className="team-history__empty">{t('team.history.empty')}</p> : null}
        {decisions.map((group) => (
          <article className="team-history__decision" key={group[0].decision_id || group[0].id}>
            <header>
              <code>{group[0].decision_id}</code>
              <time>{group[0].timestamp}</time>
            </header>
            <ul>
              {group.map((event) => (
                <li key={event.id}>
                  <strong>{event.event}</strong>
                  <span>{event.target?.id ? ` · ${event.target.id}` : ''}</span>
                  <em>
                    {actorLabels[event.actor] || event.actor} · {surfaceLabels[event.surface] || event.surface}
                    {event.cause === 'cascade' ? ` · ${t('team.history.cascade')}` : ''}
                  </em>
                  {event.reason ? <p>{event.reason}</p> : null}
                </li>
              ))}
            </ul>
          </article>
        ))}
      </div>
      <footer className="team-dialog__footer">
        <Button variant="secondary" onClick={onClose}>{t('team.history.close')}</Button>
      </footer>
    </TeamDialogFrame>
  );
}

export default function TeamPage({ api = settingsApi, inSettings = false }) {
  const { projectKey = '' } = useParams();
  const content = <ProjectTeam key={projectKey} api={api} projectKey={projectKey} inSettings={inSettings} />;
  return inSettings ? content : <main id="main-content" className="team-page">{content}</main>;
}

function ProjectTeam({ api, projectKey, inSettings }) {
  const { t } = useOutletContext();
  const { data, error, refresh, status } = useProjectState(projectKey, { api: { getProjectState: api.getProjectSettings }, poll: true });
  const { agents, error: loadError, failedProvider, loadCatalog } = useAgentCatalog(api);
  const [saving, setSaving] = useState(false);
  const [mutationError, setMutationError] = useState(null);
  const [savedNotice, setSavedNotice] = useState(false);
  const [dialog, setDialog] = useState(null);
  const [manageWorkers, setManageWorkers] = useState(false);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState('all');
  const [skillsOpen, setSkillsOpen] = useState(false);
  const commandPending = useRef(false);
  const commandAttempt = useRef(null);

  const team = useMemo(() => buildTeamModel(data), [data]);
  const backendOptions = useMemo(() => [...new Set([
    ...(data?.start_context?.worker_backend_options || []),
    ...agents.filter((agent) => agent.available !== false).map((agent) => agent.backend),
  ])], [data, agents]);

  const runCommands = async (commands, { reason = '', expectedTeamRevision = null } = {}) => {
    if (commandPending.current) return;
    if (!commands.length) {
      setDialog(null);
      return;
    }
    setSaving(true);
    commandPending.current = true;
    setMutationError(null);
    setSavedNotice(false);
    const signature = JSON.stringify({ projectKey, commands, reason });
    if (commandAttempt.current?.signature !== signature) {
      commandAttempt.current = { signature, key: newCommandKey() };
    }
    try {
      await api.sendTeamCommands(projectKey, commands, {
        reason,
        commandKey: commandAttempt.current.key,
        expectedTeamRevision,
      });
      await refresh();
      setDialog(null);
      setSavedNotice(true);
      commandAttempt.current = null;
    } catch (caught) {
      setMutationError(caught);
    } finally {
      setSaving(false);
      commandPending.current = false;
    }
  };

  const saveManagerRuntime = async (commands) => {
    setSaving(true);
    setMutationError(null);
    try {
      return await saveAssistantRuntime({ api, projectKey, commands, refresh });
    } finally {
      setSaving(false);
    }
  };

  const closeDialog = useCallback(() => {
    if (commandPending.current || saving) return;
    setDialog(null);
    setMutationError(null);
    commandAttempt.current = null;
  }, [saving]);
  const openDialog = (next) => {
    setMutationError(null);
    setSavedNotice(false);
    setDialog(next);
  };

  const headingAs = inSettings ? 'h2' : 'h1';
  const title = t(inSettings ? 'settings.team' : 'team.title');
  if (status === 'loading') return <div className="team-page-skeleton" role="status" aria-label={t('product.states.loading')}><span /><span /><span /></div>;
  if (status === 'error' && !data) return <ProductError error={error} onRetry={() => refresh()} t={t} />;
  if (!team) return <PageHeading headingAs={headingAs} title={title} description={t('team.unavailable')} />;

  const counts = capabilityCounts(team.roles);
  const responsibilities = groupTeamRoles(team.roles);
  const responsibilityNames = Object.fromEntries(responsibilities.flatMap((group) => group.roles.map((role) => [role.role, t(`team.groups.${group.key}.title`)])));
  const defaultProvider = data?.start_context?.worker_backend?.mode || 'codex';
  const runtimeProps = { agents, backendOptions, loadCatalog, defaultProvider, error: mutationError };
  const visibleRoles = team.roles.filter((role) => {
    const searchTerms = [responsibilityNames[role.role], role.role, role.label];
    if (manageWorkers) searchTerms.push(...role.workers.flatMap((worker) => [worker.name, worker.runtimeLabel]));
    const matches = searchTerms.join(' ').toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());
    const ready = role.state === 'enabled' && role.capability === 'ready';
    const needsSetup = role.state === 'enabled' && role.capability !== 'ready';
    return matches && (filter === 'all' || (filter === 'ready' ? ready : filter === 'disabled' ? role.state === 'disabled' : needsSetup));
  });
  const visibleGroups = groupTeamRoles(visibleRoles);
  const switchView = () => {
    setManageWorkers(!manageWorkers);
    setQuery('');
    setFilter('all');
    setSavedNotice(false);
  };

  return (
    <>
      <PageHeading
        compact
        headingAs={headingAs}
        eyebrow={inSettings ? undefined : data?.start_context?.project_name || projectKey}
        title={manageWorkers ? t('team.manageWorkers') : title}
        description={manageWorkers ? undefined : t('team.description')}
        actions={(
          <>
            <button type="button" className="product-button product-button--secondary team-configure-button" disabled={saving} onClick={switchView}>
              {t(manageWorkers ? 'team.rolesTitle' : 'team.manageWorkers')}
            </button>
            {manageWorkers ? (
              <button type="button" className="product-button product-button--primary team-configure-button" disabled={saving} onClick={() => openDialog({ type: 'create' })}>
                <Plus aria-hidden="true" size={16} />{t('team.addWorker')}
              </button>
            ) : (
              <>
                <button type="button" className="product-button product-button--secondary team-configure-button" onClick={() => openDialog({ type: 'history' })}>
                  <History aria-hidden="true" size={16} />
                  {t('team.history.button')}
                </button>
                <button type="button" className="product-button product-button--secondary team-configure-button" onClick={() => setSkillsOpen(true)}>
                  <PackageOpen aria-hidden="true" size={16} />
                  {t('team.skills.button')}
                </button>
                <Button variant="secondary" disabled={saving} onClick={() => openDialog({ type: 'worker-permissions', revision: team.revision, project: team.workerPermissions })}>
                  {t('team.permissions.projectTitle')}
                </Button>
                <button type="button" className="product-button product-button--primary team-configure-button" disabled={saving || !team.roles.some((role) => role.state === 'enabled')} onClick={() => openDialog({ type: 'batch' })}>
                  <Settings2 aria-hidden="true" size={16} />{t('team.bulk.button')}
                </button>
              </>
            )}
          </>
        )}
      />

      {!manageWorkers ? <p className="team-summary" aria-label={t('team.summary.label')}>
        <span><strong>{responsibilities.length}</strong> {t('team.groups.summary')}</span>
        <span><strong>{team.roles.length}</strong> {t('team.summary.roles')}</span>
      </p> : null}

      {savedNotice ? <p className="team-save-notice" role="status">{t('team.config.saved')}</p> : null}
      {error ? <><p role="status">{t('team.stale')}</p><ProductError error={error} onRetry={() => refresh()} t={t} /></> : null}
      {mutationError && !dialog ? <ProductError error={mutationError} onRetry={() => setMutationError(null)} t={t} /> : null}
      {loadError ? <ProductError error={loadError} onRetry={() => loadCatalog(failedProvider, { refresh: true })} t={t} /> : null}

      {!manageWorkers ? <section className="team-manager" aria-labelledby="team-manager-title">
        <div className="team-manager__row">
          <div className="team-worker__identity">
            <span className="team-worker__icon"><UserRoundCog aria-hidden="true" size={17} /></span>
            <div>
              <h2 id="team-manager-title">{team.manager.label}</h2>
              <p>{t('team.manager.hint')}</p>
            </div>
          </div>
          <div className="team-manager__runtime">
            <code>{team.manager.runtimeLabel || t('team.modelDefault')}</code>
            <StatusBadge tone="neutral">{t('team.manager.alwaysOn')}</StatusBadge>
          </div>
          <button type="button" className="product-button product-button--secondary" disabled={saving} onClick={() => openDialog({ type: 'manager' })}>
            <Bot aria-hidden="true" size={15} />
            {t('team.manager.edit')}
          </button>
        </div>
      </section> : null}

      <section className="team-roster" aria-label={t(manageWorkers ? 'team.manageWorkers' : 'team.rolesTitle')}>
        {!manageWorkers ? <div className="team-roster__heading">
          <h2>{t('team.rolesTitle')}</h2>
          <p>{t('team.availability.scope')} <Link to={`/projects/${encodeURIComponent(projectKey)}/work`}>{t('team.execution.link')}</Link></p>
        </div> : null}
        <CollectionToolbar label={t(manageWorkers ? 'team.workerSearch' : 'team.search')} query={query} onQueryChange={setQuery}
          filters={['all', 'attention', 'ready', 'disabled'].map((key) => [key, t(key === 'all' ? 'collection.all' : key === 'disabled' ? 'team.state.disabled' : `team.filter.${key}`), key === 'all' ? team.roles.length : key === 'attention' ? counts.unstaffed + counts.degraded : counts[key]])}
          selected={filter} onSelect={setFilter} count={visibleRoles.length} t={t} />
        {!visibleRoles.length ? <div className="collection-empty"><p>{t('collection.noResults')}</p><Button variant="secondary" onClick={() => { setQuery(''); setFilter('all'); }}>{t('collection.reset')}</Button></div> : null}
        <div className="team-responsibility-list">
          {visibleGroups.map((group) => (
            <ResponsibilityGroup key={group.key} group={group} t={t} saving={saving} forceOpen
              expansionContext={`${query.trim()}:${filter}`}
              onConfigure={manageWorkers ? undefined : () => openDialog({ type: 'batch', roleKeys: group.roles.map((role) => role.role) })}>
              <div className="team-worker-list">
                {group.roles.map((role) => {
                  if (manageWorkers) return <WorkerRosterRole key={role.role} role={role} saving={saving} openDialog={openDialog} runCommands={runCommands} t={t} />;
                  const enabled = role.state === 'enabled';
                  return (
                    <article className="team-role" key={role.role} aria-labelledby={`team-role-${role.role}`}>
                      <div className="team-role__identity">
                        <h3 id={`team-role-${role.role}`}>{role.label}</h3>
                        <details className="team-role-settings" onKeyDown={closeDetailsOnEscape}>
                          <summary aria-label={t('team.roleSettings', { name: role.label })}>
                            <StatusBadge tone={role.state === 'disabled' ? 'neutral' : role.capabilityTone}>
                              {role.state === 'disabled' ? t('team.state.disabled') : t(`team.capability.${role.capability}`)}
                            </StatusBadge>
                            <ChevronDown aria-hidden="true" size={14} />
                          </summary>
                          <div className="team-role-actions">
                            <button type="button" className="product-button product-button--secondary" disabled={saving} key={String(enabled)}
                              onClick={() => runCommands([{ kind: enabled ? 'disable_role' : 'enable_role', role: role.role }], { reason: `${enabled ? 'Disable' : 'Enable'} ${role.label}` })}>
                              {t(enabled ? 'team.actions.disableRole' : 'team.actions.enableRole')}
                            </button>
                            <button type="button" className="product-button product-button--secondary" disabled={saving} onClick={() => openDialog({ type: 'role-skills', roleKey: role.role })}>
                              <PackageOpen aria-hidden="true" size={14} />
                              {t('team.roleSkills.button')}
                            </button>
                            {role.role !== 'code_review' ? <Button variant="secondary" disabled={saving}
                              onClick={() => openDialog({ type: 'worker-permissions', role, revision: team.revision, project: team.workerPermissions })}>
                              {t('team.permissions.roleButton')}
                            </Button> : null}
                          </div>
                          <p className="team-role-method-status" data-status={role.skillBinding.status}>
                            <span>{t(`team.roleSkills.status.${role.skillBinding.status}`)}</span>
                            {role.skillBinding.executionStatus !== 'connected'
                              ? <small>{t('team.roleSkills.executionPending')}</small>
                              : null}
                          </p>
                          {role.capability === 'degraded' ? (
                            <p className="team-role-warning"><AlertTriangle aria-hidden="true" size={13} />{t('team.degradedHint')}</p>
                          ) : null}
                        </details>
                      </div>
                      <button type="button" className="product-button product-button--secondary" disabled={saving || !enabled}
                        aria-label={t('team.roleRuntime.title', { name: role.label })}
                        onClick={() => openDialog({ type: 'batch', roleKeys: [role.role], roleLabel: role.label })}>
                        {t('team.config.edit')}
                      </button>
                    </article>
                  );
                })}
              </div>
            </ResponsibilityGroup>
          ))}
        </div>
      </section>

      {skillsOpen ? <SkillLibraryPanel api={api} onClose={() => setSkillsOpen(false)} t={t} /> : null}
      {dialog?.type === 'worker-permissions' ? <WorkerPermissionsDialog
        role={dialog.role} project={dialog.project} revision={dialog.revision} saving={saving} error={mutationError}
        onClose={closeDialog} t={t} onSubmit={(command, revision) => runCommands([command], {
          reason: dialog.role ? `Configure Codex permissions for ${dialog.role.label}` : 'Configure project Codex Worker permissions',
          expectedTeamRevision: revision,
        })} /> : null}
      {dialog?.type === 'role-skills' ? (() => {
        const currentRole = team.roles.find((role) => role.role === dialog.roleKey);
        if (!currentRole) return null;
        return (
          <RoleSkillsDialog
            api={api}
            currentTeamRevision={team.revision}
            error={mutationError}
            onClose={closeDialog}
            onRefresh={refresh}
            projectKey={projectKey}
            onSubmit={(command, options) => runCommands(
              [command],
              {
                reason: `Configure Skills for ${currentRole.label}`,
                expectedTeamRevision: options.expectedTeamRevision,
              },
            )}
            role={currentRole}
            saving={saving}
            t={t}
          />
        );
      })() : null}
      {dialog?.type === 'history' ? <HistoryPanel api={api} projectKey={projectKey} onClose={closeDialog} t={t} /> : null}
      {dialog?.type === 'batch' ? (
        <BatchWorkerDialog
          {...runtimeProps}
          roleLabel={dialog.roleLabel}
          roles={dialog.roleKeys ? team.roles.filter((role) => dialog.roleKeys.includes(role.role)) : team.roles}
          saving={saving}
          onClose={closeDialog}
          onSubmit={(commands) => runCommands(commands, { reason: dialog.roleLabel ? `Configure ${dialog.roleLabel}` : 'Configure workers in selected roles' })}
          t={t}
        />
      ) : null}
      {dialog?.type === 'worker' || dialog?.type === 'create' ? (
        <WorkerDialog
          key={dialog.type}
          {...runtimeProps}
          onClose={closeDialog}
          onSubmit={(commands) => runCommands(commands, { reason: dialog.worker ? `Update ${dialog.worker.name}` : 'Add worker' })}
          roles={dialog.worker ? undefined : team.roles}
          saving={saving}
          t={t}
          worker={dialog.worker}
        />
      ) : null}
      {dialog?.type === 'manager' ? (
        <WorkerDialog
          {...runtimeProps}
          manager
          managerRuntime={team.manager}
          assistantSession={data?.task_assistant_session}
          onClose={closeDialog}
          onSubmit={saveManagerRuntime}
          saving={saving}
          t={t}
        />
      ) : null}
    </>
  );
}
