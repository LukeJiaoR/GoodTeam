# projects/

> L2 | Parent: [AGENTS.md](../../../../AGENTS.md)

AGENTS.md: 记录项目目录的成员与职责。
ProjectsPage.jsx: 显示项目目录与待处理事项，调用登记 API 导入或移除项目。
LoadProjectPanel.jsx: 选择本地目录并提交导入。新建文件夹使用独立表单。
GitRecoveryPanel.jsx: 在项目准备阶段核对要纳入初始提交的文件。
GitCloneStatus.jsx: 显示克隆回执中的来源、目录、分支、提交和进展，并将停止或重试绑定到原请求。
GitCloneStatus.test.jsx: 验证实测进度、克隆结果和原请求的恢复操作。
gitRecoveryApi.js: 提交初始 Git 恢复请求。
RepositoryOverview.jsx: 展开当前及历史仓库概况格式，按类别显示发现的命令。
ProjectAttentionOverview.jsx: 在目录汇总需处理的项目事项。
ProjectAttentionFocus.jsx: 根据来源标识定位项目页面中的待处理事项。
projectAttention.js: 校验待处理事项并生成项目导航目标。
projectAttention.css: 定义跨项目待处理事项与定位提示的样式。
projectAttention.vitest.js: 验证待处理事项的校验与导航。
projectBrowse.js: 按 URL 查询与状态筛选项目快照。
projectList.js: 校验项目列表响应与状态字段。
projectPresentation.js: 把项目错误和恢复标识映射到界面文案与操作。
projectApi.js: 通过共享 JSON 客户端查询、导入和移除项目。
useProjectsSnapshot.js: 保留列表、刷新状态和故障原因，在登记变更后通知目录与侧栏。
ProjectsPage.search.test.jsx: 验证目录搜索和 URL 筛选。

[PROTOCOL]: Update this header on change, then check AGENTS.md
