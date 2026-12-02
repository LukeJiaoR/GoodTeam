# team/

> L2 | Parent: [AGENTS.md](../../../../AGENTS.md)

AGENTS.md: 记录 Team 模块的成员与职责。
AssistantRuntimePanel.jsx: 从工作台打开并保存任务助手配置。
AssistantRuntimePanel.test.jsx: 验证任务助手配置的编辑、保存与刷新。
BatchWorkerDialog.jsx: 为单个角色或已选角色提交运行配置。
ResponsibilityGroup.jsx: 展开职责组并提供角色数量与可选的组配置入口。
RoleSkillsDialog.jsx: 为项目角色选择并保存 Skill 绑定。
RoleSkillsDialog.test.jsx: 验证版本选择与草稿打开时的绑定、团队修订号。
RuntimeFields.jsx: 根据目录和运行规则显示模型与推理深度字段。
SkillLibraryPanel.jsx: 查询 Skill 库并导入本地 Skill。
TeamDialogFrame.jsx: 共用 Team 对话框外框、标题及关闭按钮，由调用方决定忙碌时能否关闭。
TeamDialogFrame.test.jsx: 核对外框焦点、关闭策略和表单提交。
TeamPage.jsx: 团队页与项目设置共用角色和 Worker 配置，切换项目时关闭原项目的草稿与历史，并取消历史读取。
TeamPage.test.jsx: 验证跨项目历史隔离与权限设置的显式提交。
WorkerDialog.jsx: 创建 Worker 或编辑 Worker 与任务助手的运行配置，复用 Worker 名称字段。
WorkerPermissionsDialog.jsx: 在打开时的 Team 修订上配置项目默认或角色的 Codex 运行权限。
batchWorkerPlan.vitest.js: 验证角色配置命令的目标范围与字段。
catalogState.js: 合并单个执行器的目录响应与刷新状态。
catalogState.vitest.js: 验证目录更新时保留可用的模型数据。
runtimeOptions.vitest.js: 验证模型选择与推理深度联动。
saveAssistantRuntime.js: 保存任务助手配置并汇报连接验证结果。
team.css: 定义角色配置、Worker 管理和共享对话框样式。
teamModel.js: 将 Team API 快照投影为名册、Skill 绑定与编辑命令。
useAgentCatalog.js: 按当前执行器加载模型目录，在页面内复用响应。
useSkillLibrary.js: 供 Skill 库和角色绑定读取、刷新和丢弃过期响应。
useSkillLibrary.test.jsx: 验证刷新失败后保留旧列表，往返切换来源时等待本次响应。
useTeamDialog.js: 隔离背景并恢复焦点，与项目导入对话框共用键盘操作。

[PROTOCOL]: Update this header on change, then check AGENTS.md
