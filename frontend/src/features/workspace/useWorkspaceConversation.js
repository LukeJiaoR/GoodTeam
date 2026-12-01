import { useCallback, useEffect, useRef, useState } from 'react';
import { workspaceApi } from './workspaceApi';

const DRAFT_KEY = 'goodteam:workspace-pending-message';
const EMPTY_ENTRY_KEY = 'goodteam:workspace-pending-empty-project';
const GIT_IN_PROGRESS = new Set(['starting', 'cloning', 'verifying']);

function tabStorage(key, value) {
  try {
    if (value === undefined) return JSON.parse(sessionStorage.getItem(key));
    if (value) sessionStorage.setItem(key, JSON.stringify(value));
    else sessionStorage.removeItem(key);
  } catch { /* A tab without storage can still use its current state. */ }
  return null;
}

function newId(prefix) {
  const value = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `${prefix}-${value}`;
}

function emptyProjectFields({ parent, name, display_name, source_message_ids, start_message_id = '' }) {
  return { parent, name, display_name, source_message_ids, start_message_id };
}

export default function useWorkspaceConversation({ api = workspaceApi } = {}) {
  const [snapshot, setSnapshot] = useState({ data: null, error: null, status: 'loading' });
  const [busy, setBusy] = useState('');
  const [git, setGit] = useState(null);
  const [gitError, setGitError] = useState(null);
  const generation = useRef(0);
  const pendingMessage = useRef(tabStorage(DRAFT_KEY));
  const [savedEmptyEntry, setSavedEmptyEntry] = useState(() => tabStorage(EMPTY_ENTRY_KEY));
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
    tabStorage(DRAFT_KEY, pendingMessage.current);
    setBusy('message');
    try {
      const result = await api.sendWorkspaceMessage({ message_id: messageId, text: content, attachments });
      pendingMessage.current = null;
      tabStorage(DRAFT_KEY, null);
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

  const sessionId = snapshot.data?.session_id;
  const tabEntry = savedEmptyEntry?.sessionId === sessionId ? savedEmptyEntry : null;
  const emptyOperations = Object.values(snapshot.data?.entry_operations || {})
    .filter(operation => (operation.kind ?? 'create_empty_project') === 'create_empty_project');
  const interrupted = emptyOperations
    .filter(operation => operation.status === 'directory_created' ||
      (operation.status === 'completed' && operation.start_message_id && !operation.start_request_accepted))
    .sort((first, second) => second.updated_at.localeCompare(first.updated_at))[0];
  const fromReceipt = operation => ({
    sessionId,
    request: { operation_id: operation.operation_id, ...emptyProjectFields(operation) },
  });
  const emptyEntry = tabEntry || (interrupted ? fromReceipt(interrupted) : null);

  const submitEmptyProject = useCallback(async entry => {
    if (busy || !sessionId) return false;
    setSavedEmptyEntry(entry);
    tabStorage(EMPTY_ENTRY_KEY, entry);
    setBusy('create_project');
    try {
      const result = await api.createEmptyWorkspaceProject(entry.request);
      setSavedEmptyEntry(null);
      tabStorage(EMPTY_ENTRY_KEY, null);
      setSnapshot({ data: result.session, error: null, status: 'ready' });
      return result;
    } finally {
      setBusy('');
    }
  }, [api, busy, sessionId]);

  const createEmptyProject = ({ parent, name, displayName, sourceMessageIds, startMessageId = '' }) => {
    const fields = { parent, name, display_name: displayName,
      source_message_ids: sourceMessageIds, start_message_id: startMessageId };
    const matches = request => JSON.stringify(emptyProjectFields(request)) === JSON.stringify(fields);
    if (tabEntry && matches(tabEntry.request)) return submitEmptyProject(tabEntry);
    const recorded = emptyOperations.find(matches);
    if (recorded) return submitEmptyProject(fromReceipt(recorded));
    return submitEmptyProject({ sessionId, request: { operation_id: newId('workspace-entry'), ...fields } });
  };
  const resumeEmptyProject = () => emptyEntry && submitEmptyProject(emptyEntry);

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
    pendingEmptyProjectName: emptyEntry?.request.display_name,
    resumeEmptyProject,
    importProject,
    git,
    gitError,
    changeGit,
  };
}
