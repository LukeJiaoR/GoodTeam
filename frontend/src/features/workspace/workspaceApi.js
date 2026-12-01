import { postJson, requestJson } from '../../lib/api/client';

export const getWorkspaceConversation = ({ signal } = {}) => requestJson('/api/workspace/chat', {
  signal,
  cache: 'no-store',
});

export const sendWorkspaceMessage = (body, options) => postJson('/api/workspace/chat/messages', body, options);

export const createEmptyWorkspaceProject = (body, options) => postJson('/api/workspace/projects', body, options);

export const workspaceApi = {
  getWorkspaceConversation,
  sendWorkspaceMessage,
  createEmptyWorkspaceProject,
};
