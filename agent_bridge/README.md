# agent_bridge · 离线核查工具

从虚构样本读取筛选条件、项目名单、议价提案和批次回执，按下一步行动生成[报告](../report.md)和[错误日志](../errors.log)。快速核对可搜索报告中的 `P7 / B18`。四行回执都有依据，但没有一行提供发送成功凭证。

## 一键验收

在含 `answer.md` 的交付根目录执行。实测 macOS arm64、Python 3.9.6，仅用标准库，无需联网、模型账号或密钥。其他环境可将 `/usr/bin/python3` 换为对应的 Python 3.9+ 解释器。

```sh
/usr/bin/python3 -B agent_bridge/test_agent_bridge.py
```

[测试与验收脚本](test_agent_bridge.py) 先跑全套单测，再在临时副本启动三次 CLI，哈希种子依次为 19、19、151。每轮检查样本未变，并将两个目录的报告和日志与交付原件逐字节比较。失败返回非零，原件保持不变。

单独运行 CLI 会覆盖交付根目录和脚本目录下的同名输出。可加 `--fixtures agent_bridge/fixtures/fixtures.json` 指定输入。试验坏输入请使用副本，文件级失败会清除两处旧报告。

```sh
/usr/bin/python3 -B agent_bridge/agent_bridge.py
/usr/bin/python3 -B -m unittest discover -s agent_bridge -v
```

两组专项可单独复查。下面的命令还会比较两处输出并打印行数、字节数和 SHA-256（macOS）。

```sh
PYTHONPATH=agent_bridge /usr/bin/python3 -B -m unittest test_agent_bridge.RoundTwo -v
PYTHONPATH=agent_bridge /usr/bin/python3 -B -m unittest test_agent_bridge.RoundThree -v
cmp report.md agent_bridge/report.md
cmp errors.log agent_bridge/errors.log
wc -lc report.md errors.log
shasum -a 256 report.md errors.log
```

**目录结构**　根目录有 [answer.md](../answer.md)、`report.md` 和 `errors.log`。`agent_bridge/` 下有本 README、`agent_bridge.py`、`test_agent_bridge.py`、[fixtures/fixtures.json](fixtures/fixtures.json) 和两份同名输出。

## 工作流与验收重点

```mermaid
flowchart LR
    A[本地 JSON] --> B[校验场景和参数]
    B --> C[call_tool]
    C --> D[Mock 筛选、邀请预演或报价核对]
    D --> E[核对响应与证据]
    A --> F[授权清单与逐行回执]
    F --> E
    E --> G[按第 2 题五类行动生成 report.md]
    B -->|异常| H[errors.log]
    C -->|服务错误| H
    E -->|证据异常| H
```

以 P7 / B18 为例，4 行均有可靠回执，能确认发送成功的有 0 行。第 1 行已入队，第 2 行缺邮箱，第 3 行与第 1 行共用邮箱，第 4 行需由服务端重试。报告按下一步分组，用批次与原行号可还原名单。

|核查点|规则与设计选择|[对应单测](test_agent_bridge.py)|
|---|---|---|
|筛选|仅布尔 true 通过，粉丝数降序，同值保留输入顺序，缺值排最后。重复 ID 的档案都隔离|test_default、test_conflicting_creator_is_isolated|
|邀请|仅按平台邮箱标识计数。201 个有效邮箱预览为 200 + 1，逐组人工确认。原始输入超过 1000 行整批拒绝|test_limits、test_capacity、test_plan_rejects_custom_addresses|
|议价|只比较数量，按原顺序展示，核价和确认留给人|test_length_only、test_amount_and_no_write|
|工具与故障|拒绝异常响应，401 停同一会话，403 拒绝本次，明确的 429 优先于费用标志|test_mock_transport_tampering、test_isolated、test_scope_and_wait、test_rate_limit_precedes_fee_flag|
|报告|逐行核查重复关联、预算重试、缺字段、脱敏与复现|test_outputs、test_conditional_receipt_fields、test_output_bytes_and_redaction|

## 本地实测结果

|检查|结果|
|---|---|
|编译与单测|编译成功，全套 76 项通过。单跑 RoundTwo 8 项、RoundThree 9 项均通过，两组已含在 76 项内|
|输入|15 位达人、3 个项目、1 个报价线程、8 条原始回执。14 个工具场景和 4 份授权批次清单|
|结构化判断|39 份，其中工具场景 27 份、批次汇总 4 份、清单逐行 8 份。含缺行的未知判断，不能按原始回执条数推算|
|报告顺序|可推进 15、需补信息 13、需人确认 9、越权拒绝 1、成本受限 1|
|模拟计数|分发 13，进入业务处理 9，付费调用 0。输入 11 因同会话失效未分发，7 至 10 在进入业务前停止|
|文件比较|三轮及两目录均与交付原件逐字节一致。报告 68 行、8160 字节，日志 14 行、519 字节。样本文件未变|

默认输出的 SHA-256 如下。

- `report.md`　`96cb069203f3d4b00b24f2b51206a00e8e0a3e4b15ea32391862f3a46a0d87e7`
- `errors.log`　`bd0bf69c9816aaf969e463d88337009da3976d4224a0fb292b78a104dbc4e6c2`

默认运行摘录，前两行为报告，末行为日志。

```text
| 输入 2 · P8 预演 第 4 行 C31 | 可推进 | 重复 (duplicate)，关联行 1，与前行共用邮箱，本行不另发 (duplicate_email)，2026-06-01T10:15:00+08:00 | 1 | 核查原记录，不重复创建邀请 |
| P7 / B18 第 4 行 C41 | 可推进 | 本轮失败 (failed)，版本 1，连续失败次数 1，本轮排空预算耗尽 (drain_budget_exceeded)，2026-06-01T10:15:00+08:00 | 1 | 需由服务端下一轮重试原任务，Agent 不重新创建邀请 |
receipt input=15 row=4 drain_budget_exceeded
```

**对照样本读报告**

- `asOf` 固定为 2026-06-01T10:15:00+08:00。输入 1 的美国组合条件和输入 14 的关键词均只命中 C11。输入 2 对应 P8。11 行中，第 1、9、10 行拟邀，另有跳过 1、重复 6、失败 1。T1 两项对两项仍需人核价，一项对两项提示少一项。
- 批次接在 14 个场景之后编号。按项目、批次和原行号跨分类查找。B18 至 B21 的可靠行数依次为 4/4、1/2、0/1、0/1，汇总置信度为 1、0.5、0、0。后三批分别缺行、同版冲突、过旧。置信度衡量证据完整性与可信度。

### 同一项目多次预演怎么查

按**输入序号、项目、原行号、达人**定位，关联行只在同一份名单中查找。默认样本的 C31 在输入 2 的 P8 第 4 行，关联该输入第 1 行 C11。报告按分类分节，两行可能相隔很远。输入序号来自运行上下文，未加入 `plan` 证据。自行渲染时用 `indices = []`，调用 `run(data, indices)` 后把同一份序号传给 `render(decisions, indices)`。

独立测试 `test_r03_two_previews` 把场景换成两次 P8 预演。`输入 1 · P8 预演 第 2 行 C31` 在名单 [C11, C31] 中与第 1 行邮箱重复。`输入 2 · P8 预演 第 2 行 C31` 在 [C41, C31] 中为拟邀。此处输入 1 只用于该测试，默认输入 1 是筛选。

### B18 邮箱关联自修记录

旧实现只检查引用行号和达人身份，曾把指向无邮箱行的关联判为可信。首修加入目标状态检查，但仍接受空正文失败。空正文检查与邮箱排重的先后顺序未知。当前 `batch_decisions` 只接受同批更早、不同达人、无重复入队冲突的可信入队或已认领预算失败记录，不查询当前邮箱。

下表为同一样本、同一命令在三个本地源码快照上的实跑摘录。版本用 `agent_bridge.py` 文件 SHA-256 前 12 位标识。表内为可靠回执数与清单行数之比，不能据此推算发送数。交付目录只含当前版，前两行是历史运行记录，缺少旧源码时无法独立重跑旧版。

|源码快照|第 3 行改指无邮箱行|第 1 行改空正文失败|原始入队|第 1 行改预算失败|
|---|---|---|---|---|
|初版 `5683fb4ea02c`|4/4|4/4|4/4|4/4|
|首修 `71b5b2385245`|3/4|4/4|4/4|4/4|
|当前 `0865e2cee05b`|3/4|3/4|4/4|4/4|

在交付根目录执行。每例从磁盘重新读取，只变更内存对象，输出依次为变体、第 3 行状态、行置信度、汇总置信度和可靠数。

```sh
PYTHONPATH=agent_bridge /usr/bin/python3 -B - <<'PY'
import agent_bridge as a
for case in ("no_email", "empty_content", "queued", "drain_budget_exceeded"):
    data = a.load()
    rows = data["invitationResults"]
    if case == "no_email":
        rows[2]["relatedRow"] = 2
    elif case != "queued":
        rows[0].update(status="failed", reason=case)
    b = a.batch_decisions(data, data["authorizedSnapshots"][0], 15, [])
    print(case, b[3]["evidence"][0]["status"], b[3]["confidence"],
          b[0]["confidence"], a.describe(b[0])[2].split("，")[0])
PY
```

当前版前两例均为 `unknown`、0、0.5、3/4，后两例均为 `duplicate`、1、1、4/4。以上仅记录本地模拟结果，不涉及真实用户或投递。

## 故障定位与接入限制

- `errors.log` 用安全序号、行号、原因码和可用等待秒数定位。达人和回执源记录分别独立编号。输入 12 单条 JSON 损坏、13 缺字段，分别记 `invalid_json`、`missing_field`，14 仍成功。可定位的异常历史仅阻止受影响行，无法定位时停止该计划。
- `duplicate_queue_conflict` 定位到具体行。按 `firstRow` 查同批首次出现的达人，对照原任务。后续同 ID 入队或已认领的记录保留原状态，行置信度为 0。该行不能支持后续邮箱关联。
- `batch_capacity_conflict` 每个异常批次只记一次，不给出错误行号。独立可信入队行超过 200 时，请核查该批的排重和容量。200 行入队加一次已认领预算失败会触发冲突，200 行入队加 800 行跳过则不会。冲突时汇总需人确认、置信度 0，逐行证据及原任务重试责任仍保留。
- 401 停同一会话并提示重新认证，403 拒绝访问，429 记录等待提示。本例等待至少 30 秒。CLI 不等待或重试。投递预算耗尽保留 failed，服务端下轮重试原任务。连续至少两次预算失败另请负责人核查。
- 整份 JSON 无法解析时退出 1，两处日志仅记 `file invalid_json`，两处旧报告移除。写入失败也退出 1，跨文件写入不保证原子性。请核对退出码和文件一致性。
- **真实 HTTPS 替换位置**在 [agent_bridge.py](agent_bridge.py) 的 `call_tool(tool_name, params)`。保留 `validate`，把 `mock_dispatch` 换为受信网关的三条固定路由，认证由网关注入。将 `checked_result` 中依赖本地 `trusted_result` 的比对替换为生产响应校验，按授权请求、响应结构和跨行规则独立复核。调整 `projections`、错误映射、判断和快照校验中的模拟来源限制，禁止直接改标签冒充生产。仅允许安全字段进入报告和日志。
- 当前 `scope`、模拟响应和授权清单均由样本提供。关键词规则可能漏判或误伤。未接真实模型、HTTPS、审批、配额计费、队列、发送或送达事件、订单及追踪服务。测试仅验证离线行为，生产仍需独立鉴权、归属校验和端到端验证。
