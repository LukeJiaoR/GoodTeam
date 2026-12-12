import { requestJson } from '../../lib/api/client';

export const getKnowledgeHome = (projectKey, { signal } = {}) => requestJson(
  `/api/projects/${encodeURIComponent(projectKey)}/home`,
  { signal },
);
export const getRepositoryUnderstanding = (projectKey, { signal } = {}) => requestJson(
  `/api/projects/${encodeURIComponent(projectKey)}/readiness/steps/repository_understanding/artifact`,
  { signal },
);
export const getMemory = (projectKey, { signal } = {}) => requestJson(`/api/memory?project=${encodeURIComponent(projectKey)}`, { signal });
export const getMemoryEvents = (projectKey, role, query = '', { signal, includeExecution = false } = {}) => {
  const params = new URLSearchParams({ project: projectKey, role, limit: '50' });
  if (query.trim()) params.set('q', query.trim());
  if (includeExecution) params.set('include_execution', 'true');
  return requestJson(`/api/memory/events?${params}`, { signal });
};
export const getMemoryEvent = (projectKey, eventId, { signal } = {}) => requestJson(
  `/api/memory/event?project=${encodeURIComponent(projectKey)}&id=${encodeURIComponent(eventId)}`,
  { signal },
);
export const knowledgeApi = {
  getKnowledgeHome, getMemory,
  getMemoryEvent, getMemoryEvents,
  getRepositoryUnderstanding,
};
