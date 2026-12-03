# 跨仓协作开发与交付记录

`tools/factory-task.py` 在已有本地 Factory Runner 之上建立父任务，把同一版需求、显式契约、各仓子任务和联合验收关联起来。它负责冻结输入、调用各仓 Runner 和读取证据；业务实现仍由各仓已有流程承担。共享运行时与项目接入方式见 [公共本地 Factory 运行时](shared-local-workflow.md)。

本次实现的范围、反例修复与覆盖率结果见 [实施与验证记录](coordinated-development-validation.md)。

## 使用前提与身份

- 每个业务仓都必须已接入可运行的 `.factory/run.py`，具备对应领域的配置、锁定运行时、依赖、模型和验证命令。登记 `domain: backend` 只声明领域，不会初始化后端运行时。缺少 Runner 会阻断，分类成功不能代表已接入。
- `root` 必须是 Git 工作树根的实际绝对目录；仓库不得重复。仓库根及其父目录、父任务文件、锁和契约来源不能经过符号链接。macOS 上先解析 `/var` 等路径别名，使用实际路径。
- 父任务目录必须是新目录。父 `task_id` 形如 `fullstack-YYYYMMDD-xxxxxxxx`；各业务仓继续生成自己的子 `task_id`、`attempt_id`。父 ID 只用于关联，不得填入或冒充子任务身份。
- 子任务的 `coordinated-request.md` 仅内联本仓 `request`、显式领域标题与关联元数据；共同父需求和完整契约通过父 `revisions/N/` 下的只读文件定位引用，不全文内联。元数据仍绑定父 `revision`、`revision_sha256`、需求摘要与契约摘要。子任务实际请求摘要覆盖整份 `coordinated-request.md`，因此与父层原始 `request.md` 的摘要不同。
- 哈希检查用于发现字节漂移，原文引用用于保存确认依据；它们不提供签名、操作者身份认证或审批权限证明。`executor` 也是证据中的声明字段。

下文统一使用 `/absolute/path/awesome-factory/tools/factory-task.py` 作为命令路径，`/absolute/path/task-records/customer-search` 作为父任务目录。执行前替换这些路径和实际模型名，需求、计划、确认文件均使用实际绝对路径。

## 完整计划示例

将以下 JSON 保存为 `/absolute/path/inputs/customer-search.plan.json`。顶层仅支持 `schema`、`repositories`、`contracts`、`acceptance_checks`；仓库条目严格使用 `id`、`root`、`domain`、`task`、`request` 五个字段；`request` 是本仓可执行需求原文，必须为非空字符串，UTF-8 字节数不超过 256 KiB。`domain` 可选 `frontend`、`backend`、`fullstack`。仓库 ID、子任务基础名称和验收 ID 只能包含字母、数字、下划线、连字符，首字符为字母或数字，最多 64 字符。

```json
{
  "schema": "factory-local/coordination-plan/1",
  "repositories": [
    {
      "id": "server",
      "root": "/absolute/path/customer-server",
      "domain": "backend",
      "task": "customer-api",
      "request": "按契约实现 POST /customers/query，接收客户名称并返回客户标识及名称；校验查询权限，补充请求、响应与权限场景的服务端验证。"
    },
    {
      "id": "admin",
      "root": "/absolute/path/customer-admin",
      "domain": "frontend",
      "task": "customer-page",
      "request": "根据已确认的客户查询页面设计稿实现 UI，调用 POST /customers/query；提供名称查询、客户结果列表和加载失败提示，按展示规范处理已归档客户的编辑按钮，并完成页面交互验证。"
    }
  ],
  "contracts": {
    "contracts": [
      {
        "id": "customer-query-api",
        "provider": "server",
        "consumers": ["admin"],
        "kind": "api",
        "sources": [
          {"repository": "server", "path": "contracts/customer-api.json", "role": "provider"},
          {"repository": "admin", "path": "src/contracts/customer-api.json", "role": "consumer"}
        ],
        "comparison": {
          "projections": [
            {"repository": "server", "path": "contracts/customer-api.json", "pointer": "/endpoints/~1customers~1query"},
            {"repository": "admin", "path": "src/contracts/customer-api.json", "pointer": "/endpoints/~1customers~1query"}
          ]
        }
      },
      {
        "id": "customer-display",
        "provider": "server",
        "consumers": ["admin"],
        "kind": "display-rule",
        "sources": [
          {"repository": "server", "path": "docs/customer-display.md", "role": "provider", "quote": "已归档客户不显示编辑按钮。"},
          {"repository": "admin", "path": "docs/customer-display.md", "role": "consumer", "quote": "已归档客户不显示编辑按钮。"}
        ]
      },
      {
        "id": "customer-update-authorization",
        "provider": "server",
        "consumers": ["admin"],
        "kind": "operation-rule",
        "sources": [
          {"repository": "server", "path": "docs/customer-operations.md", "role": "provider", "quote": "更新客户前必须在服务端校验编辑权限。"},
          {"repository": "admin", "path": "docs/customer-operations.md", "role": "consumer", "quote": "更新客户前必须在服务端校验编辑权限。"}
        ]
      }
    ]
  },
  "acceptance_checks": [
    {"id": "mock-customer-query", "environment": "mock", "required": true},
    {"id": "test-customer-query", "environment": "test-environment", "required": true}
  ]
}
```

子文件的关联元数据保存在 JSON 代码块中，`read_only_context.directory` 定位父 `revisions/N/`，`read_only_context.files` 列出 `request.md`、`plan.json`、`contracts.json`；元数据使用 ASCII 转义序列化，保持定位内容与直接执行原文分离。

本例把服务接口与权限实现写入 `server.request`，把页面、UI 和设计稿要求只写入 `admin.request`。子任务的直接执行输入由显式 `domain` 与本仓原文构成，其他仓的请求、共同父需求与完整契约不作为其内联需求，避免跨领域关键词改变任务分类或实施范围。共享依据仍可按元数据中的只读位置查阅，不能据此扩大本仓授权。

本仓原文由维护者明确编写，工具不会从共同父需求自动拆分、摘要或判断语义一致。编写各仓 Spec 和独立审查时，应读取冻结的共同父需求及契约，核对各仓分工能共同覆盖需求，且没有遗漏或越界；字节摘要和仓库声明不替代这项审核。

计划中的来源文件必须真实存在，由各项目维护。为演示上面的 API 投影，两个 JSON 来源可具有如下结构；真实任务应使用实际端点声明：

```json
{
  "endpoints": {
    "/customers/query": {
      "method": "POST",
      "request": {"name": "string"},
      "response": {"id": "string", "name": "string"}
    }
  }
}
```

三类契约的边界不同：

| `kind` | 必需依据与可证明内容 |
| --- | --- |
| `api` | 冻结声明文件。仅当显式提供 `comparison.projections` 时，解析所选 JSON 值并比较规范化摘要；实际字段名不同、端点不存在或投影值不同会阻断。所有提供方、消费方必须参与比较。 |
| `display-rule` | 每份来源必须给出能逐字命中的非空 `quote`，保存展示规则及提供/消费角色。 |
| `operation-rule` | 每份来源必须给出能逐字命中的非空 `quote`，单独保存操作与权限规则及角色。 |

JSON Pointer 的 `~1` 代表 `/`，`~0` 代表 `~`，空指针表示整份 JSON。比较是所选值的精确相等检查，不执行接口、不分析 Java/TypeScript 实现、不证明运行兼容性；未登记的端点或字段不在比较范围内。API 未声明比较时记录 `comparison_status: recorded-only`，声明并匹配后为 `matched`。文本规则始终为 `recorded-only`，不接受 JSON 比较配置。两段原文相同不构成语义证明，也不能把前端按钮可见性当成服务端授权。提供方角色是计划声明，不等于批准。

每个契约都要有唯一 ID、已登记的 `provider`、非空且不重复的 `consumers`，并为所有参与仓提供来源；`role` 必须与仓库角色相符。来源可选填 `sha256` 锁定维护者核对的字节。只读捕获 UTF-8 常规文件，单文件最多 64 KiB、合计最多 256 KiB；拒绝越界、符号链接、凭据、隐藏治理目录、治理文件与产物目录。来源变动后 `status` 和执行会阻断，应核对变动并通过新修订登记。

没有跨仓契约时可显式使用 `"contracts": {"contracts": []}`。没有联合验收条目时不会凭空产生联合通过结论；真实任务应登记实际必验项。验收环境仅接受 `local`、`mock`、`test-environment`，`required` 必须为布尔值。

## 建立、执行和修订

创建只冻结计划、需求和契约，不启动业务子任务：

```bash
python3 /absolute/path/awesome-factory/tools/factory-task.py create /absolute/path/task-records/customer-search \
  --request /absolute/path/inputs/customer-search.md \
  --plan /absolute/path/inputs/customer-search.plan.json
```

逐仓运行到编码前审查，显式指定已验证可用的模型；`--timeout` 是正整数秒，默认 1800。命令可在公共仓外执行：

```bash
python3 /absolute/path/awesome-factory/tools/factory-task.py run /absolute/path/task-records/customer-search \
  --repository server --through spec-review --model provider/available-model --timeout 1800
python3 /absolute/path/awesome-factory/tools/factory-task.py run /absolute/path/task-records/customer-search \
  --repository admin --through spec-review --model provider/available-model --timeout 1800
```

用户明确授权实施后，逐仓运行到验证。这个调用会向业务 Runner 显式传递 `--authorize-through verify`，应视为实施授权动作：

```bash
python3 /absolute/path/awesome-factory/tools/factory-task.py run /absolute/path/task-records/customer-search \
  --repository server --through verify --model provider/available-model --timeout 1800
python3 /absolute/path/awesome-factory/tools/factory-task.py run /absolute/path/task-records/customer-search \
  --repository admin --through verify --model provider/available-model --timeout 1800
```

`run` 只支持 `spec-review`、`verify` 两个上限，调用项目已有 Runner；存在子 `run-state.json` 时追加 `--resume`。它不会替缺失的运行时或模型完成接入。版本 1 对应 `customer-api-r1`、`customer-page-r1`；子目录分别位于各仓 `artifacts/factory-local/`。已有同名子需求字节不同会拒绝覆盖。启动子进程前，协调器还会用原生 `classify` 对生成的本仓请求分类，结果必须与计划中的 `domain` 完全一致；发生领域冲突时阻断，须核对并修订本仓原文，不以共享背景扩大执行范围。这个检查核对领域分类，不证明需求分工在语义上正确。

每仓 `request` 应明确本仓行为与验证范围；前端任务的 Figma 链接也应放在自己的 `request` 中。父背景只读引用不会自动替本仓触发设计采集。共同需求到各仓请求的语义拆分仍需需求分析与独立 Spec 审查核对，协调器不声称完成自动语义证明。

本版协调入口不转发澄清、环境准备或验收材料参数。子 Runner 可读取同一任务目录中的 `clarification-answers.json`、`environment-evidence.json`；验证收据与浏览器收据须通过原生 Runner 显式传入，或由项目已经配置的浏览器执行器实际执行。自动读取文件不代表已自动采集证据。遇到待人工验收时，可按任务指引先完成真实检查，再沿用本修订目录恢复，例如：

```bash
cd /absolute/path/customer-admin
python3 .factory/run.py --task customer-page-r1 \
  --request-file artifacts/factory-local/customer-page-r1/coordinated-request.md \
  --model provider/available-model --authorize-through verify \
  --from-stage verify --only-stage verify \
  --verification-evidence /absolute/path/inputs/customer-page.verification.json
```

统一验收收据可包含浏览器检查；`--verification-evidence` 与 `--browser-evidence` 不可同时传入。设计与视觉材料仍须满足原生守卫要求。原生恢复后重新读取父任务 `status`，它会回读同一子任务的真实收据；r1 材料不能直接用于 r2，也不替代父层联合验收。

需求、规则或契约经操作者确认修改后，准备完整新需求和确认原文，再建立新修订：

```bash
python3 /absolute/path/awesome-factory/tools/factory-task.py revise /absolute/path/task-records/customer-search \
  --request /absolute/path/inputs/customer-search-v2.md \
  --confirmation /absolute/path/inputs/owner-confirmation.txt \
  --quote '确认增加邮箱查询字段，并按更新后的接口契约实施。' \
  --reason '操作者确认增加邮箱查询范围' \
  --plan /absolute/path/inputs/customer-search-v2.plan.json
```

`--quote` 必须非空并逐字出现在确认文件中，`--reason` 必须非空。省略 `--plan` 时沿用经历史摘要核验的上一版计划。父任务 ID 保持不变，`revision` 增加，保存父版本摘要和确认依据；新版本生成 `-r2` 子任务，旧版本及旧子产物保留，`inherited_passes` 固定为空，不继承 Spec、Review 或验证通过状态。修订本身不执行子任务；随后仍需逐仓调用 `run`。任一仓的执行原文改变也应更新该仓 `request` 并建立修订，不能原地改冻结计划或已有子需求。

## 状态、联合验收与 Git 观察

读取状态：

```bash
python3 /absolute/path/awesome-factory/tools/factory-task.py status /absolute/path/task-records/customer-search
```

`status` 退出码 0 仅表示状态可读取；即使输出 `status: pending` 或 `joint_acceptance.status: blocked`，也可能正常返回 0。`status: local_completed` 只表示当前版本所有子任务未失败、未阻断、未过期，且 `analysis`、`spec`、`code`、`review`、`local_verification` 已通过且无投影错误，不代表联合验收、推送或部署完成。

各维度分别读取对应证据：

| 字段 | 依据与边界 |
| --- | --- |
| `children.<repo>.binding` | 子 `task_id`、子请求摘要、仓库根、当前源码摘要，以及已存在的 Spec/契约摘要；不能用父 ID 替代。 |
| `children.<repo>.dimensions.local_verification` | 本地必验项及绑定的质量命令收据。 |
| `mock_acceptance` | 子任务中的 Mock 验证；不能替代真实服务。 |
| `browser_acceptance` | 子任务中声明为浏览器证据的验证。浏览器可以连接 Mock 或真实环境，须同时看环境。 |
| `live_integration` | 子任务 `test-environment` 项的真实环境验证；仅覆盖该子任务的 Spec。 |
| `test_environment_acceptance` | 正常子投影保留为 `pending`，不由单仓 `live_integration` 升级为联合验收通过；子任务关联过期时可随整体标为 `stale`。 |
| `joint_acceptance` | 父层独立联合验收，按当前需求版本、契约及所有子任务绑定核验。 |
| `submitted` / `pushed` | 显式 Git 观察所得提交和远端分支状态。 |
| `deployed` | 子层不推断部署通过；父层固定 `not_observed`。 |

当前版本各子任务具备完整本地证据后，导出联合验收请求：

```bash
python3 /absolute/path/awesome-factory/tools/factory-task.py acceptance-request /absolute/path/task-records/customer-search \
  > /absolute/path/inputs/customer-search.acceptance-request.json
```

输出包含 `task_id`、`parent_revision`、父 `request_sha256`、父 `contract_sha256`、`repositories` 中每个子任务的绑定，以及计划中的 `checks`。它是验收输入，不是执行收据。子任务尚未完成本版本地验证时会阻断。

实际执行联合验收后，收据使用 `schema: factory-local/joint-acceptance/1`，原样保留上述五项绑定字段，填写非空 `executor`，将 `checks` 替换为实际结果。每条结果的 `id`、`environment` 必须与计划一致，`status` 使用 `passed`、`failed`、`NOT_RUN`、`pending` 或 `blocked`。已执行的 `passed`/`failed` 项必须提供非空产物，格式例如：

```json
{
  "id": "test-customer-query",
  "environment": "test-environment",
  "status": "NOT_RUN",
  "artifacts": []
}
```

上例明确表示未执行。真实产物条目形如 `{"path": "logs/test-customer-query.log", "sha256": "实际文件的64位SHA256"}`，路径相对收据目录，不能是绝对路径、越界路径或符号链接。提交真实结果时替换状态并核对文件摘要，不得仅编辑状态制造通过。遗漏必验项会保持 `pending`，Mock 项不能改名为测试环境项。评估收据：

```bash
python3 /absolute/path/awesome-factory/tools/factory-task.py status /absolute/path/task-records/customer-search \
  --evidence /absolute/path/inputs/customer-search.joint-acceptance.json
```

提交和推送由业务仓自己的授权流程完成，本工具随后只读观察 `origin` 的指定分支：

```bash
python3 /absolute/path/awesome-factory/tools/factory-task.py observe-git /absolute/path/task-records/customer-search \
  --repository server --target-ref refs/heads/feature/customer-search
python3 /absolute/path/awesome-factory/tools/factory-task.py observe-git /absolute/path/task-records/customer-search \
  --repository admin --target-ref refs/heads/feature/customer-search
```

只有工作区干净时，当前 HEAD 才记录为 `committed_sha`；远端指定分支摘要与 HEAD 一致时才记录推送通过。观察绑定当前仓库、HEAD、源码摘要与父修订。后续源码或修订改变会使旧观察失效，须重新观察；本地/远端提交存在不证明已部署，也不证明历史验证收据覆盖该提交。命令不会执行提交、推送、合并、部署或数据库操作。

`run` 实际启动子进程并正常返回时输出 `child_exit_code`，CLI 返回子进程实际退出码；已有有效阶段证据而无需重跑时直接返回状态，不产生新退出码。子进程返回 0 仍须查看各证据维度。协作输入、Runner 或证据检查阻断通常返回 2。超时先终止进程组，等待最多 5 秒后升级强制终止并保存日志；人工中断也保存中断状态。完整调用记录位于父目录 `calls/<call-id>/` 的 `stdout.log`、`stderr.log`、`result.json`，正常退出还保存 `child-result.json`，父目录 `delivery.json` 保存该次返回的状态投影。读取最新状态仍应使用 `status`。

## 保存布局与升级

父任务目录保存以下记录：

```text
customer-search/
  task.json
  current-requirement.md
  revisions/1/
    request.md
    plan.json
    contracts.json
    revision.json
  revisions/2/
    request.md
    plan.json
    contracts.json
    confirmation.txt
    revision.json
  calls/<call-id>/
  observations/<observation-id>.json
  observations/server.json
  observations/admin.json
  delivery.json
```

`revision.json` 的 `inputs` 逐项保存输入摘要，`previous` 连接父版本，`runtime` 绑定参与校验的公共模块，其中包含原生分类所用的 `runner.py`。读取时核验历史链、输入、运行时和当前契约来源；运行时升级后应审核并重新建立任务，不自动复用旧收据。`current-requirement.md` 方便查看，执行依据仍是当前 `revisions/N/request.md`。

各业务子任务的阶段快照使用新布局：

```text
artifacts/factory-local/customer-api-r1/
  coordinated-request.md
  run-state.json
  stage-receipts.json
  attempts/<attempt-id>/
    request.md
    state.json
    manifest.json
    outputs/requirement/
    outputs/spec/
    outputs/spec-review/
    outputs/implement/
    outputs/review/
    outputs/verify/
    final/result.json
```

`stage-receipts.json` 中每个阶段的 `artifact_dir` 指向 `attempts/<attempt-id>/outputs/<stage>`。按阶段隔离可避免同名文件在后续阶段覆盖较早快照；投影同时核对阶段收据、manifest、当前文件与归档摘要。旧的扁平 `outputs/` 收据不迁移、不重写、不自动视为新布局有效，应保留历史并按当前运行时从所需阶段重新执行；前置收据不兼容时从 classify 重跑。

### Spec 校验失败后如何恢复

子任务因 Spec 内容校验失败时，可在该业务仓沿用相同任务名、需求文件和原授权范围运行 `--resume --only-stage spec`。如果上次失败归档与本次 Spec 输入一致，运行器会为可识别的错误生成 `attempts/<本次尝试>/spec-validation-feedback.json`。例如，人工验证步骤误写成单个字符串时，文件会指出需要修改的 `verification[i].steps`。验收项引用无效需求编号时，文件会指出对应的 `acceptance[i].requirement_ids`，并列出本轮有效的需求行为编号。当上次有内容校验报告，而绑定的源码或其他 Spec 输入已变化，恢复会在调用模型前停止，并保留原失败记录。核对变化后，可显式使用 `--from-stage spec --only-stage spec` 按当前输入重算。修正后的 Spec 仍须重新通过内容校验。独立审查的结果另见 `spec-review-result.json`。

### 如何核对源码完整性收据

Spec 中的 `executor: source-integrity` 表示计划执行源码完整性检查。执行后，`verification-result.json` 用 `executor_selector` 保留该选择，用 `executor` 记录实际收据签发者。原生检查的签发者为 `factory-source-integrity`。如遇旧格式摘要，父任务仅对当前验证尝试中与 Spec 对应的原生完整性归档识别旧名称，并核对原始收据、证据文件及其摘要。该检查覆盖源码变更范围。业务行为和测试环境验收各自使用对应的证据。
