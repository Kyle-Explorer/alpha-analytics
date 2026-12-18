# **Alpha Analytics 无服务器化改造规范（SQLite → Turso \+ GitHub Actions）**

# **1\. 改造目标与边界**

## **1.1 目标（Goals）**

将现有依赖本机常驻（`start_all.sh` \+ 本地 SQLite）的运行模式，改造为 **零服务器成本、免代理、可随时本地看盘** 的云端架构：

* **存储云端化**：数据库层支持 **双模运行**——配置环境变量时连接云端 **Turso (LibSQL)**，未配置时无缝回退到本地 SQLite（保障开发与 `pytest` 离线运行）。  
* **采集无服务器化**：由 **GitHub Actions** 定时触发单轮采集（`--once`）、每日日报与静默告警，彻底摆脱 `start_all.sh` 常驻进程与本地代理依赖。  
* **网络延迟适配**：修复远程数据库下会急剧放大的性能瓶颈（逐币重复 `db.connect()` 与看板 N+1 查询）。  
* **配置安全**：将 SMTP 密码、Turso 密钥等敏感信息全部环境变量化。

## **1.2 明确不做（Non-Goals / 禁止事项）**

Agent 在改造过程中**严禁**执行以下操作：

* **禁止**修改任何策略算法、收割评分公式（`scorer/harvest_score.py`）、FP 模型（`scorer/futures_probability.py`）和事件检测规则（`events/detect_changes.py`）。  
* **禁止**将数据库迁移至 PostgreSQL 或引入 ORM（如 SQLAlchemy）。继续保持原生 SQL。  
* **禁止**将 `httpx` 同步客户端重构为 `asyncio` 异步。  
* **禁止**修改 `collector/tier_manager.py` 的分级规则和 `collector/fetch_snapshots.py:41` 的 `evaluate_cycle_abort` 熔断阈值与逻辑。  
* **禁止**在云端启用 Playwright 外出守护截屏（`away_snapshot_report.py`）。

# **2\. 核心不变量（Invariants）**

以下行为已在生产环境验证，改造后**必须 100% 保持一致**：

* **单轮执行顺序不可破坏**：`sync_token_list` (`collector/fetch_token_list.py:55`) → `select_tokens_for_collection` (`collector/tier_manager.py:521`) → 逐币 `fetch_dynamic_info` (`collector/client.py:48`) & `insert_snapshot` (`db/repositories/snapshots.py:77`) → 事件检测 (`events/detect_changes.py:76`) → 评分与回测 → `record_collector_success` (`collector/alerts.py:123`)。  
* **熔断闸门不可破坏**：在逐币循环中，一旦 `evaluate_cycle_abort` (`collector/fetch_snapshots.py:41`) 触发（如连续失败 \>= 20），必须保留已写入的 snapshots，调用 `record_collector_abort` (`collector/alerts.py:141`)，并**直接跳过**后续事件检测与评分（`collector/fetch_snapshots.py:910`）。  
* **测试回归**：所有变更完成后，`pytest tests/ -v`（尤其是 `tests/test_collector_cycle_guards.py`）必须 100% 通过。

# **3\. 分阶段实施清单**

## **Phase 1：配置与密钥环境变量化（P0）**

* **涉及文件**：`db/models.py`（或 `load_config` 所在模块）、`config.yaml`、`collector/alerts.py`、`collector/daily_report.py`。  
* **具体要求**：  
  * 在配置加载函数 `load_config()` 中增加环境变量覆盖逻辑，优先级：`环境变量 > config.local.yaml > config.yaml`。  
  * 支持以下环境变量：  
    * `TURSO_DATABASE_URL`（如 `libsql://alpha-analytics-xxx.turso.io`）  
    * `TURSO_AUTH_TOKEN`  
    * `ALPHA_SMTP_HOST` / `ALPHA_SMTP_PORT` / `ALPHA_SMTP_USER` / `ALPHA_SMTP_PASSWORD` / `ALPHA_SMTP_TO`  
    * `ALPHA_PROXY_ENABLED`（设为 `false` 时强制关闭代理，供 GitHub Actions 海外直连使用）  
  * 检查 `.gitignore`，确保 `config.local.yaml` 和 `.env` 不会被提交。

## **Phase 2：数据库层双模适配（Local SQLite / Turso）**

* **涉及文件**：`requirements.txt`、`db/` 下负责获取连接的核心模块（如 `db/connection.py` 或 `db/database.py`）。  
* **具体要求**：  
  * 在 `requirements.txt` 中引入 `libsql-experimental`（或官方最新同步 Python SDK `libsql`）。  
  * 封装统一的 `get_connection()` 工厂函数：  
    * 当 `TURSO_DATABASE_URL` 和 `TURSO_AUTH_TOKEN` 非空时，返回 Turso 连接对象。  
    * 否则，回退到原有的 `sqlite3.connect(db_path)`。  
  * **兼容性垫片（关键）**：检查现有代码是否依赖 `sqlite3.Row`（按列名下标访问，如 `row["price"]`）。如果 `libsql` 返回的是纯 tuple，必须在连接封装层或 cursor 封装层统一包装为支持字典/列名访问的 Row 对象，**严禁**为了迁就 SDK 去改业务层的 SQL 取值代码。  
  * **单轮连接复用**：确保 `get_connection()` 支持上下文管理器或显式传入已有 `conn`，避免在高频循环中反复建立 HTTPS/WebSocket 握手。

## **Phase 3：消除远程数据库性能瓶颈（关键防卡死）**

本地 SQLite 延迟 \<0.1ms，迁至 Turso 后单次网络 RTT 为 30\~100ms，**必须**同步完成以下两项优化：

* **采集侧（`collector/fetch_snapshots.py:622`）**：  
  * 审计 `fetch_snapshots()` 及其调用的 repository 函数（如 `insert_snapshot`），消除逐币循环内的重复 `db.connect()`。  
  * 在单轮采集入口创建 1 个数据库连接并透传给子函数，或使用线程局部单例连接（thread-local connection），整轮结束后统一关闭。  
  * 对单币写入及状态更新尽量合并在单个事务内提交，减少网络往返次数。  
* **看板侧（`dashboard/app.py` 及相关模块）**：  
  * 审计首页与主表格的 N+1 查询（例如在 Python 循环中按 `token_id` 逐个查最新快照或评分），合并为单条 SQL（使用 `JOIN` 或窗口函数 `ROW_NUMBER()`）。  
  * 为看板中的只读聚合查询添加 `@st.cache_data(ttl=300)`，防止每次点选筛选器都向 Turso 发起全表扫描。

## **Phase 4：无服务器调度与告警适配（GitHub Actions）**

* **涉及文件**：`collector/alerts.py`、新增 `.github/workflows/collect.yml`、`.github/workflows/daily_report.yml`。  
* **关键坑点修复（`collector/alerts.py:336`）**：  
  * 原有的 `check_collector_health` 是在本机常驻模式下设计的，会检查本地 `scheduler.py` 进程 PID 是否存在并尝试重启进程。  
  * **改造要求**：在 `alerts.py` 中增加 `--check-only`（或根据环境变量 `ALPHA_SERVERLESS=true`）模式。在该模式下，**仅检查**数据库 `app_meta.collector_last_success` 是否超过 `max_silence_hours`；若超时则直接发邮件告警，**跳过**本地进程 PID 检查与自动重启逻辑。  
* **新增 Workflow 1：`.github/workflows/collect.yml`**  
  * 触发频率：Cron 设为 `*/30 * * * *`（每 30 分钟一轮，确保私有仓库月消耗 \< 2000 分钟免费额度；若仓库公开可改回 `*/15 * * * *`），同时开启 `workflow_dispatch` 支持手动触发。  
  * 设置 `concurrency: { group: alpha-collector, cancel-in-progress: false }`，防止上一轮未结束时并发写库。  
  * 执行命令：

```
python collector/scheduler.py --once
python collector/alerts.py --check-only
```

* 注入 Secrets：`TURSO_DATABASE_URL`、`TURSO_AUTH_TOKEN`、SMTP 相关变量，并设 `ALPHA_PROXY_ENABLED=false`、`ALPHA_SERVERLESS=true`。  
* **新增 Workflow 2：`.github/workflows/daily_report.yml`**  
  * 触发频率：每天 `0 1 * * *`（UTC 01:00 \= 北京时间 09:00），开启 `workflow_dispatch`。  
  * 执行命令：`python collector/daily_report.py`（以及可选的 `ahr999_collector.py` 单次运行）。

## **Phase 5：历史数据瘦身与迁移文档**

* **涉及文件**：新增 `scripts/migrate_to_turso.sh`（或说明文档）。  
* **具体要求**：  
  * 在迁移前提供清理命令：调用现有的 `prune_score_history` 清理冗余历史评分，并执行 `VACUUM;` 压缩 `data/alpha_analytics.db` 体积。  
  * 提供标准的 Turso CLI 迁移命令（供人工执行，Agent 勿直接执行）：

```
turso db create alpha-analytics --from-file data/alpha_analytics.db
```

# **4\. Agent 交付与验收标准**

Agent 完成全部改造后，必须依次执行以下自检并在最终汇报中贴出结果：

* **离线单元测试回归**：不设置 `TURSO_DATABASE_URL`，运行 `pytest tests/ -v`，确保所有既有测试（含熔断、分级、评分）100% 通过。  
* **单轮采集验证**：连接测试用 Turso 库（或本地库），运行 `python collector/scheduler.py --once`，确认日志正常输出 `Cycle start` / `Cycle done captured=N`，且 `app_meta.collector_last_success` 已更新。  
* **无服务器告警验证**：运行 `python collector/alerts.py --check-only`，确认不会因找不到本地 `scheduler.py` 进程而报错或尝试重启。  
* **日报预检**：运行 `python collector/daily_report.py --print`，确认能正常读取数据并输出日报正文。  
* **看板本地直连云端验证**：在本地配置 `TURSO_DATABASE_URL` 后启动 `streamlit run dashboard/app.py`，确认能正常打开且无明显卡顿。

