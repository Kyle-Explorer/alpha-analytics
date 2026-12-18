# Alpha Analytics 代码优化报告

> 调研日期：2026-07-12  
> 范围：`collector/`、`scorer/`、`events/`、`dashboard/`、`db/`  
> 目的：为后续重构提供优先级路线图，**本报告不包含代码改动**。

## 2026-07-14 已实施进展（摘要）

以下 P0/P1 项已在 2026-07-14 前后落地（详见 [changelog/2026-07.md](../changelog/2026-07.md)）：

- [x] pytest 测试套件（`tests/`，当前 38 项）
- [x] `spot_universe.py` 补全 `fetch_and_cache_announcements` import
- [x] `dashboard/app.py` 拆分为 `dashboard/tabs/*`
- [x] `db/models.py` 拆分为 `db/repositories/*`
- [x] `schema_migrations` 编号迁移 + v2 `tier_remap_0_to_10`
- [x] `scorer/fp/` 包拆分；`events/detectors.py` 检测器列表
- [x] `collector/log.py` 统一日志；`fetch_snapshots` 连接优化
- [x] 采集等级 0–10、调度 15 分钟、看板 K 线 10 刻度与跨图十字线

下文「零测试」「app.py 1422 行」等为 **2026-07-12 调研当时** 的现状快照，保留作对比基线。

## 模块数据流

```mermaid
flowchart LR
  BinanceAPI[BinanceAPI] --> Collector[collector]
  Collector --> DB[(SQLite)]
  DB --> Events[events]
  Events --> DB
  DB --> Scorer[scorer]
  Scorer --> DB
  DB --> Dashboard[dashboard]
  Collector --> Alerts[alerts]
  Collector --> DailyReport[daily_report]
```

## 总体结论

| 维度 | 现状 |
|------|------|
| 代码规模 | 核心业务 Python 约 11,500 行 |
| 测试覆盖 | **零**（无 `tests/`、无 pytest 配置） |
| 最大单体 | `dashboard/app.py`（1422 行）、`db/models.py`（1338 行） |
| 日志 | 全项目用 `print()`，无统一 logging |
| 配置安全 | `config.yaml` 含明文 SMTP 密码 |
| 文档 | 单一 README（501 行），已拆分为 `docs/` |

---

## P0：安全与可靠性（优先处理）

### 1. 明文 SMTP 凭据

- **位置**：`config.yaml` → `alerts.email`
- **风险**：密码提交到版本库或备份时泄露
- **建议**：改用环境变量或 `config.local.yaml`（加入 `.gitignore`），文档见 [03-configuration.md](../03-configuration.md)

### 2. `spot_universe.py` 缺少 import（已知运行时 bug）

- **位置**：`collector/spot_universe.py:481` 调用 `fetch_and_cache_announcements`，但文件头未 import
- **现象**：采集日志 `name 'fetch_and_cache_announcements' is not defined`，公告缓存同步被跳过
- **修复**：`from collector.binance_announcements import fetch_and_cache_announcements`

### 3. 零测试覆盖

- 任何对 `db/models.py`、迁移、评分逻辑的改动无回归保护
- **建议**：先加 pytest + 临时 SQLite fixture，优先覆盖纯函数（评分、pct_change、bell_score）

---

## P1：性能与可维护性

### collector 模块

| 文件 | 行数 | 主要问题 |
|------|------|----------|
| `fetch_snapshots.py` | 715 | 单轮采集 orchestrator；每个 token 多次 `db.connect()`；spot-only 与 alpha 路径重复 |
| `spot_universe.py` | 604 | 职责过多（CoinGecko、公告、种子、新上币检测、分级）；缺 import bug |
| `daily_report.py` | 516 | 报表构建与 SMTP 发送同文件；大量独立 SQL 查询 |
| `client.py` | 393 | 同步 httpx + sleep 限流；Futures 缓存设计合理 |
| `tier_manager.py` | 417 | 分级逻辑清晰；与 spot universe 分级有交叉 |
| `scheduler.py` | 103 | `run_once` 与 `job()` 逻辑完全重复 |

**collector Top 5：**

1. 修复 `fetch_and_cache_announcements` import
2. 合并 `scheduler.py` 中重复的 cycle 逻辑
3. `fetch_snapshots` 内 per-token 多次开连接 → 合并为更少的事务块
4. 引入 `logging` 替代 `print()`
5. 拆分 `spot_universe.py`（数据源 ingest vs 分级 vs 公告解析）

### scorer / events 模块

| 文件 | 行数 | 主要问题 |
|------|------|----------|
| `futures_probability.py` | 929 | 生产评分 + 回测 + 权重优化混在一文件；N+1 历史查询 |
| `harvest_score.py` | 442 | 大量硬编码加分常量；与 `detect_changes.py` 判定逻辑重复 |
| `harvest_backtest.py` | 430 | `_board_at` 与 SQL 版 `get_harvest_board` 双实现 |
| `detect_changes.py` | 296 | 147 行巨型 `detect_for_token`；平行 SQL 层 |
| `backtest_runner.py` | 134 | 相对干净；`db` 参数为僵尸参数 |

**scorer/events Top 5：**

1. 抽取共享 `pct_change()`（三处实现，分母处理不一致）
2. 评分硬编码权重迁入 `config.yaml`
3. 拆分 `futures_probability.py` 为 feature / score / backtest 子模块
4. `detect_for_token` 改为事件检测器列表模式
5. 回测采样排除「标签窗口不足 7 天」的切点

### dashboard / db 模块

| 文件 | 行数 | 主要问题 |
|------|------|----------|
| `dashboard/app.py` | 1422 | `main()` 约 570 行；20+ 处无缓存 DB 查询 |
| `db/models.py` | 1338 | God Class；N+1 在 overview 列表 |
| `db/migrate.py` | 321 | 与 `schema.sql` 重复定义；无版本号框架 |
| `table_views.py` | 375 | session_state hack 脆弱 |
| `table_state.py` | 235 | `iterrows()` 过滤，大数据量慢 |

**dashboard/db Top 5：**

1. 消除 `get_overview_list` / `enrich_table_rows` 的 N+1 查询
2. Streamlit 读查询加 `@st.cache_data(ttl=...)`
3. 拆分 `app.py` 按 tab 为独立页面模块
4. 拆分 `db/models.py` 为 repository 模块
5. 引入编号化迁移（`schema_migrations` 表）

---

## P2：体验与长期演进

- 评分参数与 bell 曲线端点配置化
- `events` 与 `harvest_score` 共享阶段判定源
- Git 初始化 + `.gitignore` 完善（当前无 git repo）
- VPS / launchd 开机自启文档（见 [08-deployment.md](../08-deployment.md)）
- 清理 `data/` 下 stray `.db-shm` / `.db-wal` 文件

---

## 不建议立即做的大重构

以下改动影响采集稳定性，应等 P0/P1 测试框架就绪后再做：

- 将 SQLite 换为 Postgres
- 全面 async 化 httpx 采集
- 重写 Streamlit 为其他前端框架
- 一次性拆分所有 God Class（应分 PR 逐步进行）

---

## 建议执行顺序

1. 修复 spot_universe import + SMTP 环境变量
2. 建立 pytest 最小测试集
3. N+1 查询优化 + Streamlit 缓存
4. 拆分 `app.py` / `models.py` / `futures_probability.py`
5. 配置化评分权重 + 迁移框架
