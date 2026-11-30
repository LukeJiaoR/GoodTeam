/**
 * [INPUT]: 团队角色与绑定视图。
 * [OUTPUT]: 展示当前角色基线，按所选版本和包摘要提交 Skill 绑定。
 * [POS]: 团队设置页面的角色配置，复用 Skill 库读取结果与 Team 对话框外框。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { AlertTriangle, RefreshCw } from 'lucide-react';
import { useMemo, useState } from 'react';
import Button from '../../components/ui/Button';
import ProductError from '../../components/ui/ProductError';
import TeamDialogFrame from './TeamDialogFrame';
import useSkillLibrary from './useSkillLibrary';

const EMPTY_SKILLS = [];

function findVersion(skill, versionId) {
  return (skill?.versions || []).find((version) => version.version_id === versionId) || null;
}

function initialSelections(role) {
  return Object.fromEntries((role?.skillBinding?.items || []).map((item) => [
    item.skill_id,
    {
      skill_id: item.skill_id,
      version_id: item.version_id,
      activation: item.activation || 'required',
      enabled: item.enabled !== false,
      package_digest: item.package_digest || '',
    },
  ]));
}

export default function RoleSkillsDialog({
  api,
  currentTeamRevision,
  error,
  onClose,
  onRefresh,
  onSubmit,
  projectKey,
  role,
  saving,
  t,
}) {
  const [openedBindingRevision] = useState(() => role.skillBinding.bindingRevision);
  // Polling may update the displayed truth, but must not rebase this draft or
  // change the semantic payload of an uncertain-result retry.
  const [submissionBaseline, setSubmissionBaseline] = useState(() => ({
    teamRevision: currentTeamRevision,
    bindingRevision: role.skillBinding.bindingRevision,
  }));
  const [mode, setMode] = useState(role.skillBinding.mode || 'default');
  const [selections, setSelections] = useState(() => initialSelections(role));
  const { ready: libraryReady, loading, error: loadError, skills, reload } = useSkillLibrary(api);
  const [refreshError, setRefreshError] = useState(null);
  const [refreshing, setRefreshing] = useState(false);

  // Binding changes may only use versions confirmed by the current library read.
  const librarySkills = libraryReady ? skills : EMPTY_SKILLS;
  const installedById = useMemo(
    () => new Map(librarySkills.map((skill) => [skill.skill_id, skill])),
    [librarySkills],
  );
  const staleBaseline = openedBindingRevision !== role.skillBinding.bindingRevision;

  const removeSkill = (skillId) => {
    setSelections((current) => {
      const next = { ...current };
      delete next[skillId];
      return next;
    });
  };

  const toggleSkill = (skill, checked) => {
    if (!checked) return removeSkill(skill.skill_id);
    const version = skill.versions?.at(-1);
    if (version) setSelections((current) => ({
      ...current,
      [skill.skill_id]: {
        skill_id: skill.skill_id, version_id: version.version_id, package_digest: version.package_digest,
        activation: 'required', enabled: true,
      },
    }));
  };

  const updateSelection = (skillId, patch) => {
    setSelections((current) => current[skillId]
      ? { ...current, [skillId]: { ...current[skillId], ...patch } }
      : current);
  };

  const bindings = Object.values(selections);
  const missingSelections = libraryReady
    ? bindings.filter((item) => !findVersion(installedById.get(item.skill_id), item.version_id))
    : [];
  const submitBlocked = saving || refreshing
    || (mode === 'custom' && (!libraryReady || missingSelections.length > 0));

  const submit = (event) => {
    event.preventDefault();
    if (submitBlocked) return;
    onSubmit({
      kind: 'set_role_skills',
      subject: role.skillBinding.subject || `role:${role.role}`,
      mode,
      bindings: mode === 'custom' ? bindings.map((item) => ({ ...item })) : [],
      expected_binding_revision: submissionBaseline.bindingRevision,
    }, { expectedTeamRevision: submissionBaseline.teamRevision });
  };

  const refreshCurrent = async () => {
    if (refreshing || saving) return;
    setRefreshing(true);
    setRefreshError(null);
    try {
      // Only this explicit action may adopt a new CAS baseline. Read the
      // returned snapshot, not props captured before the request or a later poll.
      const payload = await onRefresh();
      const team = payload?.team;
      const binding = team?.roles?.find((entry) => entry.role === role.role)?.skill_binding;
      if (
        team?.project_key === projectKey
        && Number.isInteger(team.revision)
        && binding?.subject === (role.skillBinding.subject || `role:${role.role}`)
        && Number.isInteger(binding.binding_revision)
      ) {
        setSubmissionBaseline({
          teamRevision: team.revision,
          bindingRevision: binding.binding_revision,
        });
      }
    } catch (caught) {
      setRefreshError(caught);
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <TeamDialogFrame as="form" className="team-dialog team-skills-dialog" onSubmit={submit} onClose={onClose}
      title={t('team.roleSkills.title', { role: role.label })} eyebrow={t('team.roleSkills.eyebrow')}
      description={t('team.roleSkills.description')} closeLabel={t('team.roleSkills.close')}
      closeDisabled={saving || refreshing} dismissLocked={saving || refreshing}>
      <div className="team-skills-dialog__body">
        {error ? <ProductError error={error} t={t} /> : null}
        {refreshError ? <ProductError error={refreshError} t={t} /> : null}

        <div className="team-skills-dialog__status">
          <span>{t('team.roleSkills.project', { project: projectKey || role.skillBinding.projectKey || '—' })}</span>
          <span>{t(`team.roleSkills.status.${role.skillBinding.status}`)}</span>
          <code>r{role.skillBinding.bindingRevision}</code>
          <span>{t('team.roleSkills.futureOnly')}</span>
        </div>

        {staleBaseline ? (
          <div className="team-skills-dialog__stale" role="status">
            <AlertTriangle aria-hidden="true" size={16} />
            <div>
              <span>{t('team.roleSkills.changedWhileEditing')}</span>
              <p>{t(`team.roleSkills.status.${role.skillBinding.status}`)} · r{role.skillBinding.bindingRevision}</p>
              <ul>
                {(role.skillBinding.items || []).map((item) => (
                  <li key={item.skill_id}>
                    {installedById.get(item.skill_id)?.name || item.skill_id}
                    {' · '}<code>{item.version_id}</code>
                  </li>
                ))}
              </ul>
            </div>
          </div>
        ) : null}

        <fieldset className="team-skills-dialog__modes">
          <legend>{t('team.roleSkills.methodMode')}</legend>
          {[
            ['default', t('team.roleSkills.defaultMode'), role.skillBinding.defaultPackages?.join(' · ') || t('team.roleSkills.defaultModeHint')],
            ['custom', t('team.roleSkills.customMode'), t('team.roleSkills.customModeHint')],
          ].map(([value, title, hint]) => (
            <label key={value}>
              <input type="radio" name="role-skill-mode" value={value} checked={mode === value}
                onChange={() => setMode(value)} disabled={saving} />
              <span>
                <strong>{title}</strong>
                <small>{hint}</small>
              </span>
            </label>
          ))}
        </fieldset>

        {mode === 'custom' ? (
          <section className="team-skills-dialog__library" aria-labelledby="role-skills-library-title">
            <div className="team-skills-dialog__section-heading">
              <div>
                <h3 id="role-skills-library-title">{t('team.roleSkills.library')}</h3>
                <p>{t('team.roleSkills.libraryHint')}</p>
              </div>
            </div>

            {loading ? <p role="status">{t('team.roleSkills.libraryLoading')}</p> : null}
            {loadError ? (
              <div>
                <ProductError
                  error={loadError.code === 'invalid_response'
                    ? { ...loadError, message: t('team.roleSkills.invalidLibrary') } : loadError}
                  t={t}
                />
                <p>{t('team.roleSkills.libraryUnavailable')}</p>
                <Button
                  variant="secondary"
                  disabled={saving || refreshing}
                  onClick={reload}
                >
                  <RefreshCw aria-hidden="true" size={14} />
                  {t('team.roleSkills.retryLibrary')}
                </Button>
              </div>
            ) : null}
            {libraryReady && !librarySkills.length ? <p>{t('team.roleSkills.noInstalled')}</p> : null}

            {missingSelections.length ? (
              <div className="team-skills-dialog__missing" role="alert">
                <div className="team-skills-dialog__stale">
                  <AlertTriangle aria-hidden="true" size={16} />
                  <span>{t('team.roleSkills.missingVersion')}</span>
                </div>
                <ul>
                  {missingSelections.map((item) => (
                    <li key={item.skill_id}>
                      <code>{item.skill_id}</code>
                      <button
                        type="button"
                        className="team-text-button"
                        onClick={() => removeSkill(item.skill_id)}
                        disabled={saving}
                      >
                        {t('team.roleSkills.remove')}
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            ) : null}

            <ul className="team-skills-dialog__list">
              {librarySkills.map((skill) => {
                const selected = selections[skill.skill_id];
                const version = selected ? findVersion(skill, selected.version_id) : skill.versions?.at(-1);
                return (
                  <li key={skill.skill_id} data-selected={Boolean(selected)}>
                    <label className="team-skills-dialog__select">
                      <input
                        type="checkbox"
                        checked={Boolean(selected)}
                        onChange={(event) => toggleSkill(skill, event.target.checked)}
                        disabled={saving || !(skill.versions || []).length}
                      />
                      <span>
                        <strong>{skill.name}</strong>
                        <small>{version?.metadata?.description || ''}</small>
                        <em>{skill.source?.label || skill.source?.kind}</em>
                      </span>
                    </label>
                    {selected ? (
                      <div className="team-skills-dialog__options">
                        <label>
                          <span>{t('team.roleSkills.version')}</span>
                          <select
                            value={selected.version_id}
                            onChange={(event) => {
                              const versionId = event.target.value;
                              updateSelection(skill.skill_id, {
                                version_id: versionId,
                                package_digest: findVersion(skill, versionId)?.package_digest || '',
                              });
                            }}
                            disabled={saving}
                          >
                            {(skill.versions || []).map((item) => (
                              <option key={item.version_id} value={item.version_id}>
                                {item.version_id.slice(0, 20)}…
                              </option>
                            ))}
                          </select>
                        </label>
                        <label>
                          <span>{t('team.roleSkills.activation')}</span>
                          <select
                            value={selected.activation}
                            onChange={(event) => updateSelection(skill.skill_id, { activation: event.target.value })}
                            disabled={saving}
                          >
                            <option value="required">{t('team.roleSkills.required')}</option>
                            <option value="on_demand">{t('team.roleSkills.onDemand')}</option>
                          </select>
                        </label>
                        {version?.diagnostics?.length ? (
                          <ul className="team-skills-dialog__diagnostics">
                            {version.diagnostics.map((item, index) => (
                              <li key={`${item.code}-${index}`}>{item.message}</li>
                            ))}
                          </ul>
                        ) : null}
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ul>

            {libraryReady && !bindings.length ? (
              <p className="team-skills-dialog__empty-warning">{t('team.roleSkills.emptyCustom')}</p>
            ) : null}
          </section>
        ) : null}

        <div className="team-skills-dialog__execution">
          <AlertTriangle aria-hidden="true" size={16} />
          <span>{t('team.roleSkills.executionNotConnected')}</span>
        </div>
      </div>

      <footer className="team-dialog__footer">
        <Button variant="secondary" type="button" disabled={saving || refreshing} onClick={refreshCurrent}>
          <RefreshCw aria-hidden="true" size={14} />
          {t('team.roleSkills.refresh')}
        </Button>
        <Button variant="secondary" type="button" disabled={saving || refreshing} onClick={onClose}>
          {t('team.dialog.cancel')}
        </Button>
        <Button type="submit" disabled={submitBlocked} busy={saving}>
          {mode === 'default' ? t('team.roleSkills.restoreDefault') : t('team.roleSkills.save')}
        </Button>
      </footer>
    </TeamDialogFrame>
  );
}
