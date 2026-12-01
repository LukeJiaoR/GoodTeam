import { postJson, requestJson } from '../../lib/api/client';

export const getWorkspaceConversation = ({ signal } = {}) => requestJson('/api/workspace/chat', {
  signal,
  cache: 'no-store',
});

export const sendWorkspaceMessage = (body, options) => postJson('/api/workspace/chat/messages', body, options);

export const createEmptyWorkspaceProject = (body, options) => postJson('/api/workspace/projects', body, options);
const entryPath = id => `/api/workspace/projects/${encodeURIComponent(id)}`;
export const getWorkspaceEntry = (id, options) => requestJson(entryPath(id), { cache: 'no-store', ...options });
export const changeWorkspaceEntry = (id, action, options) => postJson(`${entryPath(id)}/${action}`, {}, options);

export const uploadWorkspaceAttachment = (_scope, body, options) => postJson('/api/workspace/chat/attachments', body, options);
export const workspaceAttachmentUrl = (_scope, id) => `/api/workspace/chat/attachments/${id}`;

export const workspaceApi = {
  getWorkspaceConversation,
  sendWorkspaceMessage,
  createEmptyWorkspaceProject,
  getWorkspaceEntry,
  changeWorkspaceEntry,
};
