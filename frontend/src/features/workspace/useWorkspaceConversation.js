import { useCallback, useEffect, useRef, useState } from 'react';
import { workspaceApi } from './workspaceApi';

const DRAFT_KEY = 'goodteam:workspace-pending-message';
const GIT_IN_PROGRESS = new Set(['starting', 'cloning', 'verifying']);

function storageDraft(value) {
  try {
    if (value === undefined) return JSON.parse(sessionStorage.getItem(DRAFT_KEY));
    if (value) sessionStorage.setItem(DRAFT_KEY, JSON.stringify(value));
    else sessionStorage.removeItem(DRAFT_KEY);
  } catch { /* A tab without storage can still use its current draft. */ }
  return null;
}

function newId(prefix) {
  const value = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `${prefix}-${value}`;
}

export default function useWorkspaceConversation({ api = workspaceApi } = {}) {
  const [snapshot, setSnapshot] = useState({ data: null, error: null, status: 'loading' });
  const [busy, setBusy] = useState('');
  const [git, setGit] = useState(null);
  const [gitError, setGitError] = useState(null);
  const generation = useRef(0);
  const pendingMessage = useRef(storageDraft());
  const pendingEntry = useRef(null);

  const refresh = useCallback(async ({ signal, quiet = false } = {}) => {
    const requestGeneration = ++generation.current;
    if (!quiet) setSnapshot(current => ({ ...current, status: current.data ? 'refreshing' : 'loading' }));
    try {
      const data = await api.getWorkspaceConversation({ signal });
      if (signal?.aborted || requestGeneration !== generation.current) return null;
      setSnapshot({ data, error: null, status: 'ready' });
      return data;
    } catch (error) {
      if (signal?.aborted || error?.name === 'AbortError') return null;
      if (requestGeneration !== generation.current) return null;
      setSnapshot(current => ({ data: current.data, error, status: current.data ? 'stale' : 'error' }));
      return null;
    }
  }, [api]);

  useEffect(() => {
    const controller = new AbortController();
    void refresh({ signal: controller.signal });
    return () => {
      generation.current += 1;
      controller.abort();
    };
  }, [refresh]);

  const send = useCallback(async (text, attachments = []) => {
    const content = String(text || '').trim();
    if (!content || busy) return false;
    const messageId = pendingMessage.current?.text === content
      && JSON.stringify(pendingMessage.current?.attachments || []) === JSON.stringify(attachments)
      ? pendingMessage.current.id
      : newId('workspace-message');
    pendingMessage.current = { text: content, id: messageId, attachments };
    storageDraft(pendingMessage.current);
    setBusy('message');
    try {
      const result = await api.sendWorkspaceMessage({ message_id: messageId, text: content, attachments });
      pendingMessage.current = null;
      storageDraft(null);
      setSnapshot({ data: result.session, error: null, status: 'ready' });
      return result;
    } catch (error) {
      await refresh({ quiet: true });
      setSnapshot(current => ({ ...current, error, status: current.data ? 'stale' : 'error' }));
      throw error;
    } finally {
      setBusy('');
    }
  }, [api, busy, refresh]);

  const createEmptyProject = useCallback(async ({ parent, name, displayName, sourceMessageIds, startMessageId = '' }) => {
    if (busy) return false;
    const signature = JSON.stringify([parent, name, displayName, sourceMessageIds, startMessageId]);
    const recorded = Object.values(snapshot.data?.entry_operations || {}).find(item =>
      item.parent === parent && item.name === name && item.display_name === displayName
      && (item.start_message_id || '') === startMessageId
      && JSON.stringify(item.source_message_ids) === JSON.stringify(sourceMessageIds));
    const operationId = pendingEntry.current?.signature === signature
      ? pendingEntry.current.id
      : recorded?.operation_id || newId('workspace-entry');
    pendingEntry.current = { signature, id: operationId };
    setBusy('create_project');
    try {
      const result = await api.createEmptyWorkspaceProject({
        operation_id: operationId,
        parent,
        name,
        display_name: displayName,
        source_message_ids: sourceMessageIds,
        start_message_id: startMessageId,
      });
      pendingEntry.current = null;
      setSnapshot({ data: result.session, error: null, status: 'ready' });
      return result;
    } catch (error) {
      setSnapshot(current => ({ ...current, error, status: current.data ? 'stale' : 'error' }));
      throw error;
    } finally {
      setBusy('');
    }
  }, [api, busy, snapshot.data]);

  const gitId = git?.operation?.operation_id;
  const gitStatus = git?.clone?.status;
  const recordedGit = Object.values(snapshot.data?.entry_operations || {})
    .filter(operation => operation.kind === 'clone_git_project' && operation.status !== 'completed')
    .sort((first, second) => second.created_at.localeCompare(first.created_at))[0];
  const recordedGitId = recordedGit?.operation_id;
  useEffect(() => {
    if (!recordedGitId || gitId === recordedGitId) return undefined;
    const controller = new AbortController();
    api.getWorkspaceEntry(recordedGitId, { signal: controller.signal }).then(result => {
      if (!controller.signal.aborted) {
        setGit(result);
        setGitError(null);
      }
    }).catch(error => {
      if (!controller.signal.aborted) setGitError(error);
    });
    return () => controller.abort();
  }, [api, gitId, recordedGitId]);

  useEffect(() => {
    if (!gitId || !GIT_IN_PROGRESS.has(gitStatus)) return undefined;
    const controller = new AbortController();
    let timer;
    const poll = () => {
      timer = setTimeout(async () => {
        try {
          const result = await api.getWorkspaceEntry(gitId, { signal: controller.signal });
          if (controller.signal.aborted) return;
          setGit(current => current?.operation?.operation_id === gitId ? result : current);
          setGitError(null);
          if (GIT_IN_PROGRESS.has(result.clone?.status)) poll();
        } catch (error) {
          if (controller.signal.aborted) return;
          setGitError(error);
          poll();
        }
      }, 750);
    };
    poll();
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [api, gitId, gitStatus]);

  const importProject = useCallback(async (fields) => {
    if (busy) return false;
    const signature = JSON.stringify(fields);
    const operationId = pendingEntry.current?.signature === signature
      ? pendingEntry.current.id : newId('workspace-entry');
    pendingEntry.current = { signature, id: operationId };
    setBusy('create_project');
    try {
      const result = await api.createEmptyWorkspaceProject({ operation_id: operationId, ...fields });
      pendingEntry.current = null;
      if (result.clone) {
        setGit(result);
        setGitError(null);
      }
      setSnapshot({ data: result.session, error: null, status: 'ready' });
      return result;
    } finally {
      setBusy('');
    }
  }, [api, busy]);

  const changeGit = useCallback(async (id, action) => {
    if (busy) return false;
    setBusy('clone_action');
    setGitError(null);
    try {
      const result = await api.changeWorkspaceEntry(id, action);
      setGit(result);
      setSnapshot({ data: result.session, error: null, status: 'ready' });
      return result;
    } catch (error) {
      setGitError(error);
      return null;
    } finally {
      setBusy('');
    }
  }, [api, busy]);

  return {
    data: snapshot.data,
    error: snapshot.error,
    status: snapshot.status,
    busy,
    pendingText: pendingMessage.current?.text || '',
    refresh,
    send,
    createEmptyProject,
    importProject,
    git,
    gitError,
    changeGit,
  };
}
