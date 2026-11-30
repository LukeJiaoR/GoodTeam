/**
 * [INPUT]: Team 的 Skill 库读取 API。
 * [OUTPUT]: 当前请求状态、同一 API 最近成功的列表与重新加载入口。
 * [POS]: Skill 库和角色绑定弹窗共用的读取逻辑。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { useEffect, useReducer, useState } from 'react';

const EMPTY_SKILLS = [];

export default function useSkillLibrary(api) {
  const [attempt, reload] = useReducer((previous) => previous + 1, 0);
  const [result, setResult] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    async function read() {
      try {
        const payload = await api.getSkillLibrary({ signal: controller.signal });
        if (controller.signal.aborted) return;
        if (!Array.isArray(payload?.skills)) throw Object.assign(new Error(), { code: 'invalid_response' });
        setResult({ api, attempt, skills: payload.skills, error: null });
      } catch (error) {
        if (!controller.signal.aborted) {
          setResult((previous) => ({
            api, attempt, error: error || {}, skills: previous?.api === api ? previous.skills : null,
          }));
        }
      }
    }
    read();
    return () => controller.abort();
  }, [api, attempt]);

  const snapshot = result?.api === api ? result : null;
  const loading = snapshot?.attempt !== attempt;
  return {
    reload, loading, ready: !loading && !snapshot.error,
    error: loading ? null : snapshot.error,
    skills: snapshot?.skills ?? EMPTY_SKILLS, hasSnapshot: Array.isArray(snapshot?.skills),
  };
}
