# GoodTeam 核心循环清理

清理底本为 `8384725293bb3266ee9b2bea7e162bc425f1f79f`。项目级工作以 Manager 理解仓库、选出下一轮、通过共享 Worker 池完成、核验交付和据此再选题为准。旧系统留下的账本、PR、评审决定和项目数据继续按原身份读取。 [项目范围](../../AGENTS.md#project-iteration-first-task-selection) · [项目迭代 UML](../project-iteration-uml.md)

## 现用执行路径

```mermaid
flowchart TD
    A["导入或打开项目"] --> B["核对仓库与 readiness，读取待办、Role Skill 和项目记忆"]
    B --> C["Manager 选题，形成可审阅的任务"]
    I["GitHub Issue 录入"] --> C
    C --> D{"用户确认了精确版本，或授权的续跑范围允许"}
    D -->|尚待确认| C
    D -->|授权有效| E["Task Assistant 保存批次与原任务卡绑定"]
    E --> F["共享 dispatch_tracks 隔离 Worker 池"]
    F --> G{"原作业结果能否核实"}
    G -->|失败或未知| H["只恢复已证实失败的作业，未知占用保留"]
    G -->|证据齐全| J{"批次是否配置专项质量"}
    J -->|已配置| K["固定候选检查与独立评审，按授权修正"]
    J -->|普通验收| L["接受候选并核验 Git 落地"]
    K -->|质量凭据满足| L
    K -->|证据待补或需人工决定| H
    L --> M["原任务卡、批次与项目记忆记录交付"]
    M -->|续跑仍获授权| C
```

普通批次保存原确认和任务版本。Worker 成功只产生结果与候选。候选验收和实际 Git 落地经核验后，交付才进入原任务卡和下一轮选题证据。 [队列适配](../../src/goodteam_os/assistant_queue.py) · [批次与候选](../../src/goodteam_os/project_iteration_execution.py) · [质量凭据](../../src/goodteam_os/project_iteration_quality.py) · [已验证结果与下一轮](../../src/goodteam_os/project_outcome_discovery.py)

## 移除的入口与源码索引

| 删除范围 | 底本入口或模块 | 当前入口或仍可查证的记录 |
| --- | --- | --- |
| 独立 Issue 启动、旧沙箱和写入链 | `execution/{orchestrator,sandbox,path_claims,pr,ci,pr_diff}.py`，旧 Execution 写接口和旧 CLI 子命令 | GitHub Issue 经 [Manager intake](../../src/goodteam_os/operator_manager_intake.py) 进入同一任务路径。新批次通过 [原候选服务](../../src/goodteam_os/execution/candidate_validation.py) 校验。 |
| Dev Loop、旧项目配置和硬删除、无调用的来源摘要与失败报表 | `/api/devloop`、`/project-config`、`/project-delete`、`source_preview.py`、`goodteam failure-patterns` | [导入与软移除](../../src/goodteam_os/project_registry.py)、[Team 命令](../../src/goodteam_os/team_control_plane.py)、[候选快照](../../src/goodteam_os/dispatch_workspace.py)、[批次恢复](../../src/goodteam_os/project_iteration_recovery.py)。 |
| Telegram、Plane 和旧 staging 接线 | `pyTelegramBotAPI`、旧进程环境变量、默认项目模板的外部跟踪与 staging 字段 | Pi 继续接收工作台或 CLI 的现用控制。已有 Telegram 终态可核对，未执行的旧控制保留失败回执。 [作业控制](../../src/goodteam_os/workers.py) |
| 个人 Skill | `personal_skill.py`、`personal_skill_host.py`、`/api/personal-skill`、设置页和 Manager 学习工具 | 已捕获的旧引用仍参与重放拒绝。当前可复用方法来自 [角色 Skill](../../src/goodteam_os/skills/task_locks.py) 和项目记忆。 [历史请求保护](../../src/goodteam_os/assistant_requests.py) |
| 跨项目记忆、pgvector 与 FastEmbed | `/api/memory/cross`、`cross_project_memory.py`、`memory_embeddings.py`、向量设置 | [当前项目的 Knowledge 和词法记忆](../memory-model.md)，使用 BM25 和中文匹配。已有 WAL、配置、索引表与冻结证据由原存储保留。 |
| 全局 Provider 用量 | `/api/providers/usage`、`provider_usage.py`、全局用量面板 | [现用 Provider 绑定](../../src/goodteam_os/providers.py) 和 [单作业 token_usage](../../src/goodteam_os/native_worker_events.py)。 |
| Pi 托管网页搜索 | `web_search.py`、`pi_web_search.mjs`、授权配置表单、新任务上的搜索启用 | 保留冻结输入和旧作业证据。显式 URL 读取仍走 [只读方法工具](../../src/goodteam_os/pi_read_only.mjs)。 |

查看底本文件可用 `git show 83847252:<仓库相对路径>`。旧规划、验收和运维说明保留历史上下文。

## 历史 Execution 与回执

```mermaid
flowchart TD
    A{"历史入口"}
    A -->|server-actions audit| S["读取已写入的审计事件"]
    A -->|CLI replay 或 HTTP execution 与 ledger| L["按执行 ID 回放任务、作业、账本和 PR 绑定"]
    A -->|CLI review 或 HTTP review-workbench| R["读取原决定、候选信息与已存补丁"]
    R --> V{"补丁存在，且已有摘要可核对"}
    V -->|核对通过| P["显示历史补丁与原来源"]
    V -->|缺失或校验失败| U["显示证据缺口"]
    A -->|退役 HTTP 写入或 Dev Loop| X["404"]
```

历史投影保留 JSON。HTTP 路径是 `GET /api/server-actions/audit` 和 `GET /api/executions/<id>`，后者也支持 `/ledger` 与 `/review-workbench`。CLI 使用 `goodteam execution replay|review --execution-id ID --project-root PATH`。 [历史读取](../../src/goodteam_os/execution/api.py) · [补丁核对](../../src/goodteam_os/execution/review_workbench_diff.py) · [HTTP 回归](../../tests/test_legacy_launch_routes.py)

## 携带旧搜索配置的任务

```mermaid
flowchart TD
    A["发现历史 web_search 字段"] --> B{"是否已有不可变批次确认"}
    B -->|还没有| C["在 Work 对待执行任务的精确版本移除搜索"]
    C --> D["更新原卡及提案摘要，推进提案版本"]
    D --> E["按现用队列重新确认"]
    B -->|已有| F{"原作业的证据"}
    F -->|已有可信终态| G["回读原终态和证据"]
    F -->|可证明从未启动| H["按原作业写拒启回执，释放已核实的共享槽位"]
    F -->|可能启动或证据冲突| I["保留原证据和占用，走原恢复或人工核查"]
    H --> J["按原版本显式放弃失败批次"]
```

已选草稿若在旧版本只写了确认标记，只有队列与批次账证实尚无不可变确认时，才能随撤销一起重置。文件写入中断后，同一提案版本仍可用原搜索值核对旧任务摘要再完成撤销。撤销会改变任务意图摘要。若已有续跑授权绑定旧摘要，在 Work 重新确认对应范围。拒启回执同时校验原作业摘要和无启动证据。共享槽使用原 `job_id`、`run_id`、`role` 和 `adapter`，批次恢复还核验原任务及轨道。 [队列撤销](../../src/goodteam_os/assistant_queue.py) · [作业终态](../../src/goodteam_os/dispatch_workspace.py) · [兼容回归](../../tests/test_queued_web_search.py)

## 第一轮本地验证

- 后端控制面全量 457 项通过。使用一次性 PostgreSQL、隔离 Git 工作区与离线模型替身，覆盖两轮不同选题与交付、进程重启、专项质量和失败恢复。 [两轮选题](../../tests/test_project_outcome_discovery.py) · [PostgreSQL 重启](../../tests/test_postgres_manager.py) · [批次质量](../../tests/test_project_iteration_quality.py)
- 前端 180 项单测和 14 项 Chromium 端到端测试通过。Ruff、ESLint、生产构建、编译样式、Python wheel 和图表链接检查通过。
- 生产源码净减 7,606 行，口径为 `src/goodteam_os` 的 Python、JS 与 JSON 和 `frontend/src` 的 JS、JSX 与 CSS，排除测试。34 个文件整体删除，含退役功能的测试与夹具。
- GitHub Actions 仍按仓库规则暂停。本轮验证使用本地替身和测试数据。 [验证策略](../testing-strategy.md)

## 第二轮清理

| 删除范围 | 现用边界与回归 |
| --- | --- |
| `/report-bug`、`/context-estimate`、`/context-generate`、`/open-path` 及其 `/api` 别名 | 现用 Issue intake、Planner 批次和隔离 smoke 共用原队列。前端开发代理仅保留 `/api`。 [退役 HTTP 回归](../../tests/test_legacy_launch_routes.py) |
| 旧仓库理解生成器、固定文档模板、顶层记忆适配及 `.goodteam/context` 缓存消费者 | 项目 readiness 生成绑定仓库快照的清单和概况。Manager 通过原先的锚定仓库读取根目录与 README。已有旧缓存文件仍在原处，工作区按当前可验证的仓库信息生成概况。 [readiness 执行器](../../src/goodteam_os/project_readiness_executor.py) · [Manager 仓库读取](../../src/goodteam_os/repository_context.py) · [真实会话入口回归](../../tests/test_manager_app_server_lifecycle.py) |
| `/api/state` 的旧启动投影与重复前端转接 | `start_context` 保留项目名、Worker 模式和后端选项。项目就绪状态走原项目入口。Work 使用项目会话、队列和批次投影。 [现用 HTTP 层](../../src/goodteam_os/web.py) |
| 内嵌连接卡、旧项目模式定位和专用历史清单组件 | 费用确认仍在现用 Worker 设置。历史清单经普通时间线显示一次并保留范围和实际漏项。 [Work 时间线](../../frontend/src/features/runs/workspace/ConversationTimeline.jsx) |
| 固定 Workflow 的 Worker 路由旁路、只供测试或退役入口使用的后端方法 | Team 解析选定 Worker。旧项目的 YAML 回退保留。历史模型档位继续参与原授权摘要。词法记忆回归直接读取实际 pickup 和浏览结果。 [Worker 路由](../../src/goodteam_os/worker_routing.py) · [记忆回归](../../tests/test_memory_multilingual.py) |
| 旧 HTML 报告、独立 Reviewer 和修正停止调用、无消费者的注册表硬删除 | 历史 Workbench 和证据清单共用账本回读。25 项历史 CLI/HTTP JSON 前后一致。当前批次的 Reviewer 输入、纠正、恢复及原凭据继续通过现用路径。 [历史读取](../../src/goodteam_os/execution/api.py) · [批次质量](../project-batch-quality.md) |
| 退役 Shell 包装、CI 的 `--full` 旁路 | M0 smoke 直接调用原 Python 模块。候选分类继续使用原 base/head。删除或重命名测试路径选择完整后端校验。 [M0 验收手册](../m0-product-acceptance.md) · [CI 分类](../../scripts/ci/classify_changes.py) |

```mermaid
flowchart TD
    HTTP["现用项目请求"] --> State["/api/state"]
    State --> Binding["解析项目配置与仓库根"]
    Binding --> Runtime["项目名、Worker 模式和后端选项"]
    Binding --> Work["会话、待办、批次、Worker 与项目助手"]
    HTTP --> Ready["项目 readiness"]
    Ready --> Inventory["绑定快照的仓库清单与概况产物"]
    Inventory --> Knowledge["Knowledge 展示概况与项目记忆"]
    HTTP --> Manager["Manager 查询当前仓库"]
    Manager --> Overview["核对目录身份，读取根级条目及 README 摘要"]
    Old["退役上下文、缺陷快启和文件打开路由"] --> Missing["404"]
```

第二轮产品源码净减 1,993 行、再删除 6 个文件。相对初始底本，两轮共净减 9,599 行产品源码并整体删除 40 个文件，统计口径与第一轮相同。

后端全量 457 项、前端单测 179 项、Chromium 端到端 14 项通过。两轮真实本地 Git 交付、PostgreSQL 控制器重启接续、独立评审核验和失败恢复使用隔离夹具与离线模型替身。Ruff、ESLint、生产构建、编译样式、wheel 和两份 Mermaid 文档链接通过。GitHub Actions 继续暂停。

## 第三轮清理

项目在同一条 Work 路径完成准备、选题、隔离派工、交付回写和下一轮选题。Work 轮询只请求它使用的运行视图。Knowledge 可以独立读取已登记项目的记忆。

| 删除范围 | 现用入口和证据 |
| --- | --- |
| `scripts/{land-pr,pre-review}.sh`、`scripts/lib/{land-provenance,pre-review}.sh`、`goodteam memory-append` | 批次质量记录受保护的检查和独立评审。已审核的候选走授权的 Git 流程，交付回写核对候选与落地版本。已生成的 PR 归档按原文件位置查看。 [批次质量](../project-batch-quality.md) · [分支清理](../development-branch-hygiene.md) · [交付凭据](../project-continuation.md) |
| `goodteam board`、`goodteam workers` 和专用看板投影 | Work 展示队列、待办和确认后的批次。恢复和历史回放复用原作业记录。 [任务账](../../src/goodteam_os/tasks.py) · [CLI 入口](../../src/goodteam_os/cli.py) |
| 独立 `goodteam smoke`、`full_smoke` 和只返回规划阶段的批次包装 | 导入就绪仍运行实际 Worker 预检。项目级验证从原队列派工并核对两轮验收、重放和交付。派工子进程测试直接验证数据库环境隔离。 [隔离验收](../live-smoke-playbook.md) · [续跑回归](../../tests/test_project_iteration_continuation.py) · [子进程凭据回归](../../tests/test_database_subprocess.py) |
| 重复的状态视图和每轮 Team 审计读取 | `project_assistant` 投影对话，`team_workspace` 投影任务、Worker 和待处理事项。Team 审计入口按需读取历史。无派工回归直接查看隔离项目的作业目录。 [状态与审计 HTTP 回归](../../tests/test_legacy_launch_routes.py) · [浏览器夹具](../../frontend/e2e/fixtures.js) |
| Team 的 YAML 派生写回 | 旧 YAML 只在尚无 Team 时提供角色运行配置。已有 Team 的派工和诊断按配置归属读取当前状态。外部登记可用 `doctor --workspace` 明确所属工作区。迁移与配置更新回归比较原 YAML 字节和续跑授权。 [Team 读取](../../src/goodteam_os/team_control_plane.py) · [配置手册](../config-reference.md) |
| 共享容量扫描对已占槽 Worker 的重复读 | 先按原作业终态证据核对占用，再按作业目录名排除已有占用的记录。该记录正在原子替换时，其同批 Worker 仍可领取剩余槽位。旧版无槽位记录的运行中 Worker 继续计入上限。 [容量扫描](../../src/goodteam_os/dispatch_capacity.py) · [并发回归](../../tests/test_dispatch_shared_capacity.py) |

### 退役的 PR 预评审和落地脚本

```mermaid
flowchart TD
    PR["pre-review 读取 PR 与基准分支"] --> Fetch["取远端引用，保存差异、任务文本和本次调用标记"]
    Fetch --> Worktree{"提供了现成 worktree"}
    Worktree -->|有| Reuse["使用所提供目录"]
    Worktree -->|无| Temp["从远端 PR 分支创建临时 detached worktree"]
    Reuse --> Check["核对派工目录安全设置"]
    Temp --> Check
    Check -->|允许| Dispatch["隔离派发只读 code_review"]
    Check -->|拒绝| Reason
    Dispatch -->|派工失败| Reason{"本次调用最新状态命中授权错误，且还有备用后端"}
    Reason -->|有| Check
    Reason -->|无| Exit["评审失败"]
    Dispatch -->|派工成功| Report{"同一调用存在 completed 的非空评审结果"}
    Report -->|有| Copy["复制最新结果到 /tmp/pre-review-PR-report.md"]
    Report -->|无| Exit
    Exit --> Cleanup["退出时尝试移除脚本创建的临时 worktree"]
    Copy --> Cleanup
```

预评审用任务文本中的调用标记关联作业，按状态文件的更新时间选择回执。回退检查匹配 `auth`、`403`、`forbidden` 或 `unauthorized`。操作者可提供 worktree，并可通过旧选项放行目录检查。派工仍要求隔离及只读。底本入口位于 `scripts/pre-review.sh:43`、`scripts/pre-review.sh:141`，回执筛选和后端顺序见 `scripts/lib/pre-review.sh:41`。当前批次的独立评审绑定原候选和受保护的输入。 [现用评审](../project-batch-quality.md)

```mermaid
flowchart TD
    Land["操作者运行 land-pr"] --> Check{"旧脚本采用的 CI 路径"}
    Check -->|常规检查通过| Stage["暂存作业目录，优先取最近的非评审作业标识"]
    Check -->|常规检查失败| Stop["中止合并"]
    Check -->|旧强制分支| Unverified["记录 forced-unverified"]
    Unverified --> Stage
    Stage --> Clean["尝试移除指定 worktree 并清理 worktree 记录"]
    Clean --> Merge{"squash 合并成功"}
    Merge -->|失败| Exit["退出，原 worktree 可能已移除"]
    Merge -->|成功| Sync["本地有改动时先暂存，快进 main 后恢复改动"]
    Sync -->|同步失败| Restore["退出并尝试恢复暂存改动"]
    Sync -->|恢复冲突| Resolve["退出，保留冲突供操作者处理"]
    Sync -->|同步完成| Archive["尽力归档作业、预评审报告和人工理由"]
    Archive --> Python{"可执行 Python 可用"}
    Python -->|无| Test{"启用合并后测试"}
    Python -->|有| Memory["尝试写清单和 land 记忆事件"]
    Memory -->|land 事件成功| Review["尝试追加 review 记忆事件"]
    Memory -->|land 事件失败| Test
    Review --> Test
    Test -->|启用| Pytest["运行 pytest"]
    Test -->|跳过| Head["报告当前 main 提交"]
    Pytest -->|通过| Head
    Pytest -->|失败| Failed["返回测试失败，远端合并已完成"]
```

旧脚本根据 `gh pr checks` 的退出码判断 CI。暂存和归档允许部分证据缺失。预评审副本和人工理由在存在时纳入 `.goodteam/provenance/pr-<PR>/`。`approved_to_land` 是脚本在合并后生成的记忆文本，`squash_merge_sha` 来自同步后的本地 HEAD。底本检查、合并及同步位于 `scripts/land-pr.sh:46`，暂存、清单和记忆入口位于 `scripts/lib/land-provenance.sh:23`、`:118` 和 `:190`。当前项目通过候选接收与 Git 核验记录交付，PR 合并按仓库分支规则操作。 [交付凭据](../project-continuation.md) · [分支规则](../development-branch-hygiene.md)

### 退役的 smoke 入口

```mermaid
flowchart TD
    CLI["goodteam smoke"] --> Suite["选定套件与循环次数"]
    Full["full_smoke"] --> Permit{"实跑外部 Worker 已显式授权，或使用本地替身及预览"}
    Permit -->|条件不满足| Reject["拒绝启动"]
    Permit -->|满足| Preflight["隔离输出目录，记录环境和本地预检"]
    Preflight -->|预检失败| Archive["汇总环境、状态快照和报告"]
    Preflight -->|可继续| Suite
    Suite --> Dry{"dry-run"}
    Dry -->|是| Planned["生成 planned 结果"]
    Dry -->|否| Prepare["准备目标仓库，登记当轮 smoke 任务卡"]
    Prepare --> Batch["start_planning_batch 提交规划批次"]
    Batch -->|异常| Evidence["归类 blocked 或 failed，登记后续任务"]
    Batch -->|返回| Read["读取原批次状态和已保存的 Worker 证据"]
    Read --> Delivered{"批次已交付且阶段已离开 planning"}
    Delivered -->|否| Incomplete["记录 incomplete，结束套件"]
    Delivered -->|是| Verify["运行套件校验，通过后关闭 smoke 卡"]
    Verify -->|异常| Evidence
    Evidence --> Persist["写入 state/smoke-runs 摘要和快照"]
    Incomplete --> Persist
    Verify -->|全部循环通过| Persist
    Planned --> Out["返回原命令或 full_smoke 包装"]
    Persist --> Out
    Out -->|从 full_smoke 进入| Archive
```

底本适配器固定返回 `phase=planning`，因此正常提交后走 `incomplete` 分支。套件的交付校验代码由此无法抵达。定位旧实现可查看底本的 `web.py:1468`、`smoke.py:80` 和 `full_smoke.py:24`，文件均位于 `src/goodteam_os`。当前验收从确认任务、调用隔离 Worker、核对 Git 交付到下一轮选题逐步验证。 [两轮验收](../m0-product-acceptance.md#two-iteration-verification)

### 状态读取和共享派工

```mermaid
flowchart TD
    Work["Work / Team"] --> State["GET /api/state"]
    State --> Bind["确认项目身份，读取会话和作业"]
    Bind --> Assistant["project_assistant：对话、草稿与 Manager 活动"]
    Bind --> Batch["team_workspace：原批次、Worker 与待处理事项"]
    Bind --> Team["读取 Team 配置并补齐中断的审计写入"]
    TeamHistory["Team 历史视图"] --> History["按需读取审计事件"]
    Knowledge["Knowledge"] --> View{"当前视图"}
    View -->|概况| Ready["读取 /home 与仓库概况产物"]
    View -->|记忆| Memory["读取当前项目记忆与来源"]
```

```mermaid
flowchart TD
    Config["读取配置和仓库根，核对本地目录或项目登记"] --> Match{"定位到当前项目的 Team"}
    Match -->|匹配| Live["诊断和新批次读取 Team 的当前运行设置"]
    Match -->|未匹配| HasTeam{"批次工作区已经有该项目的 Team"}
    HasTeam -->|是| Block["核对失败，拒绝派工"]
    HasTeam -->|否| Legacy["读取旧 YAML，首次 Team 操作按原字段导入"]
    Edit["Team 设置变更"] --> Ledger["保存 Team 状态并记入审计账本"]
    Retry["已确认批次恢复或重放"] --> Frozen["按原确认读取绑定的 Worker、模型和证据"]
```

```mermaid
flowchart TD
    Claim["Worker 准备启动"] --> Gate{"启动授权有效"}
    Gate -->|失效| Stop["停止启动"]
    Gate -->|有效| Lock["获取项目执行槽锁，读取占用记录"]
    Lock --> Verify["核对已有占用的原作业终态"]
    Verify --> Same{"待启动的作业仍占用原槽位"}
    Same -->|有| Reconcile["拒绝重复启动，保留原占用"]
    Same -->|无| Scan{"已发布的作业已有保留槽位"}
    Scan -->|有| Keep["使用占用记录计数"]
    Scan -->|无| Read["核对作业、启动记录和终态证据"]
    Read --> Unknown{"普通 Worker 已启动且终止未核实"}
    Unknown -->|是| Count["计入容量上限"]
    Unknown -->|否| Capacity{"仍有空槽"}
    Count --> Capacity
    Keep --> Capacity
    Capacity -->|无| Wait["等待后重试"]
    Wait --> Gate
    Capacity -->|有| Save["保存占用后释放锁"]
    Save --> Recheck{"启动授权仍有效"}
    Recheck -->|失效| Release["释放本次占用"]
    Recheck -->|有效| Start["启动 Worker"]
    Start --> End{"已核实终止或从未启动"}
    End -->|是| Release
    End -->|否| Hold["保留占用，等待终态核对"]
```

如果同伴在本次扫描中途结束，它的占用会保留到下一次终态核对，或由派工进程核对终态后取锁释放。

第三轮净减 1,369 行产品源码，另删除 724 行旧 Shell。三轮累计净减 10,968 行产品源码，整体删除 48 个文件。

5 个历史样本的 25 项 CLI 与 HTTP 响应与第二轮逐字节一致。另一个样本核对历史运行策略、脱敏标记和清理失败记录，共 5 项读取。读取前后样本哈希一致。

### 第三轮本地验证

- 首次后端全量运行 453 项通过。唯一失败的恢复用例记录了启动前的 `memory_storage_unreadable`。隔离探针在容量扫描与已占槽 Worker 原子替换记录重叠时复现同一错误。新增回归在修复前失败，修复后共享容量、隔离派工和失败恢复共 21 项通过。 [容量回归](../../tests/test_dispatch_shared_capacity.py) · [恢复回归](../../tests/test_project_iteration_recovery.py)
- 修复后并行复验 454 项通过。另一个用例等待 11 个隔离 Git 作业的汇总满 60 秒后退出，同一批次在 68.7 秒时成功发布报告并进入 `review`。独立复验也达到 60 秒上限。测试的外层等待调整为 120 秒。用例仍校验 10 个峰值并发、11 个隔离目录、候选内容和原确认重放。 [批次回归](../../tests/test_project_iteration_execution.py)
- Chromium 对一次性 PostgreSQL 与隔离 Git 工作区运行 14 项端到端测试，全部通过。前端 179 项单测以两个 Vitest Worker 运行并通过，此前与后端并跑的一次默认并发复验有两项达到 5 秒超时。本地 ESLint、Ruff、生产构建、编译样式和 wheel 通过。
- 最终后端全量 `pytest -n 2 --dist=loadfile tests` 在一次性 PostgreSQL 上 **455 项通过**。包括先前失败的两个用例、两轮不同 Git 交付、进程重启接续和专项评审。使用离线模型替身，GitHub CI 按仓库规则暂停。 [交付与重启](../../tests/test_postgres_manager.py) · [下一轮选题](../../tests/test_project_outcome_discovery.py) · [专项质量](../../tests/test_project_iteration_quality.py)
