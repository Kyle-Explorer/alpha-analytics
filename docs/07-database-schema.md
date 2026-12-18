# 数据库结构

数据库文件：`data/alpha_analytics.db`（路径可在 `config.yaml` → `database.path` 配置）

## 核心表

| 表 | 用途 |
|----|------|
| `tokens` | 代币元数据、分级、手动标记、上线时间 |
| `snapshots` | 每次采集的快照（价格、top10、holders、funding 等） |
| `events` | 生命周期事件（上现货/合约、收割活跃、下架等） |
| `harvest_scores` | 收割评分与阶段 |
| `futures_probability_scores` | FP 候选评分 |
| `watchlist` | 用户关注列表 |
| `app_meta` | 键值配置（视图、回测结果、bootstrap 时间等） |
| `token_lifecycle_reasons` | Alpha 离开原因推断 |
| `spot_universe_candidates` | 现货采集池候选 |
| `spot_klines` | 现货 K 线（spot-only 代币） |
| `binance_announcement_cache` | 币安公告缓存 |

完整 DDL 见 [`db/schema.sql`](../db/schema.sql)。

## snapshots 关键字段

| 字段 | 类型 | 说明 |
|------|------|------|
| `token_id` | int | 外键 |
| `captured_at` | text | ISO +08:00 |
| `price` | real | USD |
| `top10_pct` | real | 前十持仓占比 |
| `holders` | int | 持币地址数 |
| `has_futures` | int | 0/1 |
| `funding_rate` | real | 小数值，如 -0.01 = -1% |
| `funding_interval_hours` | int | 1/2/4/8 |
| `futures_open_interest` | real | 未平仓合约总价值（USDT 名义，张数 × 标记价格） |

索引：`idx_snapshots_token_time(token_id, captured_at DESC)`

## tokens 关键字段

| 字段 | 说明 |
|------|------|
| `tier` | 采集等级 0–10（10=归档不采集） |
| `is_manual` | 手动添加 |
| `is_spot_only` | 仅现货跟踪 |
| `offline` | 已离开 Alpha 列表 |
| `alpha_listed_at` / `spot_listed_at` / `futures_listed_at` | 上线时间 |

## 时区与迁移

- 统一 **UTC+8** 存储与展示
- 无后缀历史字段视为已是 UTC+8
- 曾以 UTC（`+00:00`）存储的数据启动时自动 +8h 迁移一次

迁移逻辑在 [`db/migrate.py`](../db/migrate.py)：

- 幂等 `ALTER TABLE ADD COLUMN`（查 `PRAGMA table_info`）
- `app_meta` 标记键防止重复执行（如 `ALPHA_OFFLINE_EVENTS_MIGRATION_V3`）
- 编号迁移表 `schema_migrations`：
  - v1：baseline（legacy `migrate_schema` 已执行）
  - v2：`tier_remap_0_to_10` — `UPDATE tokens SET tier=10 WHERE tier=5`，并写入 `tier_migration_at`、`tier_redistribution_at`
- **注意**：`schema.sql` 与 `migrate.py` 存在重复表定义，改 schema 需同步两处（见优化报告）

## app_meta 常用键

| 键 | 用途 |
|----|------|
| `bootstrap_started_at` | collector 分级 bootstrap 起始（前 7 天全量采集） |
| `tier_migration_at` | 0→10 等级迁移执行时间 |
| `tier_redistribution_at` | 首次自动再划分触发时间（迁移后 +7 天） |
| `tier_auto_redistribution_done_at` | 一次性自动划分已完成标记 |
| `last_tier_assignment_at` | 上次自动划分时间 |
| `collector_last_success` | watchdog 判断采集健康 |
| `futures_probability_weights` | FP 优化权重 |
| `harvest_strategy_backtest_best` | 策略回测建议阈值 |
| `table_views_*` | 看板自定义筛选视图 |

## 数据文件

- `data/` 目录已在 `.gitignore` 中
- 生产库约 700MB+，含 14 万+ 快照
- 勿提交 `*.db`、`* .db-wal`、`* .db-shm` 到版本库

## 相关文档

- 数据如何写入 → [04-data-flow.md](04-data-flow.md)
- 迁移与 God Class 优化 → [reviews/code-optimization-report.md](reviews/code-optimization-report.md)
