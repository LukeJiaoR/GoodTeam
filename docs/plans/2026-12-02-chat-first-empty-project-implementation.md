# 从首屏聊天进入空项目

日期为 2026 年 12 月 2 日（Asia/Singapore）。[产品范围和验收](2026-12-01-chat-first-project-entry.md) · [Issue #778](https://github.com/LukeJiaoR/GoodTeam/issues/778)

打开 GoodTeam 时可以先和 Bot 讨论需求。首屏在独立的原生 Codex 会话里提供回复，复用设置中保存的 Codex 连接或可用的原生登录。模型可以建议开项目。用户选定目录和原话后，宿主创建实际空目录并调用现有项目登记服务。页面随后打开该项目的 Work。

| 用途 | 入口 |
| --- | --- |
| 读取首屏会话及本次可引用消息 | `GET /api/workspace/chat` |
| 保存消息并等待模型回复 | `POST /api/workspace/chat/messages`，包含 `message_id`、`text` 和可选的附件 ID |
| 保存首屏附件 | `POST /api/workspace/chat/attachments` |
| 创建或恢复空项目登记 | `POST /api/workspace/projects`，包含 `operation_id`、`parent`、`name` 与 `source_message_ids`，并可附上 `start_message_id` |
| 接入服务和绑定 | `WorkspaceProjectEntryService` 与 `TaskAssistantSessionStore.bind_workspace_sources` |

所有首屏 API 要求本机同源访问。原生运行目录和 Codex 配置独立于项目，动态工具为空。操作回执绑定父目录和目标目录的文件身份，可重试登记。遇到同名目录或原目录被替换时停止操作。

用户也可以在建项表单明确选择创建并开始，宿主会把本轮选中的原话以固定请求身份交给项目 Manager。用户选中的原始消息在项目会话中显示为历史引用，附件按项目作用域重新保存。项目 Manager 从已接收的项目请求获取授权。它可以使用例如“开始”这样的指令，并参考这次接续的历史需求。原任务卡、批次和 Worker 输入继续采用同一派工路径，任务证据单独记录相关历史消息的原始 ID 和正文。本地目录、Git 和已有项目入口可以复用同一历史绑定。

独立 Chromium 验收已观察到原生模型两轮回复、刷新后的消息记录、空项目创建、同名操作重试与接受“开始”后的第一轮真实派工。最终切片和下一轮迭代的验收结果见 [实现 PR #782](https://github.com/LukeJiaoR/GoodTeam/pull/782) 与关联 Issue。
