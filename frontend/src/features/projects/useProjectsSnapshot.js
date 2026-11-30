import { useEffect } from 'react';
import useApiSnapshot from '../../hooks/useApiSnapshot';
import { normalizeProjectsPayload } from './projectList';

const refreshListeners = new Map();

// Invalidate mounted consumers of this API only; each keeps its existing
// abort, stale-data and retry behavior rather than sharing mutable snapshots.
export function notifyProjectsChanged(api) {
  refreshListeners.get(api)?.forEach(refresh => refresh());
}

async function readProjects(api, signal) {
  return normalizeProjectsPayload(await api.listProjects({ signal }));
}

export default function useProjectsSnapshot(api) {
  const { data, loading, error, refresh } = useApiSnapshot(api, readProjects);
  let status = 'ready';
  if (loading) status = data ? 'refreshing' : 'loading';
  else if (error) status = data ? 'stale' : 'error';
  useEffect(() => {
    const listeners = refreshListeners.get(api) || new Set();
    listeners.add(refresh);
    refreshListeners.set(api, listeners);
    return () => {
      listeners.delete(refresh);
      if (!listeners.size) refreshListeners.delete(api);
    };
  }, [api, refresh]);
  return { projects: data ?? [], status, error, refresh };
}
