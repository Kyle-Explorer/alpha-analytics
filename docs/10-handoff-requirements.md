# Alpha Analytics 项目交接与需求文档

> 下文主要描述原本地模式。云端调度、备机切换和验收以 [云端采集和验收](11-cloud-collection.md) 为准。云端通过独立工作流异步检测事件和评分，合约指标缺失不再用历史值填充。


> **文档版本**：2026-12-16  
> **写给谁**：产品/业务负责人（Kyle）+ 接手优化与云端部署的技术同学  
> **代码仓库路径**：`alpha-analytics/`（Python 3，本地已长期运行采集）

---

## 1. 文档目的

Kyle 需要一位技术同学帮忙做两件事：

1. **优化**现有系统（性能、稳定性、配置安全等，见第 9 节技术债）。
2. **部署到云端**，实现「人不在、电脑关机也能持续采集」，并能安全访问看板。

本文档在现有 `docs/` 系列之上，**把业务目标、数据采集（核心）、运行方式、部署验收标准写在一处**，方便技术同学快速建立全局图，不必先通读全部细分文档。

**更细的运维/API/表结构**仍以 `docs/` 下各专题为准（文末索引）。

---

## 2. 产品是什么（业务语言）

### 2.1 一句话

**Alpha Analytics** 是面向 **Binance Alpha 代币** 的数据分析与监控工具：自动拉取公开接口里的币价、前十持仓占比、持币地址、合约资金费率等，写入本地数据库，再算「收割期」等策略分数，用网页看板展示，并支持邮件日报与采集故障告警。

### 2.2 要解决的业务问题

| 痛点 | 工具做法 |
|------|----------|
| Alpha 币多、变得快 | 自动同步代币列表；按 **0–10 级** 控制采集频率，控制 API 调用量 |
| 想识别「控盘收割」窗口 | **收割评分**（top10、负资金费率、资费间隔、OI 等） |
| 未上合约的币谁可能先上合约 | **Futures Probability（FP）** 排序模型 |
| 人工盯盘累 | Streamlit 看板 + 每日邮件日报 + 采集静默告警 |
| 离开 Alpha 列表的币（毕业上现货 / 下架） | 列表同步检测 + 生命周期事件与原因推断 |

### 2.3 明确 **不做** 的事

- **不是** LLM/大模型分析（只有 HTTP 请求币安等公开 API，无 AI token 消耗）。
- **不是** 自动交易（只读数据 + 展示 + 邮件）。
- **不是** 官方币安产品；依赖公开/网页 API，接口变更可能导致采集需适配。

### 2.4 业务成功标准（给部署/优化同学）

| 优先级 | 标准 |
|--------|------|
| P0 | 云端 **7×24** 运行采集调度器；`collector_last_success` 持续更新；失败时能邮件告警 |
| P0 | 数据库与历史快照 **可迁移**（当前单文件 SQLite，体积可达 **700MB+**） |
| P1 | 看板可安全外网或 VPN 访问（见 [08-deployment.md](08-deployment.md)） |
| P1 | 每日日报、采集 watchdog 与本地行为一致 |
| P2 | 外出守护截屏邮件（Playwright）— 内存占用高，低配 VPS 可关闭 |
| P2 | AHR999 宏观指标日采集（独立于 Alpha 主链路） |

---

## 3. 系统架构（技术总览）

```mermaid
flowchart TB
  subgraph processes [start_all.sh 启动的后台进程]
    SCH[collector/scheduler.py<br/>每 15min 一轮]
    DASH[Streamlit dashboard<br/>:8501]
    WD[collector/alerts.py<br/>watchdog]
    DR[collector/daily_report.py]
    AWAY[collector/away_snapshot_report.py<br/>Playwright]
    AHR[collector/ahr999_scheduler.py]
  end

  subgraph collector_core [单轮采集核心 fetch_snapshots]
    TL[sync_token_list]
    SU[sync_spot_universe]
    SN[逐币快照 Dynamic + Futures]
    TIER[auto_assign_tiers 等]
    EVT[events + scorer + backtest]
  end

  API[Binance 公开 API] --> SCH
  SCH --> collector_core
  collector_core --> DB[(SQLite<br/>data/alpha_analytics.db)]
  DB --> DASH
  WD --> SCH
  DR --> DB
  AWAY --> DASH
  AHR --> DB
```

### 3.1 技术栈

| 层次 | 选型 |
|------|------|
| 语言 | Python 3.13+（项目用 venv） |
| HTTP | `httpx` 同步客户端 + 可配置延迟/重试 |
| 数据库 | SQLite（`data/alpha_analytics.db`） |
| 看板 | Streamlit + Plotly + Pandas |
| 定时 | 自研循环（`scheduler.py`），非独立 Celery |
| 截屏邮件 | Playwright Chromium（外出守护） |
| 测试 | `pytest`（`tests/`） |
| 配置 | `config.yaml` + 可选 `config.local.yaml` 覆盖；`labels.yaml` 只看板文案 |

依赖见根目录 `requirements.txt`。

### 3.2 目录职责（给读代码的同学）

```
alpha-analytics/
├── config.yaml              # 主配置（含 SMTP 等敏感项，勿提交公网仓库）
├── config.local.yaml        # 本地/VPS 覆盖（推荐，已在 .gitignore）
├── labels.yaml              # 看板中文表头
├── collector/               # ★ 数据采集与周边调度（本文重点）
├── db/                      # schema、migrate、repositories
├── events/                  # 快照对比 → 生命周期事件
├── scorer/                  # 收割分、FP、回测
├── dashboard/               # Streamlit 多 Tab
├── macro/                   # AHR999 公式等
├── data/                    # DB、快照 PNG、种子 YAML（通常不入 git）
├── logs/                    # 各进程日志
├── start_all.sh / stop_all.sh
├── setup.sh
└── scripts/                 # 健康巡检、VPS 初始化等
```

---

## 4. 数据采集（核心需求说明）

采集是整个项目的 **数据源**；看板、评分、日报、告警都依赖 `snapshots` 表持续写入。

### 4.1 谁触发采集？

| 组件 | 文件 | 行为 |
|------|------|------|
| **主调度器** | `collector/scheduler.py` | 默认无限循环：每 `scheduler_interval_minutes`（通常 **15 分钟**）调用 `fetch_snapshots()`；支持 `--once` 跑一轮 |
| **编排入口** | `collector/fetch_snapshots.py` | 单轮完整流程：列表同步 → 选币 → 拉快照 → 分级 → 事件/评分/回测 |
| **HTTP 封装** | `collector/client.py` | 所有 Binance 相关 URL、代理、重试、全市场 Futures 缓存 |

`start_all.sh` 用 `caffeinate -i`（macOS）或裸 `python` 后台启动 `scheduler.py`，日志：`logs/collector.log`。

**云端目标**：只需保证 `scheduler.py`（及可选的 watchdog、日报、AHR999）常驻；看板可同机或分拆。

### 4.2 外部数据源（API 清单）

以下均为 **只读 HTTP**，无 API Key（除非日后扩展 CoinGecko 等）。

| 用途 | URL（定义在 `client.py`） | 调用频率（分级模式下粗算） |
|------|---------------------------|---------------------------|
| Alpha 代币列表 | `.../alpha/all/token/list` | 每轮 1 次 |
| 单币动态信息（top10、持有人、价格等） | `.../token/dynamic/info/ai` | **每个「到期」代币 1 次** |
| U 本位合约 exchangeInfo | `fapi.binance.com/fapi/v1/exchangeInfo` | 每轮 1 次（缓存 symbol 集合） |
| 现货 exchangeInfo | `api.binance.com/api/v3/exchangeInfo` | 按需加载 onboard 日期 |
| 全市场 premiumIndex / fundingInfo | `fapi` 对应端点 | 每轮各 1 次（缓存） |
| 单币 fundingRate / openInterest / 多空比 | `fapi` + `futures/data/*` | 每个 **有合约** 且到期的币 |

**改造前**全量采集约 3000+ 次/天；**分级后**约 **350 次/天**（见 `docs/04-data-flow.md`）。

**限流**：`config.yaml` → `collector.request_delay_seconds`（默认 **0.3s**），请勿随意去掉。

**网络**：中国大陆或需代理的机器必须配置 `proxy`（见 `docs/03-configuration.md`）。海外 VPS 可 `enabled: false`（见 `config.vps-singapore.example.yaml`）。

### 4.3 单轮采集详细步骤（`fetch_snapshots`）

每一轮在 `fetch_snapshots()` 内按顺序执行：

#### 阶段 A：列表与宇宙同步

1. **`sync_token_list`**（`collector/fetch_token_list.py`）  
   - 拉 Alpha 全列表，upsert 到 `tokens`。  
   - 检测 **offline**（离开 Alpha 列表）；触发 `alpha_spot_graduation`（毕业上现货 / 下架事件，**每币仅记一次**）。  
   - 手动添加的币（`is_manual=1`）不会被标 offline。

2. **`sync_spot_universe`**（`collector/spot_universe.py`，可失败跳过）  
   - CoinGecko 市值 Top、币安公告、种子文件 `data/spot_listing_seeds.yaml`。  
   - 维护 **仅现货跟踪** 的候选与分级（`spot_universe_candidates` 等）。  
   - 失败时打 warning，整轮继续（不中断主 Alpha 采集）。

3. **`refresh_spot_only_tiers`** — 刷新 spot-only 代币的采集等级。

#### 阶段 B：选币与逐币快照

4. 创建 **`BinanceClient`**，预加载 Futures symbols、funding 缓存、现货 onboard 等。  
   Token list 若当轮失败，则用 DB 中已有元数据继续（降级）。

5. **`select_tokens_for_collection`**（`tier_manager.py`）  
   - **Bootstrap 模式**（安装后前 `bootstrap_days` 天，默认 7 天）：**全部**非归档币都采。  
   - **分级模式**：仅 `tier < 10` 且 `is_due_for_collection` 为真的币。  
   - 日志会打印 `due=X/Y` 与预估 `dynamic calls/day`。

6. **对每个到期代币**：  
   - **spot-only**（`is_spot_only=1`）：走 `collect_spot_only_snapshot`（现货 K 线等，写入 `snapshots` / `spot_klines`）。  
   - **Alpha 币**：  
     - `fetch_dynamic_info(chain_id, contract)`  
     - 判断是否上合约 `has_futures`（Futures API 失败时 **沿用上一轮** `has_futures`）  
     - 有合约则 `get_futures_funding`（含 OI、多空比）；空字段 **沿用上一条快照**（`apply_funding_fallback`）  
     - `build_snapshot` → `insert_snapshot` → 更新 `last_collected_at`  
     - 已毕业 Alpha 风格币可 enrich 现货 K 线；Dynamic 失败时可 **spot fallback**。

7. **熔断（重要）** — 防止代理挂掉时打爆 API：  
   - 单轮最长 `cycle_timeout_minutes`（默认 12 分钟）  
   - 连续失败 `abort_consecutive_failures`（默认 20）  
   - 错误或失败率超阈提前结束本轮；记 `record_collector_abort`，**跳过** 后续事件/评分（避免脏数据）。

#### 阶段 C：分级与补全

8. （未熔断时）`graduate_new_alpha_tiers` — 新 Alpha 观察期满从 1 级落入 2–9 级。  
9. `auto_assign_tiers` — 迁移后 **一次性** 自动划分 2–9 级（之后仅手动，见配置）。  
10. `backfill_latest_funding` / `backfill_spot_only_has_futures` — 修补资费字段。  
11. `resolve_all_lifecycle_reasons` — 合约替换、下架原因等。

#### 阶段 D：衍生计算（仍属一轮采集的后半段）

12. `events/detect_changes.py` — 对比最近快照，写 `events`。  
13. `scorer/harvest_score.py` — 全币收割评分 → `harvest_scores`。  
14. `scorer/futures_probability.py` — 未上合约 FP 分。  
15. `scorer/backtest_runner.py` — ≥24h 间隔的日常回测（写 `app_meta`）。  
16. `collector/note_reminders.py` — 笔记里设的阈值提醒邮件。

`scheduler` 在 `count > 0` 时记 `collector_last_success`，供 watchdog 使用。

### 4.4 采集等级（业务规则摘要）

等级决定 **多久采一次**，是控制 API 成本的核心 lever。

| tier | 默认间隔 | 说明 |
|------|----------|------|
| 0 | 15 分钟（可单币改） | **仅手动添加**；外出守护默认只截 0 级币 |
| 1 | 30 分钟 | 重点观察；新 Alpha 入库默认 1 级并锁定若干天 |
| 2–9 | 1h ~ 7d | 均匀分桶 |
| 10 | 不采集 | 归档（含股票类 `stockState` 自动归入） |

调度器间隔 = `min(scheduler_interval_minutes, 最细等级间隔)`，保证 0 级能按时触发。

**自动划分**：bootstrap 结束后、迁移后首周冻结，之后在 `tier_redistribution_at` 触发 **一次** 自动划分，之后只在看板「采集等级管理」手调。

完整配置见 `docs/03-configuration.md` 与 `config.yaml` 的 `tiers` 段。

### 4.5 每轮写入数据库的内容（采集员最关心）

| 表 | 何时写 |
|----|--------|
| `tokens` | 列表同步、分级、上线时间回填 |
| `snapshots` | 每次成功采单币（核心事实表） |
| `events` | 事件检测阶段 |
| `harvest_scores` / `futures_probability_scores` | 评分阶段 |
| `app_meta` | bootstrap 时间、采集成功时间、回测结果等 |

`snapshots` 关键字段：`price`, `top10_pct`, `holders`, `has_futures`, `funding_rate`, `funding_interval_hours`, `futures_open_interest`, … — 见 [07-database-schema.md](07-database-schema.md)。

时区：**全局 UTC+8**，`captured_at` 为 ISO `+08:00`。

### 4.6 附属采集任务（非主循环内，但由 start_all 拉起）

| 任务 | 文件 | 说明 |
|------|------|------|
| 采集健康 watchdog | `collector/alerts.py` | 检查 `collector_last_success`、进程是否存在；可尝试重启采集器；发邮件 |
| 每日日报 | `collector/daily_report.py` | 按 `send_time`（默认 09:00 +8）SMTP 发送摘要 |
| 外出守护 | `collector/away_snapshot_report.py` | Playwright 打开本机看板单币页截图 → 邮件 PNG；**依赖看板已启动**，内存大 |
| AHR999 | `collector/ahr999_scheduler.py` + `ahr999_collector.py` | BTC 宏观指标；可爬 Coinglass（Playwright） |

云端 **2GB 内存** 建议关 `away_snapshot_report`（示例见 `config.vps-singapore.example.yaml`）。

### 4.7 运维命令速查（采集相关）

```bash
source .venv/bin/activate
python collector/scheduler.py --once          # 跑一轮（含评分）
python collector/fetch_snapshots.py --token-id <ID>   # 单币立即采
python collector/backfill_snapshot_gaps.py --dry-run  # K 线补历史缺口
python scripts/health_report.py             # 周巡检
tail -f logs/collector.log
```

更全列表：[02-operations.md](02-operations.md)。

---

## 5. 下游：评分与看板（采集完成后发生什么）

采集本身不负责 UI，但一轮采集会链式触发：

- **收割期判定逻辑**：见 [05-strategy-design.md](05-strategy-design.md)（必须 `has_futures=1` 且高 top10 + 负费率等）。  
- **FP**：仅 `has_futures=0` 的排序分。  
- **看板**：`dashboard/app.py`，读 SQLite 展示表格、K 线、单币分析。  
- **日报/告警**：读 DB + 部分拉公告。

优化采集时 **不要破坏**「一轮结束后再跑事件/评分」的顺序，除非有意拆成异步队列（大改动）。

---

## 6. 配置与密钥交接清单

交给技术同学前，Kyle 侧请准备：

| 项 | 位置 | 说明 |
|----|------|------|
| 主配置 | `config.yaml` / `config.local.yaml` | 采集间隔、分级、策略阈值 |
| SMTP | `alerts.email` / `daily_report` | **建议迁到环境变量**（技术债 P0） |
| 代理 | `proxy.*` 或本机代理软件 | 国内必备；VPS 在新加坡等可关 |
| 历史数据库 | `data/alpha_analytics.db` | 体积大，需 scp/rsync；含全部快照 |
| 外出截图目录 | `data/away_snapshots/` | 可选迁移 |
| 生命周期覆盖 | `data/token_lifecycle_overrides.yaml` | 人工标注的下架/换合约原因 |

`load_config` 会合并 `config.local.yaml` 覆盖主配置（若项目已实现；以 `db/models.py` 为准）。

---

## 7. 云端部署需求（给优化/部署同学）

### 7.1 推荐路径

1. **单机 VPS**（项目已提供 `scripts/vps_bootstrap.sh` + `config.vps-singapore.example.yaml`）。  
2. `bash setup.sh` → 复制/合并配置 → 上传 **现有 `alpha_analytics.db`**（若需保留历史）。  
3. `bash start_all.sh`；用 **systemd** 或 **tmux** 保活（当前仓库未内置 systemd unit，需新增）。  
4. 看板外网：`ALPHA_STREAMLIT_ADDRESS=0.0.0.0` + 防火墙 / Tailscale / Nginx 基本认证（见 [08-deployment.md](08-deployment.md)）。

### 7.2 备选：仅采集上云

- GitHub Actions 定时 `python collector/scheduler.py --once`（免费额度内约 30min 粒度）。  
- 看板仍本地或另托管 Streamlit Cloud（需解决 DB 远程访问或 Postgres 迁移）。

### 7.3 验收检查表

- [ ] `logs/collector.log` 每 ~15min 出现 `Cycle start` / `Cycle done captured=N`  
- [ ] `app_meta.collector_last_success` 在 2h 内更新（与 `alerts.max_silence_hours` 一致）  
- [ ] 故意关代理后收到告警邮件（若启用 alerts）  
- [ ] 看板能打开且「数据概览」有最新 `captured_at`  
- [ ] 日报在配置时间点发出（可用 `daily_report.py --print` 预检）  
- [ ] `pytest tests/ -v` 通过（变更后回归）

### 7.4 资源建议

| 配置 | 建议 |
|------|------|
| 1 vCPU / 2GB | 仅采集 + watchdog + 日报；关 Playwright 外出守护 |
| 2 vCPU / 4GB | 采集 + 看板同机；外出守护按需 |
| 磁盘 | ≥20GB（DB 持续增长 + 日志 + Playwright） |

---

## 8. 优化方向（已与 Kyle 对齐的期望）

详细代码级路线图见 [reviews/code-optimization-report.md](reviews/code-optimization-report.md)。摘要：

**建议优先（P0–P1）**

- SMTP 密码环境变量化 / `config.local.yaml`  
- 保持并扩展 `pytest` 覆盖（迁移、分级、评分纯函数）  
- `fetch_snapshots` 减少 per-token 重复 `db.connect()`  
- 看板大查询 N+1 + `@st.cache_data`  
- 云端 **systemd** 单元 + 日志轮转  

**暂不急于做（报告原话）**

- SQLite → Postgres（等测试与迁移方案成熟）  
- 全量 async httpx  
- 重写前端框架  

**采集稳定性约束**：大规模重构前应能回滚；分级与熔断逻辑是生产验证过的行为，改动需对照 `tests/test_collector_cycle_guards.py` 等。

---

## 9. 风险与依赖

| 风险 | 缓解 |
|------|------|
| Binance 改 API 或地域封禁 | 监控采集错误率；海外 VPS；client 集中改 URL |
| SQLite 锁与体积 | 单写者模型（一个 scheduler）；定期 `prune_score_history`；长远 Postgres |
| 单轮超时熔断 | 正常；检查代理与 `abort_*` 阈值是否过严 |
| Playwright 与 Streamlit 同机 OOM | VPS 关外出守护或分拆进程 |
| 配置泄露 | 勿将含密码的 `config.yaml` 推公共 git |

---

## 10. 现有文档索引（深入阅读）

| 文档 | 内容 |
|------|------|
| [00-overview.md](00-overview.md) | 项目边界 |
| [01-quickstart.md](01-quickstart.md) | 安装、重启、代理顺序 |
| [02-operations.md](02-operations.md) | 全部运维命令 |
| [03-configuration.md](03-configuration.md) | config 逐项 |
| [04-data-flow.md](04-data-flow.md) | 数据流（与本文 4.3 对应） |
| [05-strategy-design.md](05-strategy-design.md) | 策略与回测 |
| [06-dashboard-guide.md](06-dashboard-guide.md) | 看板使用 |
| [07-database-schema.md](07-database-schema.md) | 表结构 |
| [08-deployment.md](08-deployment.md) | VPS / 手机访问 |
| [09-troubleshooting.md](09-troubleshooting.md) | 故障排查 |
| [reviews/code-optimization-report.md](reviews/code-optimization-report.md) | 重构路线图 |

---

## 11. Kyle 给技术同学的一句话需求

> 请帮我把 **Alpha 数据采集和告警** 稳定搬到云端 7×24 跑起来，历史 SQLite 尽量无损迁过去；在这基础上再做性能和安全上的小步优化。看板可以同 VPS，也可以后面再拆。有任何产品规则不清楚（分级、收割定义、哪些邮件要保留），先对照本文第 2、4 节和 `05-strategy-design.md`，再找我确认。

---

*文档维护：重大采集流程或部署方式变更时，请同步更新本节与 `docs/04-data-flow.md`。*