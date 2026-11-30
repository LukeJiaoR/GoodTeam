import { postJson, requestJson } from '../../lib/api/client';

export const getProjectState = (projectKey, { signal, goalLimit } = {}) => requestJson(
  `/api/state?project=${encodeURIComponent(projectKey)}${goalLimit === undefined ? '' : `&goal_limit=${encodeURIComponent(goalLimit)}`}`,
  { signal },
);

export const getGoalHistory = (projectKey, before, { signal } = {}) => requestJson(
  `/api/goal-history?project=${encodeURIComponent(projectKey)}&before=${encodeURIComponent(before)}&goal_limit=10`,
  { signal, cache: 'no-store' },
);

export const sendTaskAssistantMessage = (projectKey, body, options) => postJson(
  `/api/projects/${encodeURIComponent(projectKey)}/task-assistant/messages`, body, options,
);
export const uploadConversationAttachment = (projectKey, body, options) => postJson(
  `/api/projects/${encodeURIComponent(projectKey)}/task-assistant/attachments`, body, options,
);
export const taskAssistantAction = (projectKey, body, options) => postJson(
  `/api/projects/${encodeURIComponent(projectKey)}/task-assistant/actions`, body, options,
);
export const runApi = {
  getProjectState, getGoalHistory,
  sendTaskAssistantMessage, taskAssistantAction,
};
