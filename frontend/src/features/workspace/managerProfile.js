import { createContext, useContext, useEffect, useState } from 'react';
import { workspaceApi } from './workspaceApi';

const empty = { display_name: '', username: '' };
export const ManagerProfileContext = createContext({ profile: empty });

export function useManagerProfile() {
  return useContext(ManagerProfileContext);
}

export function useManagerProfileState(enabled) {
  const [profile, setProfile] = useState(empty);
  const [status, setStatus] = useState('loading');
  const shouldLoad = enabled && status === 'loading';
  useEffect(() => {
    if (!shouldLoad) return undefined;
    const controller = new AbortController();
    workspaceApi.getManagerProfile({ signal: controller.signal }).then(next => {
      if (!controller.signal.aborted) {
        setProfile(next);
        setStatus('ready');
      }
    }).catch(() => {
      if (!controller.signal.aborted) setStatus('error');
    });
    return () => controller.abort();
  }, [shouldLoad]);

  const retry = () => setStatus('loading');
  const save = async fields => {
    const next = await workspaceApi.saveManagerProfile(fields);
    setProfile(next);
    return next;
  };
  return { profile, status, retry, save };
}
