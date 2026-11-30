/**
 * [INPUT]: Team 的 Skill 库读取 API。
 * [OUTPUT]: 当次读取的独立状态、同一 API 最近成功的列表与重新加载入口。
 * [POS]: Skill 库和角色绑定弹窗共用的读取逻辑。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { useEffect, useMemo, useReducer, useState } from 'react';

const EMPTY_SKILLS = [];

export default function useSkillLibrary(api) {
  const [attempt, reload] = useReducer((previous) => previous + 1, 0);
  const request = useMemo(() => ({ api, attempt }), [api, attempt]);
  const [result, setResult] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    async function read() {
      try {
        const payload = await request.api.getSkillLibrary({ signal: controller.signal });
        if (controller.signal.aborted) return;
        if (!Array.isArray(payload?.skills)) throw Object.assign(new Error(), { code: 'invalid_response' });
        setResult({ request, skills: payload.skills, error: null });
      } catch (error) {
        if (!controller.signal.aborted) {
          setResult((previous) => ({
            request, error: error || {}, skills: previous && previous.request.api === request.api ? previous.skills : null,
          }));
        }
      }
    }
    read();
    return () => controller.abort();
  }, [request]);

  const snapshot = result?.request.api === api ? result : null;
  const loading = snapshot?.request !== request;
  return {
    reload, loading, ready: !loading && !snapshot.error,
    error: loading ? null : snapshot.error,
    skills: snapshot?.skills ?? EMPTY_SKILLS, hasSnapshot: Array.isArray(snapshot?.skills),
  };
}
