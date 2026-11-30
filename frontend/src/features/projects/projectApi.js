/**
 * [INPUT]: 项目标识、目录与共享的 JSON 客户端。
 * [OUTPUT]: 查询、导入和移除项目的 API 请求。
 * [POS]: 项目目录与项目侧栏共用的登记 API。
 * [PROTOCOL]: Update this header on change, then check AGENTS.md
 */
import { postJson } from '../../lib/api/client';
import { getProjects } from '../../lib/api/globalApi';

export const listProjects = getProjects;

export const importProject = ({ root }) => postJson('/api/projects/import', { root });

export const removeProject = ({ project_key, root }) => postJson(
  `/api/projects/${encodeURIComponent(project_key)}/remove`, { root },
);

export const projectApi = {
  listProjects,
  importProject,
  removeProject,
};
