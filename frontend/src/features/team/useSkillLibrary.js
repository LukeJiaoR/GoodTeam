/**
 * [INPUT]: Team 的 Skill 库读取 API。
 * [OUTPUT]: 当次读取的独立状态、同一 API 最近成功的列表与重新加载入口。
 * [POS]: Skill 库和角色绑定弹窗共用的读取逻辑。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import useApiSnapshot from '../../hooks/useApiSnapshot';

const EMPTY_SKILLS = [];

async function readSkills(api, signal) {
  const payload = await api.getSkillLibrary({ signal });
  if (!Array.isArray(payload?.skills)) throw Object.assign(new Error(), { code: 'invalid_response' });
  return payload.skills;
}

export default function useSkillLibrary(api) {
  const { data, loading, error, refresh } = useApiSnapshot(api, readSkills);
  return { reload: refresh, loading, ready: !loading && !error, error, skills: data ?? EMPTY_SKILLS, hasSnapshot: data !== null };
}
