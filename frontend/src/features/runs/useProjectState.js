import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { runApi } from './runApi';

const POLL_MS = 5_000;
const EMPTY_SNAPSHOT = { projectKey: '', data: null, error: null, status: 'loading' };
const snapshotFor = (snapshot, projectKey) => snapshot.projectKey === projectKey ? snapshot : EMPTY_SNAPSHOT;

export default function useProjectState(projectKey, { api = runApi, poll = true } = {}) {
  const [snapshot, setSnapshot] = useState(EMPTY_SNAPSHOT);
  const generation = useRef(0);
  const pendingRequest = useRef(0);
  const activeProjectKey = useRef(projectKey);
  const apiRef = useRef(api);
  useLayoutEffect(() => {
    if (activeProjectKey.current !== projectKey) generation.current += 1;
    activeProjectKey.current = projectKey;
    apiRef.current = api;
  }, [api, projectKey]);
  const { data, error, status } = snapshotFor(snapshot, projectKey);

  const refresh = useCallback(async ({ signal, quiet = false } = {}) => {
    if (projectKey !== activeProjectKey.current) return null;
    const requestGeneration = ++generation.current;
    const isCurrent = () => !signal?.aborted && requestGeneration === generation.current
      && projectKey === activeProjectKey.current;
    pendingRequest.current = requestGeneration;
    if (!quiet) {
      setSnapshot(current => {
        const previous = snapshotFor(current, projectKey);
        return { ...previous, projectKey, status: previous.data ? previous.status : 'loading' };
      });
    }
    try {
      const payload = await apiRef.current.getProjectState(projectKey, { signal, goalLimit: 1 });
      if (!isCurrent()) return null;
      setSnapshot({ projectKey, data: payload, error: null, status: 'ready' });
      return payload;
    } catch (caught) {
      if (!isCurrent() || caught?.name === 'AbortError') return null;
      setSnapshot((current) => {
        const { data } = snapshotFor(current, projectKey);
        return { projectKey, data, error: caught, status: data ? 'stale' : 'error' };
      });
      return null;
    } finally {
      if (pendingRequest.current === requestGeneration) pendingRequest.current = 0;
    }
  }, [projectKey]);

  useEffect(() => {
    const controller = new AbortController();
    let active = true;
    queueMicrotask(() => {
      if (active) void refresh({ signal: controller.signal });
    });
    return () => {
      active = false;
      generation.current += 1;
      controller.abort();
    };
  }, [projectKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const refreshInBackground = useCallback(signal => {
    if (!globalThis.document?.hidden && !pendingRequest.current) {
      void refresh({ signal, quiet: true });
    }
  }, [refresh]);

  // A hidden tab still owns its polling lifecycle. A response can arrive while
  // it is hidden; visibility must not decide whether future polling exists.
  const hasLiveWork = Boolean(data?.active_run || data?.project_assistant || data?.task_assistant_session)
    || data?.team_workspace?.mission?.source === 'task_assistant';
  useEffect(() => {
    if (!poll || !hasLiveWork) return undefined;
    const controller = new AbortController();
    const timer = globalThis.setInterval(() => refreshInBackground(controller.signal), POLL_MS);
    return () => {
      globalThis.clearInterval(timer);
      controller.abort();
    };
  }, [hasLiveWork, poll, refreshInBackground]);

  useEffect(() => {
    if (!poll || !globalThis.document) return undefined;
    const controller = new AbortController();
    // Refresh idle projects too: work may have started while the user was away.
    const resume = () => refreshInBackground(controller.signal);
    document.addEventListener('visibilitychange', resume);
    return () => {
      document.removeEventListener('visibilitychange', resume);
      controller.abort();
    };
  }, [poll, refreshInBackground]);

  return { data, error, refresh, status };
}
