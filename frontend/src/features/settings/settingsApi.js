import { postJson, requestJson } from '../../lib/api/client';
import { getAgents } from '../../lib/api/globalApi';
import { getProjectState, taskAssistantAction } from '../runs/runApi';

export const getSettingsAgents = getAgents;
export const getProjectSettings = getProjectState;
export const sendTeamCommands = (
  projectKey,
  commands,
  { reason = '', commandKey = '', expectedTeamRevision = null } = {},
) => postJson(`/api/projects/${encodeURIComponent(projectKey)}/team/commands`, {
  commands,
  reason,
  command_key: commandKey,
  ...(expectedTeamRevision == null ? {} : { expected_team_revision: expectedTeamRevision }),
});
export const getTeamEvents = (projectKey, { signal } = {}) => requestJson(
  `/api/projects/${encodeURIComponent(projectKey)}/team/events`,
  { signal },
);

export const getSkillLibrary = ({ signal } = {}) => requestJson('/api/skills', { signal });
export const previewLocalSkill = (path, { commandKey } = {}) => postJson(
  '/api/skills/local/preview', { path, command_key: commandKey },
);
export const installLocalSkill = (proposalId) => postJson('/api/skills/local/install', { proposal_id: proposalId });

export const settingsApi = { getProjectSettings, getSettingsAgents, sendTeamCommands, getTeamEvents, getSkillLibrary, previewLocalSkill, installLocalSkill, taskAssistantAction };
