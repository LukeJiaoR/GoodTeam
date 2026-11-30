# GoodTeam 项目迭代 UML

从 Work 页面点一次「确认」会创建几张任务卡？Worker 返回成功后，谁能把任务标成完成？先看整个项目的组件关系，再沿一个已导入的本地项目追踪任务。字段名和状态值与持久化记录一致。

## 项目组件概览

```mermaid
flowchart TB
    UI["Projects · Work · Team · Knowledge"] --> HTTP["Dashboard HTTP"]
    HTTP -.->|项目快照与 Goal 历史| SidePane["Work 的 Worker 状态与历史交付侧栏"]
    HTTP --> Setup["项目登记、就绪与团队配置"]
    Setup -->|读取可见项目与移除记录| Registry["ProjectRegistry"]
    Setup -->|一组团队命令| Team["TeamControlPlaneStore"]
    Team -->|同一 decision_id| Audit["团队变更事件"]
    Team -.->|角色、成员及其后端可用性| UI
    HTTP --> Manager["Manager 对话与选题"]
    HTTP -->|按原问题记录答复| Feedback["续跑会话中的问题与答复"]
    Feedback -.->|运行时判断的上下文| Manager
    HTTP --> Queue["Task Assistant 队列与批次"]
    HTTP -->|估算或确认生成| Context["项目理解缓存"]
    Sources["项目文档、浅层目录与代码签名"] -->|采集与核对来源| Context
    HTTP --> Knowledge["Knowledge 概况与记忆"]
    Setup -.->|仓库就绪步骤的概况产物| Knowledge
    Manager -->|按项目根目录身份只读查询| RepoView["根目录条目与 README 摘要"]
    Manager -->|任务提案| Queue
    Continuation["Goal 与项目续跑服务"] -->|已授权的任务| Queue
    Setup -.->|项目根目录、角色与运行配置| Queue
    Queue --> Pool["共享隔离 Worker 池"]
    Team -.->|角色绑定的版本与包摘要| SkillLock["任务 Skill 锁"]
    Queue -->|按派工轨道捕获| SkillLock
    SkillLock -->|Worker 按作业读取快照| Pool
    Pool -->|按原作业编号保存| MemoryReceipts["普通 Worker 的记忆收据"]
    Pool -->|作业结果与候选| Delivery["候选质量、评审与 Git 交付"]
    CLI["本地 CLI"] -->|配置候选检查与评审| Delivery
    HTTP -.->|查询历史 Issue 执行| Workbench["Review Workbench"]
    Workbench -->|回放 CI、PR 与评审观察| ExecLedger["Issue 执行账本"]
    Workbench -->|读取补丁与已存摘要| Patch["PR 差异文件"]
    Delivery -->|已验证交付| Continuation
```

项目列表按注册表的移除记录过滤本地配置。首次启动时可以发现本地项目。已有注册表损坏时返回 HTTP 503，项目页显示具体原因并允许重试。恢复后仍隐藏已移除的项目。在导入窗口里新建文件夹只会创建目录，选好路径并点击「加载项目」才提交导入。[项目发现与设置](../src/goodteam_os/web.py) · [注册表](../src/goodteam_os/project_registry.py) · [导入流程](../frontend/src/features/projects/LoadProjectPanel.jsx)

估算项目理解时会核对已有摘要和来源，读取本身不会重写缓存。确认生成时，用采集文档时读到的内容计算摘要，发布前再核对磁盘。新清单同时记录来源数量、理解正文和索引的摘要。来源清单被截断或文件内容发生变化后，下次估算会提示重新生成。[仓库采集](../src/goodteam_os/repository_context.py) · [项目理解缓存](../src/goodteam_os/context.py) · [新旧清单用例](../tests/test_context_freshness.py)

Knowledge 页优先展示当前项目就绪记录里的仓库概况。若记录只标明理解步骤已完成，页面再取该步骤的产物。切换项目会取消先前的概况请求。Manager 在会话中查询仓库现状时，从绑定的根目录读取可见条目和 README 摘要。[知识页](../frontend/src/features/knowledge/KnowledgePage.jsx) · [Manager 工具](../src/goodteam_os/manager_tools.py)

项目创建和旧设置页共用角色配置写入逻辑。Manager 只有一个，可指定推理档位和附加提示词。普通 Worker 的实例数决定要建立多少个成员。Team 的一次读取对每种后端只探测一次，同一视图中的角色与成员共用该结果。再次读取时会重新探测。[项目配置](../src/goodteam_os/projects.py) · [Manager 创建与迁移用例](../tests/test_manager_runtime_config.py) · [角色可用性用例](../tests/test_role_runtime_source.py)

在 Team 编辑角色的自定义 Skill 时，编辑器等当前请求读到可用版本后才允许保存。请求携带打开草稿时的团队和绑定版本，显式刷新可更新这两个版本。需要捕获 Skill 的派工轨道会在任务启动时固定角色配置、Skill 版本和包摘要。Worker 快照引用这把任务锁，使用原方法重试时仍读取同一份配置。[角色编辑器](../frontend/src/features/team/RoleSkillsDialog.jsx) · [派工方法选择](../src/goodteam_os/dispatch_methods.py) · [任务锁与作业快照](../src/goodteam_os/skills/task_locks.py)

禁用角色会把该角色下活跃的 Worker 转为停用。角色事件记录发起人，每个成员的停用事件记录 `actor=system`、`cause=cascade`，沿用原决策编号与来源。旧项目首次迁移时，初始化事件共享迁移时间，每条事件有自己的编号。Team 历史按决策编号分组，关闭窗口或切换项目会取消该次读取。[Team 命令与审计](../src/goodteam_os/team_control_plane.py)

历史 Issue 执行按执行编号记录 CI、PR 和评审事件。文件存储和 PostgreSQL 均在同一把执行锁下查重、编号、追加。Review Workbench 读取 PR 差异时核对新记录里的 SHA-256，旧记录仍可读取。补丁丢失时，只有拿到与原摘要一致的内容才能恢复。项目迭代的派工和交付继续由上图中的 Task Assistant 批次记录。[执行账本](../src/goodteam_os/execution/ledger.py) · [补丁发布与恢复](../src/goodteam_os/execution/pr_diff.py) · [审核读取](../src/goodteam_os/execution/review_workbench_diff.py)

工作台从项目快照读取 Worker 状态，按需加载更早的 Goal 记录。侧栏标签切换只更新页面显示。[工作台侧栏](../frontend/src/features/runs/workspace/TeamWorkspace.jsx) · [项目快照与历史查询](../frontend/src/features/runs/runApi.js)

普通 Worker 在准备提示词、调用模型和写回记忆时，按原作业记录摘要与引用。Work 展示该作业的状态和所属批次的结果。历史失败模式可通过本地命令 `goodteam failure-patterns` 读取。[Worker 收据](../src/goodteam_os/memory_handoff.py) · [作业状态](../src/goodteam_os/team_workspace.py) · [历史失败报告](../src/goodteam_os/failure_patterns.py)

用户在 Work 问题板回答后，答复回执保存在提出问题的续跑会话里。问题板显示当前与历史问题，Manager 在批次运行期间就能读取本轮已核对的答复，后续工作仍使用原授权和预算。[问题与答复](../src/goodteam_os/project_human_feedback.py) · [运行时观察](../src/goodteam_os/project_running_observation.py)

Web 提供项目工作台，后台服务推进已授权的续跑。任务账和会话支持文件与 PostgreSQL 存储。派工工作区、Worker 结果和 Git 候选保留在本机，供后续检查。共享池最多并发 10 个 Worker，容量统计从已发布的作业及执行槽记录读取。[Web 入口](../src/goodteam_os/web.py) · [CLI](../src/goodteam_os/cli.py) · [续跑服务](../src/goodteam_os/goal_continuation.py) · [状态存储](../src/goodteam_os/state_documents.py) · [隔离工作区](../src/goodteam_os/dispatch_workspace.py) · [共享容量](../src/goodteam_os/dispatch_capacity.py)

## 1. 记录归属（类图）

项目登记与就绪状态定位仓库。Work 读取项目会话，Team 提供角色和 Worker 配置，Knowledge 读取仓库理解与项目记忆。下图展开跨这几个入口流转的任务记录。提案、批次和凭据是保存的字典，图中用类表示其关系。[项目登记](../src/goodteam_os/project_registry.py) · [就绪状态](../src/goodteam_os/project_readiness.py) · [项目团队](../src/goodteam_os/team_control_plane.py) · [知识页](../frontend/src/features/knowledge/KnowledgePage.jsx)

```mermaid
classDiagram
    direction TB
    class TaskAssistantSessionStore
    class LocalTaskStore
    class Proposal["队列提案"] {
        id
        revision
        project_task_id
        project_task_digest
    }
    class Batch["已确认批次"] {
        run_id
        expected_revisions
        task_bindings
        expected_team_revision
    }
    class Card["原始任务卡"] {
        id
        status
        dispatch_job_id
        delivery_verified
    }
    class Report["派工报告"] {
        run_id
        jobs
        integration
    }
    class Receipt["交付凭据"] {
        receipt_id
        candidate_commit
        landed_commit
    }
    TaskAssistantSessionStore "1" *-- "0..*" Proposal : queued_task_proposals
    TaskAssistantSessionStore "1" *-- "0..*" Batch : project_task_batches
    LocalTaskStore "1" *-- "0..*" Card : tasks
    Proposal --> "0..1" Card : 确认前绑定原卡
    Batch --> "1..*" Card : 固定任务及其意图
    Batch --> "0..*" Report : 初次派工与重试
    Batch --> "0..1" Receipt : 核实交付后登记
    Receipt --> "1..*" Card : 同批原卡共享凭据
```

自由输入的草稿可以暂时没有任务卡。已绑定的草稿恢复时沿用原卡 ID 和摘要。批次身份由提案 ID 和确认的版本唯一决定，重试有自己的派工编号。审核单个结果时，可从卡上的 `dispatch_run_id`、`dispatch_job_id` 找到实际产生它的那次作业。[队列与草稿](../src/goodteam_os/assistant_drafts.py) · [会话存储](../src/goodteam_os/task_assistant_session.py) · [原任务卡](../src/goodteam_os/tasks.py) · [批次准入与结果结算](../src/goodteam_os/project_iteration_execution.py)

## 2. 从交付到下一轮选题（时序图）

图中跟踪一项会修改 Git 内容的任务。确认的建议、对话派工和授权内的项目续跑都进入同一个批次执行入口。[Manager 派工](../src/goodteam_os/manager_assignment.py) · [队列适配](../src/goodteam_os/assistant_queue.py)

```mermaid
sequenceDiagram
    actor U as 用户
    participant M as Manager
    participant Q as 任务队列与批次
    participant T as 原任务卡
    participant W as 隔离 Worker 池
    participant D as 候选验收与交付
    M->>T: 读取待办、依赖与既有结果
    M-->>U: 展示选题建议
    U->>Q: 确认建议或所选提案的版本
    Q->>Q: 保存批次身份和确认依据
    Q->>T: 认领原任务卡
    Q->>W: dispatch_tracks 派发已绑定的任务
    W-->>Q: 返回各作业的结果与汇总报告
    Q->>T: 可归属的成功结果进入 review
    opt 批次配置了专项质量要求
        D->>D: 检查固定候选，取得独立评审凭据
    end
    D->>D: 核对接受决定、候选提交及项目实际落地内容
    D->>T: 保存 done 与交付凭据
    D->>Q: 同次保存 delivered、队列状态与交付事件
    opt 项目续跑授权有效且仍有预算
        M->>T: 根据已验证交付和当前待办选题
        M->>Q: 下一项工作进入同一队列
    end
```

普通候选可由用户显式接受，或由获授权的 Manager 根据证据接受。开启专项质量检查时，还须满足配置的检查与独立评审条件。无论由谁接受，写入 `done` 前都要核验实际 Git 内容。只读目录快照可以提供 Worker 报告，Git 交付还需要候选与落地提交。[候选接受](../src/goodteam_os/project_candidate_acceptance.py) · [质量与评审](../src/goodteam_os/project_iteration_quality.py) · [Git 交付与续跑](../src/goodteam_os/project_iteration_continuation.py)

默认续跑只在已授权的任务清单中选择。显式启用结果发现后，Manager 才能在给定目标、路径、新任务数与调用预算内，从已验证结果提出新任务。[选题](../src/goodteam_os/project_iteration_planner.py) · [结果发现](../src/goodteam_os/project_outcome_discovery.py) · [交付后再次选题的回归用例](../tests/test_project_iteration_continuation.py)

## 3. 重放与恢复（批次状态图）

这些是会话内 `project_task_batches[run_id].status` 的状态。Worker 的 `running`、`completed` 和单张任务卡的 `in_progress`、`done` 分别由作业和任务账保存。[Worker 作业存储](../src/goodteam_os/workers.py) · [原批次恢复](../src/goodteam_os/project_iteration_recovery.py)

```mermaid
stateDiagram-v2
    [*] --> claimed : 已确认并保存批次
    claimed --> review : 汇总成功且各任务结果可归属
    claimed --> blocked : 派工失败或结果不足
    blocked --> claimed : 原确认恢复或获准重试失败任务
    review --> delivered : 接受候选且 Git 落地已核实
    claimed --> abandoned : 报告已留存且终态可核实，显式放弃
    blocked --> abandoned : 已知作业终态并显式放弃
    review --> abandoned : 已知作业终态并显式放弃
    delivered --> [*]
    abandoned --> [*]
```

同批某个 Worker 失败时，成功的同伴任务卡可以已处于 `review`，整批仍为 `blocked`。重试保留成功作业的证据。作业、评审或修正的终态未知时，恢复服务继续保留执行槽。重放同一份报告会保留原作业编号和任务版本。若任务账已记下交付、会话更新前进程退出，原交付请求可凭相同收据补全会话，即使项目 HEAD 已经前进。[派工与隔离](../src/goodteam_os/dispatch.py) · [报告重放](../tests/test_greenfield_recovery.py) · [部分失败重试](../tests/test_project_iteration_recovery.py) · [交付事件中断恢复](../tests/test_delivery_feedback_drain.py)
