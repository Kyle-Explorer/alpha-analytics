# 数据流转

> 下文主要描述原本地模式。云端调度、备机切换和验收以 [云端采集和验收](11-cloud-collection.md) 为准。云端通过独立工作流异步检测事件和评分，合约指标缺失不再用历史值填充。


## 端到端流程

```mermaid
flowchart TD
  A[Binance Token List API] --> B[sync_token_list]
  C[Dynamic Info API] --> D[fetch_snapshots]
  E[Futures/Spot exchangeInfo] --> D
  B --> DB[(SQLite tokens)]
  D --> DB2[(SQLite snapshots)]
  DB2 --> F["auto_assign_tiers（一次性）"]
  F --> G[detect_changes]
  G --> H[(events)]
  G --> I[harvest_score]
  G --> J[futures_probability]
  I --> K[(harvest_scores)]
  J --> L[(futures_probability_scores)]
  K --> M[Streamlit Dashboard]
  L --> M
  H --> M
  DB2 --> N[daily_report email]
```

## 每个采集周期（约 15 分钟调度）

调度间隔取 `min(collector.scheduler_interval_minutes, 最细等级间隔)`，当前默认 **15 分钟**，保证 0 级（15 分钟）能按时到期。

1. **同步代币列表** — `fetch_token_list.py`：Alpha 列表 → `tokens` 表
2. **Spot universe 同步**（若启用）— `spot_universe.py`：市值 Top200、公告、新上币
3. **拉取到期代币快照** — `fetch_snapshots.py`：Dynamic Info + Futures 指标（仅 `tier < 10` 且到期的代币）
4. **自动分级** — `tier_manager.auto_assign_tiers`：
   - collector bootstrap 期内跳过
   - `tier_redistribution_at` 之前冻结（迁移后首周保持等级号）
   - 到期执行**一次**：1 级保留 + top 20 补入，2–9 均匀划分；完成后写入 `tier_auto_redistribution_done_at`，此后不再自动划分
5. **事件检测** — `detect_changes.py`：对比最近两次快照
6. **收割评分** — `harvest_score.py`
7. **Futures Probability 评分** — `futures_probability.py`
8. **每日回测**（≥24h 间隔）— `backtest_runner.py`

## 发行日期字段

`tokens` 表三类可选列（可在看板「显示字段」勾选）：

| 字段 | 说明 | 数据来源 |
|------|------|----------|
| `alpha_listed_at` | Alpha 上线时间 | token list `listingTime` |
| `spot_listed_at` | 现货上线时间 | Spot exchangeInfo `onboardDate`；或首次 `listing_cex=1` |
| `futures_listed_at` | 合约上线时间 | Futures exchangeInfo；或首次 `has_futures=1` |

## Alpha 离开列表事件

仅在同步检测到 **offline 0→1** 且完成基线后写入：

| 事件 | 含义 |
|------|------|
| `alpha_graduated_spot` | 毕业上现货 |
| `alpha_delisted` | 质量下架 |

每个代币的 Alpha 离开事件**永久只记录一次**。

## 合约资费字段

| 字段 | 看板 | 说明 |
|------|------|------|
| 当前预估费率(%) | 默认显示 | premiumIndex.lastFundingRate |
| 上次实收费率(%) | 可选列 | fundingRate limit=1 |
| 当前资费间隔(小时) | 默认显示 | fundingInfo |
| 未平仓合约总价值 / 多空比 | 可选列 | openInterest × markPrice / longShortRatio |

**持久显示规则**：API 返回空或与上次相同时，沿用上一条非空值。

## API 消耗（不是 LLM Token）

| 请求 | 频率 | 说明 |
|------|------|------|
| Token List | 每轮 1 次 | 同步列表 |
| Dynamic Info | 每个到期代币 1 次 | top10、地址、价格 |
| Futures exchangeInfo | 每轮 1 次 | 是否上合约 |
| premiumIndex / fundingInfo | 每轮各 1 次 | 全市场缓存 |
| fundingRate / OI / 多空比 | 每个有合约的到期代币 | 逐币请求 |

**改造前（全量）**：~397 代币 × 每 3h ≈ **3,000+ 次/天**

**改造后（分级）**：约 **350 次/天**（bootstrap 结束后粗算）

请保持 `request_delay_seconds: 0.3` 避免限流。

## 手动添加代币

- 看板 → **手动代币** 页：symbol、链 ID、合约地址
- `is_manual=1` 的代币在 Alpha 同步时**不会被标 offline**
- 同一 `(chain_id, contract_address)` 只能一条记录

详见 [06-dashboard-guide.md](06-dashboard-guide.md)。
