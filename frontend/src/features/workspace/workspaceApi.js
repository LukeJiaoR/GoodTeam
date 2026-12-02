import { postJson, requestJson } from '../../lib/api/client';

export const getWorkspaceConversation = ({ signal } = {}) => requestJson('/api/workspace/chat', {
  signal,
  cache: 'no-store',
});

export const getManagerProfile = options => requestJson('/api/workspace/manager-profile', { cache: 'no-store', ...options });
export const saveManagerProfile = body => postJson('/api/workspace/manager-profile', body);

export const sendWorkspaceMessage = (body, options) => postJson('/api/workspace/chat/messages', body, options);

export const createEmptyWorkspaceProject = (body, options) => postJson('/api/workspace/projects', body, options);
const entryPath = id => `/api/workspace/projects/${encodeURIComponent(id)}`;
export const getWorkspaceEntry = (id, options) => requestJson(entryPath(id), { cache: 'no-store', ...options });
export const changeWorkspaceEntry = (id, action, options) => postJson(`${entryPath(id)}/${action}`, {}, options);

export const uploadWorkspaceAttachment = (_scope, body, options) => postJson('/api/workspace/chat/attachments', body, options);
export const workspaceAttachmentUrl = (_scope, id) => `/api/workspace/chat/attachments/${id}`;

export const workspaceApi = {
  getWorkspaceConversation,
  getManagerProfile,
  saveManagerProfile,
  sendWorkspaceMessage,
  createEmptyWorkspaceProject,
  getWorkspaceEntry,
  changeWorkspaceEntry,
};
