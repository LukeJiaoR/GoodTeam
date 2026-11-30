import { useLayoutEffect, useMemo, useReducer, useState } from 'react';

// Returning to the same API starts a distinct read. Previous data may be
// displayed while refreshing, but only the current request can become ready.
export default function useApiSnapshot(source, read) {
  const [attempt, refresh] = useReducer(value => value + 1, 0);
  const request = useMemo(() => ({ source, read, attempt }), [source, read, attempt]);
  const [result, setResult] = useState(null);

  useLayoutEffect(() => {
    const controller = new AbortController();
    async function load() {
      try {
        const data = await request.read(request.source, controller.signal);
        if (!controller.signal.aborted) setResult({ request, data, error: null });
      } catch (error) {
        if (!controller.signal.aborted) {
          setResult(previous => ({
            request, error: error || new Error('Request failed'),
            data: previous?.request.source === request.source && previous?.request.read === request.read ? previous.data : null,
          }));
        }
      }
    }
    void load();
    return () => controller.abort();
  }, [request]);

  const snapshot = result?.request.source === source && result?.request.read === read ? result : null;
  const loading = snapshot?.request !== request;
  return { data: snapshot?.data ?? null, error: loading ? null : snapshot.error, loading, refresh };
}
