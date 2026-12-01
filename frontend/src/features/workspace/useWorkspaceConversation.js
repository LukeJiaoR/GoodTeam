import { useCallback, useEffect, useRef, useState } from 'react';
import { workspaceApi } from './workspaceApi';

function newId(prefix) {
  const value = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  return `${prefix}-${value}`;
}

export default function useWorkspaceConversation({ api = workspaceApi } = {}) {
  const [snapshot, setSnapshot] = useState({ data: null, error: null, status: 'loading' });
  const [busy, setBusy] = useState('');
  const generation = useRef(0);
  const pendingMessage = useRef(null);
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

  const send = useCallback(async (text) => {
    const content = String(text || '').trim();
    if (!content || busy) return false;
    const messageId = pendingMessage.current?.text === content
      ? pendingMessage.current.id
      : newId('workspace-message');
    pendingMessage.current = { text: content, id: messageId };
    setBusy('message');
    try {
      const result = await api.sendWorkspaceMessage({ message_id: messageId, text: content });
      pendingMessage.current = null;
      setSnapshot({ data: result.session, error: null, status: 'ready' });
      return result;
    } catch (error) {
      setSnapshot(current => ({ ...current, error, status: current.data ? 'stale' : 'error' }));
      throw error;
    } finally {
      setBusy('');
    }
  }, [api, busy]);

  const createEmptyProject = useCallback(async ({ parent, name, displayName, sourceMessageIds }) => {
    if (busy) return false;
    const signature = JSON.stringify([parent, name, displayName, sourceMessageIds]);
    const operationId = pendingEntry.current?.signature === signature
      ? pendingEntry.current.id
      : newId('workspace-entry');
    pendingEntry.current = { signature, id: operationId };
    setBusy('create_project');
    try {
      const result = await api.createEmptyWorkspaceProject({
        operation_id: operationId,
        parent,
        name,
        display_name: displayName,
        source_message_ids: sourceMessageIds,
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
  }, [api, busy]);

  return {
    data: snapshot.data,
    error: snapshot.error,
    status: snapshot.status,
    busy,
    refresh,
    send,
    createEmptyProject,
  };
}
