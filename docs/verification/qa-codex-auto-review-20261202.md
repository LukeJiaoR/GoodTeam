# StockFlow QA 的 Codex 原生自动审批验收

2026 年 12 月 2 日，GoodTeam 的普通 QA Worker 通过已绑定的 Ego 方法操作隔离的 StockFlow 测试站点。它选择 A 仓，再切换到 B 仓，核对了同一个 SKU 的库存及预警。

| 来源 | 验收记录 |
| --- | --- |
| GoodTeam 运行代码 | `5ded7cd1fa5db9411e0fd43a70ec40e977a334a8` |
| StockFlow 候选 | `bdb32f9a68eb5391d340e3124b72717cedb85941`，Git tree 为 `2b247d90b013c8cb5ed399f4c86bec325d9db98a` |
| 确认批次 | `task-batch-d37daf859305d34b9a7a7922c13c7e1c7e8578ddffa8ebcb975077ddece29af7` |
| 派工与作业 | `dispatch-3c476c2ec101aa0801f40f36daf60c5f9890c284bab589959adf636b6e243fa0`，`job-skill-8be250336d433cd70bc1275ccfc84e01b269980fa1ef15605f6681d64f8f576d` |
| 实际运行器 | Codex 0.171.0，`gpt-6.1-sol`，Ego CLI 0.6.4.23 |
| 权限来源 | 项目指定 `workspace-write`，本次任务在 QA Role 允许的范围内选择 `auto_review`。 |
| 原生会话 | Codex 记录 `workspace-write`、`on-request`、`auto_review`。关联到该 Worker 主线程的 Guardian 记录中有八次允许。 |

A 仓的 `DEMO-LAMP` 显示实物 18、可用 18。切到 B 仓后，实物和可用均为 0，并出现 B 仓低库存预警。截图由本次 Worker 保存，两张图片均为 1484 × 751。[A 仓截图](qa-codex-20261202-a.png) · [B 仓截图](qa-codex-20261202-b.png)

| 截图 | SHA-256 |
| --- | --- |
| A 仓 | `d3f98e4240817aab66e8dc3d71691066de2e7acf81f30ce6021b43ad256476f4` |
| B 仓 | `6268040e864b2fd1c2a60c538763a5b68d96ac5512822ca6aeaf0de01606dcd0` |

作业约运行 200 秒。macOS 首次沙箱内启动 Ego 失败，一次经原生审批的重试成功。Worker 结束了自己的 Ego 会话，将报告和截图保存在该作业检出目录已被 Git 忽略的 `test-results/` 中。派工回执的 `changed_files` 为空，批次进入 `review`，等待候选验收。站点使用带候选 SHA 标签的预构建镜像。实际 API 和 Web 镜像 ID 分别为 `sha256:1cfd0ebd7c21a7aca4c3080a1153e1771c5026a4b91c63db1b50f1d679907bd5` 和 `sha256:0b7b350d8f1692394ea7958df413e2b19b4512cc87a1868faa2d0cfb8a58b4f1`。本次未独立重现两份镜像的构建。

### Worker 在浏览器等待期间收到 Stop

另一次隔离运行使用 GoodTeam `1c033b5a` 和同一 StockFlow 候选。QA Worker 在 A 仓截图后开始等待 85 秒，原定下一步是点击 B 仓。下表时间为 2026 年 12 月 2 日 UTC。

| 时间 | 实际观察 |
| --- | --- |
| 15:06:39.473 | Ego 工作区 47 的页面 p1 显示 A 仓的 `DEMO-LAMP` 可用 18。 |
| 15:06:55.417–15:06:55.473 | 产品收到并确认对原 Worker 的 Stop。作业进入 `aborted`，`termination_confirmed=true`，批次为 `blocked`，候选源码差异为空。 |
| 15:10:02.513 | 等待期限已过。只读查询同一页面仍显示 A 仓选中、B 仓未选中，可用量为 18。原生事件游标保持在 `21495`，没有后续工具启动或 B 仓截图。 |

停止绑定到批次 `task-batch-7d113dda2b5b98f3cf768f733c75926d7142b0ed789d193c010b5b872d282d31` 的作业 `job-skill-14fb349b7c8d96313f9e049bb34f0ca57159d953f7a60970feeac18c832fef0f`。本次覆盖下一次点击发出前的停止。已经发出的点击或导航能否中途取消尚未实测。[权限实现 #751](https://github.com/LukeJiaoR/GoodTeam/issues/751) · [产品验收 #419](https://github.com/LukeJiaoR/GoodTeam/issues/419)

### 自动续跑使用同一组权限

在 GoodTeam `1c033b5a` 的另一个隔离项目中，项目默认、QA Role 和任务选择与直接派工一致。首次任务描述没有说清证据写入范围，Manager 选择等待。明确允许保存证据、源码变更范围为空后，项目授予一次 Manager 判断和一个批次。Manager 选中队列中的 `QA751CHECK-1`，普通 Codex Worker 读取了 README 中约定的标记。

批次 `task-batch-dbfc0a194b853d9d39912bd38ac73d26e93d1c99919c9000cce33e2f519787ba` 保留了原任务。作业 `job-skill-8e105650b9021d2b32cf568c9cd0679692775740498473680c00ed40dc69a444` 的冻结权限及来源与 StockFlow 直接派工逐字段相同，启动参数和原生会话均记录 `workspace-write`、`on-request`、`auto_review`。本次工作区内读取没有触发 Guardian 审批。Worker 完成，候选源码差异为空，批次进入 `review`，随即停止该续跑授权。
