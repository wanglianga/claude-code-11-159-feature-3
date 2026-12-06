# 印酷云 PrintFlow · 定制印刷业务应用

> 客户说“就按这个印”，必须对应**一份确定的文件、纸张和数量**。
> 本项目实现了一条带严格状态机的定制印刷业务链：
> **客户下单 → 客服整数分报价（含有效期）→ 客户接受后规格冻结 → 印前上传校样（新身份+内容摘要+字节校验）→ 内审与客户对同一当前版本双审 → 两方齐签生成一次性生产许可 → 车间争领一次并记录操作者/开工时刻 → 连续序号登记产出（应交份 + 另加试样）→ 独立质检员按固定单元抽检放行/隔离 → 隔离返工补产与坏件报废闭合 → 配送只领已放行应交份**，
> 以及规格变更（停工/重审）、开工后取消受理、并发竞争、下载权限、重启续办、配送后质量追查等完整受理结果。
>
> **质检与返工要点（本批新增）**：车间“印完 100 份”只是生产完成，质检未放行的箱子不能被配送当成可交货。
> 系统在开工前用唯一一套固定策略（每单元最多 20 份连续应交份、另加 2 份带关联序号试样）写定全部质检单元，
> 失败后不能临时拆小改称合格；试样独立计数、不占客户订购数量；质检四项固定检查任一不合格整单元隔离；
> 质检员不能批准自己刚生产的单元，复核须另一名质检员且原意见永久保留；返工合格件只抵原应交缺口，坏件报废/返修闭合。

技术栈：**React 18 + TypeScript + Vite**（六个业务工作台页面 + 登录/身份切换）｜ **FastAPI + SQLite（显式事务）**｜ 本地受控附件目录（真实文件字节 + SHA-256）｜ Docker / Compose 一键启动。

> 按题目要求，不实现拼版与专业 PDF 渲染；校样样例为可在浏览器直接预览的 PNG，并附简单附件清单与真实下载权限。

---

## 1. 目录结构

```
/workspace/159
├── Dockerfile & docker-compose.yml      # 一键容器化（多阶段构建前端 + FastAPI 单端口托管）
├── README.md
├── backend/
│   ├── requirements.txt
│   ├── pytest.ini
│   ├── app/
│   │   ├── main.py                      # FastAPI 入口、异常处理、CORS、SPA 托管、启动播种
│   │   ├── config.py / db.py            # 配置、SQLite schema、连接与显式事务
│   │   ├── security.py                  # PBKDF2 密码哈希 + HMAC 无状态令牌（密钥持久化）
│   │   ├── storage.py / pngutil.py     # 受控附件存储/哈希校验 / 纯标准库 PNG 样例生成
│   │   ├── schemas.py / deps.py         # 请求模型 / 认证与角色依赖
│   │   ├── errors.py / audit.py         # 业务错误 / 审计事件与角色待办派生
│   │   ├── serializers.py               # 行→JSON、完整性报告、规格哈希
│   │   ├── workflow.py                  # 订单/报价/双审/许可/工单状态机与事务
│   │   ├── qc.py                        # 质检单元/抽检/隔离/返工/报废/放行/配送/追查（本批核心）
│   │   ├── seed.py                      # 9 个演示账号 + 覆盖全状态订单（含质检闭环/隔离待审批）与真实 PNG
│   │   └── routers/                     # auth / orders / proofs / workshop / qc / files
│   ├── tests/                           # 46 个 pytest 用例（含并发线程竞争、质检返工配送规则）
│   └── scripts/demo_scenario.py         # 真实 HTTP 端到端时序/竞争/权限/质检返工场景，产出时间线 JSON
└── frontend/
    ├── package.json / vite.config.ts / tsconfig.json
    └── src/
        ├── App.tsx / main.tsx / store.tsx / api.ts / types.ts / index.css
        ├── components/（ui、business 规格表单/校样/时间线、qc 质检单元表/四项检查/对账卡、WorkshopQcPanel）
        └── pages/（Login、CustomerPage、ServicePage、PrepressPage、WorkshopPage、QcPage、DeliveryPage）
```

运行期数据默认在仓库 `data/`（SQLite `printshop.db`、`attachments/`、`scenario-timeline.json`、`.secret_key`）；
容器内由 `PRINT_DATA_DIR=/data` 指向命名卷。

---

## 2. 一键启动（Docker / Compose，推荐）

环境需安装 Docker 与 Docker Compose 插件。在仓库根目录：

```bash
docker compose up --build
# 首次构建约 3–8 分钟（Node 构建前端 + pip 安装后端依赖）
```

启动后：

- 业务平台（前端 + API 同端口）：<http://localhost:8000>
- Swagger / OpenAPI 3.x 文档：<http://localhost:8000/docs>（`/openapi.json`）
- 健康检查：<http://localhost:8000/api/health>

数据持久化在 Docker 卷 `printshop-data`；首次启动自动建表并写入演示账号与样例。
停止：`docker compose down`；连同数据清除：`docker compose down -v`。

> 本交付所在的验证容器内**没有 Docker CLI / 守护进程**，因此 Docker 镜像未在该环境实际构建；
> 已用下方“本地开发”方式对同一套代码完成全部运行与验证（见第 6 节真实结果）。Dockerfile 与 Compose 按标准多阶段/卷/健康检查编写，可直接在带 Docker 的环境执行。

---

## 3. 本地开发启动（已在本环境实际执行）

预装运行时（题目环境固定入口）：Python `/opt/python-3.12/bin/python3`（3.12.10）、Node `/opt/node-22/bin/node`（22.14.0）。

### 3.1 后端

```bash
cd /workspace/159/backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt \
  -i https://pypi.tuna.tsinghua.edu.cn/simple
.venv/bin/python -m app.seed                 # 可选：手动建库+播种（服务启动时也会自动播种，幂等）
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

> 若以 `node` 用户运行且 `/home/node/.npm` 等目录不可写，pip 不受影响；前端 npm 可加
> `--cache /tmp/npm-cache`。pip 已配置清华源，npm 已配置 npmmirror。

### 3.2 前端（两种方式）

方式 A —— 开发服务器（热更新，`/api` 代理到 8000）：

```bash
cd /workspace/159/frontend
/opt/node-22/bin/npm install
/opt/node-22/bin/npm run dev                 # http://127.0.0.1:5173
```

方式 B —— 构建后由 FastAPI 单端口托管（与 Docker 一致）：

```bash
cd /workspace/159/frontend
/opt/node-22/bin/npm run build               # 产出 frontend/dist
# 再启动后端，访问 http://127.0.0.1:8000 即为完整应用
```

---

## 4. 测试账号（密码均为 `demo1234`）

登录页提供九张“一键切换身份”卡片；顶栏头像菜单也可随时切换演示身份（页面按用户 id 重新加载其权限与待办）。

| 用户名 | 姓名 | 角色 | 说明 / 演示重点 |
| --- | --- | --- | --- |
| `customer` | 王晓明 | 客户 | 主要客户：待接受报价（含 1 个已过期报价）、待批校样、换稿失效历史、变更/取消、质检后数量对账 |
| `customer2` | 李婉 | 客户 | 第二客户，用于验证**跨客户下载 403** 与自有订单 |
| `service` | 林客服 | 客服 | 待报价队列、变更/取消受理；**“交期与返工”页审批返工单、看数量看板** |
| `prepress` | 陈印前 | 印前 | 上传校样、字节完整性、内审通过/退改、送客户（串行/并行） |
| `workshop` | 赵机长 | 车间（WS-01） | 领许可开工、**连续序号登记产出/补交试样/发起返工/领返工许可**；持有进行中工单 |
| `workshop2` | 孙岗 | 车间（WS-02） | 与 `workshop` 并发争领同一许可的“第二浏览器” |
| `qc` | 周质检 | 质检员（QC-01） | **待检/隔离队列、四项检查办理、报废、追查闭合**；不能检自产单元 |
| `qc2` | 吴复核 | 质检员（QC-02） | **复核岗**：复核须与初检不同人，原意见保留、失败记录不可覆盖 |
| `delivery` | 郑配送 | 配送员（DLV-01） | **只看/只领已放行应交份**，待检隔离件不可交付 |

> 生产（车间）与质检（qc/qc2）是两个独立角色：质检员不能批准自己刚生产的单元；
> 客户对校样的批准也不能替代实物质检。种子含两名质检员以满足“复核须另一独立人”。

种子数据除原 14 个覆盖报价/双审/变更/取消各状态的订单外，新增两条质检链路：

- **质检闭环演示单（100 份 → 5 单元）**：前 3 单元随产试样合格放行、第 4 单元先“少试样”再补齐后放行、
  配送先领首单元、末单元污损整单元隔离 20 份 → 返工申请/客服批准/领返工许可补产/质检合格抵缺口/原坏件报废/
  配送补齐到 100，订单完结。
- **隔离返工待审批单（40 份 → 2 单元）**：首单元放行、末单元“错签样（内容与签样不一致）”隔离，返工单已提交待客服审批，
  供客服/质检/车间待办与“重复返工申请被拒”验证。

---

## 5. 业务规则与关键实现（对照题目）

1. **确定的文件/纸张/数量**：订单规格字段（纸张、尺寸名、毫米尺寸、单双面、整数份数、交付日）随需求提交；
   客服报价行 `quote_lines` 全部以**整数分** `amount_fen` 存储，报价带 `valid_from/valid_until` 与状态。
   客户接受报价即在事务内写入 `frozen_spec_json` 快照与规范化 SHA-256，订单进入 `frozen`。
2. **改规格走变更申请**：冻结后初始报价关闭（`ORDER_NOT_QUOTABLE`）；客户提交 `change_requests`（含新规格）
   → 客服出具变更报价 → 客户接受时 `spec_version+1`、更新冻结快照；同一事务内把旧规格校样的未完成请求
   置 `withdrawn`、旧批准 `valid=0`、未领取许可 `revoked`、已领取工单 `stopped` 并写停工原因。
   系统保证“旧价已接受”与“工单用新数量”不可能并存——许可绑定 `spec_version + spec_hash`，领取时双重核对。
3. **校样身份与字节**：每次上传都生成新 `proof_uuid`、订单内递增 `version_no` 与主文件 SHA-256；
   **文件名相同、字节不同仍是新版本**。文件写入受控目录（服务端内容寻址键，用户文件名只用于展示/下载头，杜绝路径穿越）。
   审批与合并/领取前对主文件、预览、全部附件做真实字节+摘要校验；**附件缺失或字节被改返回 409 `FILE_INTEGRITY_FAILED` 并阻止审批**。
   上传支持 `Idempotency-Key`，重复提交/网络重试返回同一校样身份；并发同键由 `BEGIN IMMEDIATE` 串行化裁决。
4. **一种送审组织，两条办理轨道**：每个校样版本固定有 `internal` 与 `customer` 两条 `review_tasks`。
   内审任务在上传时建立（真实请求时刻）；客户任务在印前点击“送客户”时激活（`requested_at`）。
   因此**串行**（先内审通过→再送客户→客户批）与**并行**（上传即送→两方各自办理）是同一模型的两种操作顺序，没有两套代码。
5. **合并放行条件**：仅当同一 `proof_version` `is_current=1`、属于当前 `spec_version`、字节完整，
   且两条任务均 `status=approved AND valid=1`（客户任务必须已送审）时，在审批事务内生成唯一 `permits`
   （`proof_version_id UNIQUE`，许可号 `PMT-{proof_id:06d}`）。客户打开图片只写 `viewed_at`（界面明确标注“查看≠批准”），
   任何“已查看”都不能替代显式批准。
6. **并行遇修改**：上传新版即取代同规格旧版——旧版 pending 任务撤回、已批准任务置失效；
   旧通知/旧版本页面展示历史样与“不可审批”遮罩，对旧任务的迟到办理返回 `409 REVIEW_NOT_PENDING`，客户必须对新版重审。
7. **车间一次性领取与并发**：`POST /api/workshop/permits/{id}/claim` 在 `BEGIN IMMEDIATE` 内复核
   订单未取消、许可 `issued`、规格哈希一致、同版双审有效、字节完整、无活动工单，
   再执行条件更新 `UPDATE permits ... WHERE id=? AND status='issued'`，以 `rowcount==1` 作为争领最终裁决；
   胜者创建 `work_orders`（`WO-{permit_id:06d}`），记录操作者 `operator_name`、工位、`claimed_at/started_at`（领取即确认开工）。
   败者收到 `409 ALREADY_CLAIMED` 及胜者姓名/时刻/工位。
8. **开工后不覆盖工单**：存在 `active` 工单时上传新校样直接 `409 ACTIVE_WORK_ORDER`；
   客户改稿/取消经申请→报价/受理后，旧工单保留为 `stopped` 记录（含原因与时刻），新规格走全新双审与新许可、新领取。
9. **权限分离与下载控制**：四类角色 + 客户数据归属。文件接口支持 `Authorization: Bearer` 与 `?access_token=`（供 `<img>`），
   客户只能下载本人订单文件，跨客户 403、匿名/伪造令牌 401；客服/印前/车间为生产协作角色可访问。
   所有越权角色调用返回 403。
10. **重启续办**：SQLite 文件 + WAL + 持久化 HMAC 密钥（`data/.secret_key`）；报价、待审、退改、许可、工单、
    幂等键、审计事件均落库。重启后待办由数据库状态实时派生，已领取工单可继续完工/被停工。
11. **真实请求与待办**：`audit_events` 记录每个动作（含操作者、角色、JSON 明细、UTC 毫秒时间），
    订单详情与各页面“流转记录”展示；`/api/auth/todos` 按角色从真实任务/申请状态派生待办（报价接受、客户审批、
    内审、待送客户、退改、变更报价、取消受理、可领许可、进行中/停工工单），不依赖按钮默认值制造取舍。
12. **质检单元、隔离、返工与配送（本批核心，对应“印完≠可交”）**：
    - **开工前固定唯一策略**：车间领取许可开工的同一事务内，`production_plans` + `qc_units` 一次性写定。
      全系统只实现一套策略——每单元最多 **20 份**连续应交份（`PRINT_QC_UNIT_SIZE` 可配，但运行内固定）、
      每单元另加 **2 份带关联序号试样**；末单元可小于 20。单元 = 同订单 + 同校样 + 同纸批的一段连续序号。
      计划幂等且不可重算，质检失败后**不能临时拆小**或把原单元改称合格，所有质检/隔离/返工/放行都按这套单元追踪。
    - **连续序号登记、试样不占订购**：应交份(`due`)与试样(`sample`)在 `produced_items` 内各自连续计号；
      应交份断档报 `SEQ_GAP`；试样随单元最后一份一起完成，独立计数、不计入客户订购数量。
      少试样时单元 `ready_for_qc=false`，质检返回 `409 SAMPLES_MISSING`，车间只能补足到 2 份（不能多占）。
    - **四项固定检查与整单元隔离**：检查字段固定为**内容与签样一致 / 纸张 / 双面方向 / 污损**，
      任一不合格整单元 `quarantined`、`released_qty=0`、应交份置 `defect`；必须记录照片或文字说明（否则 `400 EVIDENCE_REQUIRED`）。
      检查记录只增不改：复核另起 `is_recheck=1` 记录并保留原意见/复核人，失败记录不能被原操作员删除或覆盖重录。
    - **独立角色**：质检员(`qc`)与车间(`workshop`)是两个角色，`claimed_by_id==inspector` 时禁止质检（自产不能自批）；
      复核必须由**另一名**质检员办理；客户对校样的批准不替代实物质检。
    - **返工闭环**：返工单写明**原隔离单元、允许重做数量（≤隔离应交份）、原因、成本承担**；
      客服批准后按同订单同校样签发一张 `permit_kind='rework'` 的返工专用许可，车间领取生成返工补产单元（指向原隔离单元）。
      返工合格件质检通过后**只抵原应交缺口**（`released` 不超过订购），原坏件转**报废**或经客服批准**返修**，实物状态置 `closed` 闭合，
      坏件与新好件不会被加成可交。同一隔离单元进行中的返工单重复申请返回 `409 REWORK_ALREADY_OPEN`。
    - **配送只领已放行**：`/api/delivery/deliverable` 仅返回 `released_qty - 已领 > 0` 的单元；
      待检/隔离/未检完单元领取返回 `409 UNIT_NOT_RELEASED`，**未检完不得提前交付**。
      订单在客户订购数量全部由已放行份配送领走后才 `completed`（生产完工不再直接完结订单）。
    - **配送后质量追查**：已被配送领走的单元若复核判不合格，无法撤回实物，自动开立 `quality_traces` 待闭合追查；
      数量对账 `quality_summary` 给出订购/未投产/试样耗用/待检占用/隔离/报废/已放行/已实交/待交缺口，并校验
      `released≤ordered`、`delivered≤released`、最终 `delivered==ordered`。
    - **虚构规则声明**：两份试样是合同约定的抽检规则，系统不声称两份样本能统计证明全批无缺陷。
    - **单元粒度对照（解释为何固定 20/单元）**：以 100 份、每分钟完成 20 份、试样随各单元最后一份完成为例——
      若按 100 份成 1 个大单元：第 5 分钟才齐、只用 2 份试样，但末单元一旦发现污损要**整 100 份隔离**，前段合格品也被拖住；
      若按连续 20 份成单元（本系统唯一策略）：第 1 分钟即可放行前 20 份、让合格品早离待检区，全单 5 个单元共 **10 份试样**，
      末单元污损只隔离**最后 20 份**，显著缩小失败隔离范围。代价是试样与抽检次数更多。系统只实现 20 份这一套，
      开工前写定后不得在失败后临时改切 100 份策略。

---

## 6. 验证方式与**实际执行结果**（本环境真实运行）

### 6.1 后端自动化测试（46 个用例，全部通过）

```bash
cd /workspace/159/backend
.venv/bin/python -m pytest tests/ -q
# 结果：46 passed
```

覆盖：登录/角色隔离、参数校验、整数分报价与合计、接受冻结、过期/被取代报价、变更全流程与重复申请、
取消受理、客户隔离；串行/并行合并、退改必填意见与 rework 待办、同名换稿新身份+旧批准失效+旧许可撤销、
pending 请求撤回与迟到批准拒绝、**字节篡改/附件缺失阻止审批**、幂等上传、冻结前上传拦截；
**两线程争领同一许可仅一个成功**、并发批准与换稿一致性、开工后上传拦截、变更接受后旧工单停工+新规格重审领取、
开工后取消停机、**完工不再直接完结订单（须质检放行+配送领齐）**；**跨客户下载 403 / 匿名 401 / query token 预览 / PNG 魔数与摘要头一致**；
新连接与新 TestClient 持久化、九角色待办派生。

新增 `tests/test_qc_workflow.py`（14 个用例）专测质检/返工/配送：开工前固定单元且不可重生成、末单元可更小、
**试样不占订购量**、少试样拦截与补足、角色分权、**自产不能自批**、任一固定字段不合格整单元隔离且必须留证、
**复核另起记录保留原意见且须另一质检员**、配送前复核失败撤回放行、**配送后复核失败自动开质量追查**、
返工合格件抵缺口+坏件报废不重复计可交、100 份末单元隔离的数字对账、未投产 vs 待检占用口径、各角色待办派生。

### 6.2 真实 HTTP 端到端场景脚本（39/39 断言通过）

先启动后端（第 3.1 节），然后：

```bash
cd /workspace/159/backend
.venv/bin/python scripts/demo_scenario.py http://127.0.0.1:8000
# 产物：data/scenario-timeline.json（真实时间线事件 + 39 条断言，含 18 条质检/返工/配送断言）
```

脚本对运行中的服务发真实请求，并用 **1 秒真实睡眠代表 1 个业务分钟（60 倍压缩）**，时间戳全部取自服务端记录：

- **S1 串行无改样单**：上传后内审 2 分钟批准（此时客户未送审、不放行）→ 送客户 → 客户 5 分钟批准 → 齐签；
  实测上传→放行 **7.41s 墙钟（映射 ≈7 逻辑分钟）**，客户请求→批准 5.12s。
- **S2 并行无改样单**：上传即同版送客户；内审第 2 分钟批准（不放行）；客户第 5 分钟批准 → 合并；
  实测上传→放行 **5.36s（映射 ≈5 逻辑分钟）**，与串行形成对照。
- **S3A 并行第 2 分钟内审发现错字**：客户在第 ~1.5 分钟已明确批准 v1（真实记录），内审退改后同名上传 v2
  → 核验旧客户批准 `status=approved, valid=false`（失去当前效力）、旧任务再批准 `409 REVIEW_NOT_PENDING`、v2 双审后许可绑定新稿。
- **S3B**：客户仅查看（`viewed_at` 记录、未批准）即换稿 → 旧客户任务 `withdrawn`，迟到批准被拒，v2 正常放行。
- **R1 双浏览器争领**：`workshop`(WS-01) 与 `workshop2`(WS-02) 用屏障并发领取同一许可 →
  实测 **workshop2（孙岗）200 领取成功（WO-000012，含操作者与开工时刻），workshop 收到 409 ALREADY_CLAIMED 并带回胜者信息**。
- **P1 下载权限**：本人 200 且字节为真实 PNG（`\x89PNG` 魔数）、`X-Content-SHA256` 与库内一致；
  跨客户 403、匿名 401、`?access_token=` 预览 200。
- **QC 质检/隔离/返工/配送（60 份 → 3 单元，18 条断言全过）**：
  开工即固定 3 个 20 份单元（各 2 试样）；单元 1 先少一试样被 `SAMPLES_MISSING` 拦截、补齐后放行；
  车间账号自检 403、独立质检员放行；末单元“错签样（内容不符）”整单元隔离，隔离件配送 `UNIT_NOT_RELEASED` 被拒；
  首次返工成功、重复返工 `REWORK_ALREADY_OPEN` 被拒；另一质检员复核另起记录且原意见保留；
  客服批准签发返工许可→车间领取补产→质检合格抵缺口→原坏件报废闭合；可配送量恰为 60（坏件不计）；
  最终数量对回 `ordered=released=delivered=60`、`scrapped=20`、缺口 0；配送领走后复核失败自动开立质量追查。

### 6.3 前端构建与接口联调

```bash
cd /workspace/159/frontend
/opt/node-22/bin/npm run build     # tsc --noEmit 严格类型检查 + vite build 成功
# 产物 dist/index.html + assets/index-*.js (≈247 KB) + css (≈16.5 KB)
```

本批实际验证：`tsc --noEmit` 零类型错误、`vite build` 成功（45 个模块）；构建产物由 FastAPI 单端口托管，
`GET /api/health` 返回 `frontend_dist` 指向本产物。对运行中的服务用真实登录令牌 curl 验证新角色接口：

- 质检员 `GET /api/qc/queue` 正确返回待检/隔离单元；
- 配送员 `GET /api/delivery/deliverable` 仅返回已放行且有余量的单元（隔离/待检单元不出现）；
- 客服 `GET /api/service/quality-board` 返回进入质检订单的数量对账行（含未投产/待检占用/隔离/已放行/已交出/缺口）；
- 越权访问（如车间调质检、质检员调配送、质检员调客服看板）均返回 403 `ROLE_FORBIDDEN`。

> 验证容器无系统 Chromium，故未做像素级浏览器截图；前端以 React 严格类型检查 + 生产构建 +
> FastAPI 静态托管 + 上述真实接口/端到端场景共同覆盖运行时。

### 6.4 重启续办实测

停止并重新启动 uvicorn 后：`workshop2` 仍能查到争领胜出的 `WO-000012 active（孙岗 WS-02）`，
种子工单 WO-000002/000003 active、WO-000004 stopped 均在；客户待办（报价、客户审批、取消受理）完整可继续办理。

> 说明：本环境无 Docker CLI，故未执行镜像构建；无系统浏览器，UI 运行时以 `tsc` 严格检查、生产构建、
> FastAPI 静态托管 HTTP 冒烟与接口级/场景级自动化验证覆盖。若在有 Docker 的机器执行 `docker compose up --build`，
> 即得到可访问的完整应用。

---

## 7. 主要 API（OpenAPI 见 `/docs`）

- 认证：`POST /api/auth/login`、`GET /api/auth/me`、`GET /api/auth/todos`
- 订单：`POST/GET /api/orders`、`GET /api/orders/{id}`、`GET /api/orders/{id}/timeline`
- 报价：`POST /api/orders/{id}/quotes`（客服）、`POST /api/quotes/{id}/accept`（客户，初始/变更通用）
- 变更：`POST /api/orders/{id}/change-requests`、`POST /api/change-requests/{id}/quote|reject|withdraw`
- 取消：`POST /api/orders/{id}/cancel-requests`、`POST /api/cancel-requests/{id}/handle`
- 客服队列：`GET /api/service/queues`
- 校样：`POST /api/proofs/upload`（multipart，`Idempotency-Key` 可选）、`GET /api/proofs/{id}`、
  `POST /api/proofs/{id}/send-customer|view`、`POST /api/reviews/{taskId}/decide`
- 车间：`GET /api/workshop/permits`、`POST /api/workshop/permits/{id}/claim`、
  `GET /api/workshop/work-orders`、`POST /api/workshop/work-orders/{id}/complete`
- 质检/返工/配送（本批）：
  - 产出与试样（车间）：`POST /api/workshop/units/{id}/produce`、`POST /api/workshop/units/{id}/samples`、
    `GET /api/workshop/rework-permits`、`GET /api/workshop/reworks`
  - 质检（qc/qc2）：`GET /api/qc/queue`、`POST /api/qc/units/{id}/inspect|recheck|dispose`、
    `GET /api/qc/units/{id}/inspections`、`POST /api/qc/photos`
  - 返工：`POST /api/qc/units/{id}/rework`（车间）、`GET /api/service/reworks`、
    `POST /api/rework/{id}/decide`（客服）、`POST /api/rework-permits/{id}/claim`（车间）
  - 数量与追查：`GET /api/qc/orders/{id}/units|summary|traces`、
    `POST /api/qc/orders/{id}/traces`、`POST /api/qc/traces/{id}/close`、`GET /api/service/quality-board`
  - 配送（delivery）：`GET /api/delivery/deliverable`、`POST /api/delivery/units/{id}/pick`
- 文件：`GET /api/files/{id}/content?inline=1|download=1&access_token=`

错误统一为 `{"error": {"code": "...", "message": "...", ...}}`，关键 code：
`BAD_CREDENTIALS / UNAUTHORIZED / FORBIDDEN / ROLE_FORBIDDEN / VALIDATION_ERROR /
QUOTE_EXPIRED / QUOTE_SUPERSEDED / ORDER_NOT_QUOTABLE / SPEC_NOT_FROZEN / CHANGE_ALREADY_OPEN /
CANCEL_ALREADY_OPEN / FILE_INTEGRITY_FAILED / NOT_SENT_TO_CUSTOMER / REVIEW_NOT_PENDING /
ACTIVE_WORK_ORDER / ALREADY_CLAIMED / SPEC_MISMATCH / ORDER_CANCELLED / IDEMPOTENCY_CONFLICT /
SEQ_GAP / SAMPLES_MISSING / SAMPLES_COMPLETE / UNIT_NOT_PRODUCED / EVIDENCE_REQUIRED /
UNIT_NOT_INSPECTABLE / UNIT_NOT_RELEASED / PICK_EXCEEDS_RELEASED / UNIT_NOT_QUARANTINED /
REWORK_ALREADY_OPEN / REWORK_NOT_OPEN / REWORK_NOT_APPROVED / REDO_QTY_INVALID /
NO_DEFECT_ITEMS / TRACE_CLOSED`。

---

## 8. 演示建议路径（约 5 分钟走完全链路）

1. 登录页点 **王晓明（客户）**：看待办与 ORD-000004 的 ¥920.00 报价行 → 接受 → 规格冻结；
   打开 ORD-000003（已查看未批准）对校样点“明确批准”或“退改”。
2. 顶栏切换 **陈印前（印前）**：在 ORD-000011 上传一张 PNG（可改字/换色后用同名再传一次）→
   内审通过 → 点“送客户”（串行）；或在新单上传后直接“送客户”（并行）。
3. 切换 **王晓明**：对新校样批准 → 出现生产许可。
4. 切换 **赵机长（车间 WS-01）**：在看板领取许可并开工；可再开一个无痕窗口登录 **孙岗（WS-02）** 争领同一许可，看到 409 结果。
5. 切换 **林客服**：处理 ORD-000010 取消受理（ORD-000010 尚在待报价）或 ORD-000007 的变更报价；
   接受变更后到车间页查看 ORD-000013/ORD-000007 的停工工单与重新放行流程。
6. **质检返工配送链路（本批主链路）**：
   - 切 **赵机长（车间）**：在“质检生产”面板对单元点“登记产出（含试样）”，或先“仅产应交份”再“补交试样”；
     对隔离单元点“发起返工”，客服批准后在“返工生产许可”区点“领取并补产”。
   - 切 **周质检（qc）/ 吴复核（qc2）**：在待检队列对四项检查逐项勾选并填说明（可传缺陷照片）→ 任一不合格整单元隔离；
     用另一质检员点“复核/纠错”，查看“检查记录”里原意见与复核记录并存；对坏件点“实物处置→报废”。
   - 切 **林客服（客服）**：打开“交期与返工”页审批返工单，看数量看板（未投产/待检占用/隔离/已放行/已交出/缺口）。
   - 切 **郑配送（配送）**：只看到已放行单元，按可领份数领取；待检/隔离单元不会出现，未检完无法提前交付。
   - 种子“质检闭环演示·会员手册 100 份”可直接看到末单元污损→返工→报废→配送补齐 100 的完整闭环。
7. 运行 `scripts/demo_scenario.py` 可一键复现 7/5 分钟时序、竞争/权限断言与质检返工配送全链路（39 条断言），查看 `data/scenario-timeline.json`。
