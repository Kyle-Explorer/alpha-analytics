# ADR-0002: 收割评分与 Futures Probability 设计边界

## 背景

项目有两套评分：

1. **Harvest Score**：已上/未上合约均可算分；**收割期判定要求 has_futures=1**
2. **Futures Probability**：仅 `has_futures=0` 的代币；排序「谁更可能先上合约」

两者共用快照数据，但哲学不同：前者是累加式规则分，后者是归一化加权特征分。

## 决策

### 收割评分

- 必要条件：合约 + 高 top10
- 强信号：极端负 funding、1h 负 funding、7 日涨价 + 负 funding
- 生产阈值 `funding_extreme_negative_rate: -0.0088` 来自回测建议，**人工**写入 config，不自动覆盖

### Futures Probability

- 不输出 `expected_days`（避免伪精度）
- 权重默认在 config；优化结果写 `app_meta`，不自动改 config
- `alpha_rank_trend` / `hot_sector` 暂无数据时跳过（权重为 0）

### 事件 vs 评分

- `events/detect_changes.py` 写入时间轴事件（上合约、收割活跃等）
- `harvest_score.py` 写入阶段与分数
- 两者判定条件**语义相近但代码独立**——已知技术债，应逐步统一（见优化报告）

## 原因

- 回测与生产分离：防止优化脚本误改线上阈值
- FP 面向「候选排序」而非概率分类，便于看板展示 Top N
- 事件表支持日报与单币时间轴，与分数解耦

## 影响

- 调 harvest 敏感度需改 config + 可选跑 `harvest_backtest.py --optimize`
- 调 FP 权重可 `--optimize-weights`，结果需人工确认后写入 config 或接受 app_meta 运行时权重
- 文档见 [05-strategy-design.md](../05-strategy-design.md)

## 后续

- P2：评分硬编码常量迁入 config
- P2：`detect_for_token` 与 `determine_phase` 共享判定源
- 见 [reviews/code-optimization-report.md](../reviews/code-optimization-report.md)
