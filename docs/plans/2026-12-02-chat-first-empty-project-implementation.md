# 首个实现切片：先聊天再创建空项目

日期：2026-12-02（Asia/Singapore）。实现分支：`codex/778-chat-first-empty-project`。关联 Issue：[#778](https://github.com/LukeJiaoR/GoodTeam/issues/778)。

## 项目级结果

打开 GoodTeam 后，用户可以在没有项目的工作空间会话中讨论需求。选定空项目起点后，GoodTeam 创建真实目录、登记已有项目服务，并把选中的原始消息接续到项目 Task Assistant。项目创建本身不会创建业务任务或派发 Worker。

## 共用入口

| 用途 | 入口 |
| --- | --- |
| 读取工作空间会话 | `GET /api/workspace/chat` |
| 保存工作空间消息 | `POST /api/workspace/chat/messages`，正文包含 `message_id` 与 `text` |
| 创建或恢复空项目登记 | `POST /api/workspace/projects`，正文包含 `operation_id`、`parent`、`name` 与 `source_message_ids` |
| 业务实现 | `WorkspaceProjectEntryService.send_message` 与 `create_empty_project` |
| 工作空间持久化 | `WorkspaceConversationStore`，状态位于 `state/workspace-conversation.json` |
| 项目来源绑定 | `TaskAssistantSessionStore.append_message(..., source=...)` 与 `workspace_binding` |

同一个 `operation_id` 会恢复创建目录、项目登记和来源绑定，重放不会重复建目录、登记或追加同一条绑定事件。没有该操作回执的同名目录会返回冲突并保留原目录。

## 第二个实现会话的接入点

Git clone、本地目录导入和已有项目重入继续复用 `POST /api/projects/import` 与现有 `project_import.import_project`。第二个切片可以在 `WorkspaceProjectEntryService` 增加同级入口，复用 `WorkspaceConversationStore.begin_entry/update_entry` 的操作回执格式，然后调用原项目登记服务。不要在工作空间会话中创建任务账或新的 Worker dispatcher。

项目建立后，`workspace_binding` 保留 `workspace_session_id`、`operation_id`、原始 `source_message_ids`、顺序和绑定时间。项目 Manager 仍通过现有 `/api/projects/<key>/task-assistant/messages` 接收后续输入，Task Assistant 的 intake 会从项目时间线读取这些原始消息。明确的“开始”输入会把绑定状态更新为 `started`，请求幂等性仍由原 `assistant_requests` 负责。

## 验证

- `PYTHONPATH=src uv run --project . --with pytest pytest -q tests/test_workspace_entry.py`
- `npm --prefix frontend run test:unit -- src/features/workspace/WorkspaceChatPage.test.jsx`
- `npm --prefix frontend run lint`
- `npm --prefix frontend run build`

这些检查覆盖工作空间消息持久化、空目录创建、同一操作重放、目录冲突、原始消息来源绑定和首屏聊天交互。模型调用、远程 Git 鉴权、真实 Worker 委派与从首屏到第二轮交付的浏览器验收仍待隔离真实环境验证。GitHub Actions CI 依仓库决定保持暂停。
