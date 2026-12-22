# kb-governance（知识库治理看板）

面向企业知识库专员与各业务组的**只读治理看板工具**（ADR-0004）。  
通过扫描共享盘上的各组知识库、原始资料、进度卡、批量建库报告与发号机，自动生成可双击离线打开的 HTML 总看板与各组看板。

> **安全边界**：本工具全程只读扫描，**不会修改**任何知识库正文、台账或原始资料，只写入 `--out` 和 `--group-out` 指定的看板文件。

---

## 一、常用 Prompt（直接复制给 AI 用）

### 1. 日常刷新共享盘看板
```text
用 kb-governance 刷新共享盘的治理看板，配置文件用 <你的hub-config.json路径>，总看板输出到 <共享盘_治理总览路径>，各组看板输出到 <共享盘各组看板路径>。跑完告诉我项目总数、各分堆数量以及有没有读取报错。
```

### 2. 先给已建库做体检补摘要，再刷新看板
```text
先用 compile-enterprise-knowledge 的 scripts/kb_status.py 给 <各组知识库目录> 做一次月度体检（补齐 kb-summary.json），完成后再用 kb-governance 刷新共享盘治理看板，最后汇总哪些库有红灯或断链。
```

### 3. 只在本机预览（不改动共享盘看板）
```text
用 kb-governance 扫描 <你的hub-config.json路径>，把预览看板输出到 kb-governance 目录下的 _preview，不要动共享盘上的看板文件。
```

### 4. 深度检查（逐页查断链 / 逐文件核对原始资料变动）
```text
用 kb-governance 跑一次深度扫描（加上 --deep-links 和 --deep-raw-check），配置文件用 <你的hub-config.json路径>，先输出到 _preview 让我看看有哪些库真的有断链或原始资料深层变动。
```

### 5. 按「堆」一口气交给 AI 批量处理（不用逐个项目复制）
看板四堆标题栏自带 **「复制整堆指令」** 按钮，点一次即可复制带 `hub-index.json` 路径的批量 Prompt；也可以直接发给 AI：
```text
读取 <共享盘_治理总览路径>\hub-index.json 的 piles.auto（或 piles.optimizer / piles.specialist / piles.client），先一次性把这一堆的所有项目检查/预演并汇总方案给我，确认后再批量执行并刷新看板。
```

### 6. 初始化或新增分组配置
```text
帮我照着 kb-governance 里的 hub-config.example.json 新建一份本机配置 hub-config.local.json，把共享盘根路径改成 <共享盘根路径>，分组按 <组列表> 配置好，先跑一遍输出到 _preview 验证没有目录读取报错。
```

---

## 二、快速上手（命令行）

首次使用先复制示例配置并按实际路径填写（`hub-config.local.json` / `hub-config.prod.json` / `hub-config.test.json` 默认已被 `.gitignore` 忽略，不会误提交）：

```powershell
Copy-Item hub-config.example.json hub-config.local.json
```

### 1. 刷新共享盘看板（由知识库专员运行）

```powershell
cd <你的kb-governance目录>
python scripts\kb_hub.py scan `
  --config hub-config.local.json `
  --out "\\<共享服务器>\<共享目录>\_治理总览"
```

> 若配置中设置了 `"group_out": "各组看板"`（相对路径基于 `--out`，也可填绝对路径），各组看板会自动写入对应子目录，无需每次传 `--group-out`。

### 2. 只在本机预览

```powershell
cd <你的kb-governance目录>
python scripts\kb_hub.py scan --config hub-config.local.json --out _preview
```

### 3. 常用可选参数

| 参数 | 说明 |
|---|---|
| `--config <路径>` | 必填，治理扫描配置文件（参考 `hub-config.example.json`） |
| `--out <目录>` | 必填，输出 `总看板.html` 与 `hub-index.json` 的目录 |
| `--group-out <目录>` | 可选，各组看板输出目录（优先级：命令行 `--group-out` > 配置 `group_out` > `--out`；配置填相对路径时基于 `--out` 解析） |
| `--deep-links` | 逐页实时检查所有原件/Wiki 断链（网络盘上每库约 15–60 秒；默认直接读发布回执或 `kb-summary.json`） |
| `--deep-raw-check` | 逐个文件比对原始资料与 `初筛清单.csv` 的增删改（慢，按需使用） |
| `--no-raw-check` | 跳过原始资料变动比对 |

### 4. 配置只写共享盘根目录 + 组名

配置里写 `share_root`（共享盘根目录）和 `groups`（只写组名即可），其余目录按 batch-kb / compile 同一套规则自动找，新开工作区、新组、新批次都不用改配置：

| 自动找的目录 | 规则（和谁一致） |
|---|---|
| `<共享盘>\知识库\<组>` | 各组知识库（batch-kb 默认发布位置）；组名写法不统一也能归到配置里的组 |
| `<共享盘>\_进度\<组>` | 进度卡（compile `claim_id.default_progress_root`；batch-kb 和单库建库没指定时都写这里） |
| `<共享盘>\_发号机` | 发号机 |
| `<共享盘>\SEO-Runs` | 项目卡（项目号 ↔ 原始资料路径 ↔ 组 ↔ 负责人） |
| `<共享盘>\SEO-Runs\_批量建库记录` | 批量报告 |
| `<共享盘>\原始资料` | 原始资料；名字里带“X组”的子文件夹（如 `批量测试-五组`）当作该组的容器 |

配置里显式写的路径照样生效（测试盘的 `_测试进度`、`知识库\_测试\批量测试-九组` 就是这样补的）。还没建出来的目录不算读取失败；共享盘根目录连不上才报错。

### 5. 输出文件

- `总看板.html`：全部组总览 + 四堆分堆 + 扫描异常与发号机状态（给知识库专员看）
- `各组看板\<组>看板.html`：每组一份，只包含本组项目与本组分堆（配置文件 `groups` 中列出的组即使暂无已建库也会生成空看板）
- `hub-index.json`：结构化扫描结果 JSON，供核对或二次处理

---

## 三、分堆规则（四堆）

一个项目可以同时出现在多个堆里，按优先级（急 / 中 / 缓）排序：

| 分堆 | 归入条件 |
|---|---|
| **系统自动修** | 存在断链、断链未体检、缺少检索索引、官网抓取超期；附可直接复制给 AI 执行的命令（兼容 cmd / PowerShell 5.1 / PowerShell 7，默认先预演） |
| **优化师跟进** | 只有原始资料尚未建库、建库停下等人处理（batch-kb 的“失败 / 需人处理”）、进度停滞（超 `stall_hours` 未更新）、有问题待问客户但尚未出确认页 |
| **专员处理** | 含「内部待办（MAT / ANM / 待审）」小组（展示 `MAT x · ANM y · 待审 z`，按内部决策页状态自动切换「打开内部决策页（复制路径） / 复制生成指令 / 复制更新指令」，支持多项目 `governance-decisions.json` 用 `kb_hub.py intake --apply` 按 SHA 去重集中分发）；以及原始资料有变动需增量更新、更新停下/停滞、有新客户回传待更新进库、整理未处理段、项目号重复、极速版待补全完整版、负责人未填写、进度卡显示已发布但未纳入扫描范围 |
| **等待客户反馈** | 确认页已出且仍有待客户确认（CUS）问题，等待客户回复 |

---

## 四、扫描与状态判定机制

- **摘要优先（免全库重读）**：若库内 `05_数据与审核/70_构建状态/kb-summary.json` 新于台账、确认网页、配置与回执等文件，直接读取摘要，大幅缩短共享盘扫描时间。
- **最近发布与断链来源**：
  - 「最近发布」取 `release-receipt.json`（batch-kb 写）、`compile-enterprise-knowledge-receipt.json`、`知识库构建记录.jsonl` 三者中最新的时间；
  - 断链数取发布回执与 `kb-summary.json` 中较新的记录（加 `--deep-links` 时实时逐页检查）。
- **客户回传识别**：同时扫描库内 `交付客户/` 与 `SEO-Runs/<项目>/` 顶层的客户回传文件（`.json` / `.csv` / `.xlsx`），按 `sha256` 去重后与库内 `70_构建状态/applied-feedback.jsonl`（由 `apply_answers.py` 正式回填时写入、发布时同步进库）比对：有未回填文件显示「有新回传待更新」，全部回填并重发后显示「回传已处理」。
- **CUS 阶段细分分堆**：未关闭的 CUS 按台账阶段拆成三类——「待汇总 / 已导出待发」（尚未出页，进优化师跟进）、「已发待答」（进等待客户反馈）、「已答待核验」（客户已答但待核验或追问，进专员处理）。
- **原始资料对照与变动检查**：优先顺着 `run-info.json` / 发布回执找到初筛记录，再通过 `初筛设置.json` 的 `roots` 匹配原始资料（老库无此记录时回退按客户名匹配）；默认只比第一层目录，新增文件夹/顶层文件即可发现。
- **不靠名字对项目（内容运营命名不统一）**：读取 `record_roots`（一般是 `SEO-Runs`）下每个 `项目卡.json`，按里面的原始资料完整路径把原始资料文件夹、项目号、负责人、组连成一行；批量报告按「项目ID」对，进度卡按项目号对。只有没有项目卡的老项目才退回按客户名匹配。例：原始资料「示例公司知识库」= 批量清单「示例电子」= P-013。
- **组名归一**：`5组 / 五组 / 第五组 / 五组(测试)` 都归到 `groups` 里配置的同一组；共享文件夹（如公共测试区）里的库按项目卡的组显示到对应组看板。
- **进度卡与批量报告**：
  - 读取 `progress_roots` 下的进度卡，超过 `stall_hours`（默认 24 小时）未更新则标为「进度停滞」；batch-kb 的「失败 / 需人处理」显示为「建库中（需人处理）」黄灯（项目只是停下等人，不算失败），报错堆栈换成「程序报错（看本机日志）」；已发布库正在更新时挂在对应行上；
  - 没有进度卡的批次，兜底读取 `batch_report_roots` 下的 `03_批量建库报告.json`。
- **容错与过期提示**：
  - 组目录或进度目录尚未创建但上一级目录可达，不算读取失败；上一级不可达才报「统计不完整」；
  - 看板距离刷新时间超过 1 天，网页顶部会自动弹出过期提示。

---

## 五、配套能力（依赖 `compile-enterprise-knowledge`）

配置文件中的 `compile_scripts` 指向 `compile-enterprise-knowledge/scripts`，用于复用其只读统计与配套能力：

- **发号机**：`claim_id.py`（`claim` / `seed` / `show`），配置 `claim_root` 后看板顶部会展示已发到第几号及下一个可用编号。
- **进度卡**：`progress_card.py`，单库建库（`kb_next.py` / `publish_vault.py`）和批量建库（`batch-kb`）共用 `<组>\_进度`。
- **单库摘要**：每次发布和体检（`kb_status.py`）自动写入 `05_数据与审核/70_构建状态/kb-summary.json`。
- **老库补项目卡**：`claim_id.py adopt --claim-root <发号机> --vault-root <分组目录> [--apply]`。

---

## 六、目录结构与测试

```text
kb-governance/
├─ scripts/
│  └─ kb_hub.py              # 核心只读扫描、分堆与离线 HTML 渲染脚本
├─ assets/
│  └─ dashboard.html         # 离线单文件看板模板
├─ tests/
│  └─ test_kb_hub.py         # 单元测试
├─ hub-config.example.json   # 共享盘配置示例（复制后填入本机/内网路径）
└─ README.md
```

运行单元测试：

```powershell
cd <你的kb-governance目录>
python -m unittest discover -s tests -v
```

---

## 七、当前限制与后续计划

- 多台电脑同时抢号（发号机并发）尚待实测；
- 老库在 `applied-feedback.jsonl` 上线前已回填过的客户回传，会先显示「有新回传待更新」，需专员核对一次；
- 回传收件校验脚本、人工备注本、转交工具、定时自动刷新暂未纳入本阶段；
- 正式环境建议将各组看板输出到各自业务组目录并按组配置只读/访问权限。

### 客户页复核状态

看板读取各交付页文件头中的 customer-review 标志。全部为 verified 才显示已复核。旧页面无标志显示待复核，不能据此推断历史上无人检查。该标志仅记录生成状态，不校验后续人工编辑。回传和闭环状态仍按原流程计算。
