# 策略设计

## 收割评分与收割期判定

- **所有有最新快照的代币**均计算收割评分
- top10 低于阈值时按 `top10_score_factor_min` 降权，不直接归零
- **没有上合约的代币不能判定为收割期**

### 收割期必要条件

- `has_futures = 1`
- `top10_pct ≥ top10_min_pct`（默认 95%）

### 收割期强信号（满足其一）

- 资金费率 ≤ `funding_extreme_negative_rate` 且间隔 ≤ `funding_harvest_interval_hours`
- 资金费率 ≤ `funding_one_hour_alert_rate` 且间隔 = 1h
- 7 日价格上涨达到阈值且资金费率 < 0

高控盘但资金费率不负 → **控盘积累期**，不进入收割期。

评分还会根据负费率幅度、资费间隔（1h > 2h > 4h > 8h）加分；极端负费率叠加价格上涨时标记「禁止做空区」。

## Futures Probability（未上合约候选榜）

对 **`has_futures = 0`** 的代币，基于近 14 天快照计算 **7 天内上合约的候选优先级**（排序模型，非精确概率）。

### 输出字段

| 字段 | 说明 |
|------|------|
| `probability_score` | 0–100 综合分 |
| `probability_level` | very_high / high / medium / low |
| `score_explain_json` | S/A/B/Penalty 分组解释 |

**不输出** `expected_days`，避免伪精度。

### 核心特征

- **S 级**：24h 成交额排名、7 日成交额中位数排名、14 日热度天数、持币地址排名、成交额加速度
- **A 级**：地址增速、波动率、上线天数、7 日成交额 CV
- **B 级**：价格动量；`alpha_rank_trend` / `hot_sector` 暂无数据时跳过

权重与阈值在 `config.yaml` → `futures_probability`；优化结果写 `app_meta`，不自动改 config。

## 策略榜单

与数据概览共用字段库。标题显示数量，如 **收割期榜（12）**。

### 策略回测

- **收割期榜**：未来 7 天内 harvest_active、极端负费率、OI 明显上升
- **出货预警榜**：未来 7 天内 distribution_started 或 top10 明显下降
- 指标：Top10/20 命中率、误报率
- 优化结果保存在 `app_meta:harvest_strategy_backtest_best`

当前生产参数已采用回测建议：`funding_extreme_negative_rate: -0.0088`。

### 事件质量

- `futures_listed` 仅在历史上首次检测到 `has_futures=1` 时生成
- Futures API 失败时保留上一轮 `has_futures`
- 单币事件时间轴按时间倒序

## 设计边界与已知限制

详见 [decisions/ADR-0002-scoring-design.md](decisions/ADR-0002-scoring-design.md)。

## 回测命令

见 [02-operations.md](02-operations.md)「回测与权重优化」一节。

## 代码优化方向

评分硬编码权重、跨模块重复判定逻辑等，见 [reviews/code-optimization-report.md](reviews/code-optimization-report.md)。
