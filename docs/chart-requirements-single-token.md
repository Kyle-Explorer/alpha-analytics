# 单币分析图表需求

本文记录单币分析页图表的完整行为，作为后续改图的对照，避免只改 trace、不改坐标轴这类回归。

## 两类图表

| 类型 | 构建函数 | 使用条件 |
|------|----------|----------|
| Alpha 指标图 | `dashboard/charts.py` `build_chart()` | 有 Dynamic Info 链上快照，或毕业/手动代币仍走 Alpha 布局 |
| Spot-only 指标图 | `dashboard/charts.py` `build_spot_only_chart()` | 现货采集池且无链上数据，或毕业后改用 Spot K 线 |

两类图都是 **一张 Plotly 图、多个垂直面板**，共用时间轴（UTC+8），不要拆成多个 `st.plotly_chart`。

## 面板定义

一个面板 = 一块独立 y 轴区域，包含标题、y 轴、该面板全部折线/柱、参考线、右侧最新值。

### Alpha 面板（自上而下）

| id | 标题 | 数据字段 | 备注 |
|----|------|----------|------|
| `price` | 价格 (USD) | `price` | |
| `top10` | 前十占比 (%) | `top10_pct` | 参考线：策略 `top10_min_pct`、99% |
| `holders` | 持币地址数 | `holders` | |
| `cohort` | 持仓结构 (%) | `smart_money_pct` / `kol_pct` / `dev_pct` / `pro_pct` | 任一有数据即显示面板 |
| `funding` | 合约费率 (%) | `funding_rate`、`last_funding_rate` | 需 `has_futures` |
| `open_interest` | 未平仓合约总价值 | `futures_open_interest` | 需 `has_futures`；存 USDT 名义价值（张数 × 标记价格），`$1.23M` 紧凑格式 |
| `position_ratio` | 持仓量多空比 | **`futures_ls_position_ratio`** | 需 `has_futures`；参考线 1.0 中性 |
| `funding_interval` | 资费间隔 (小时) | `funding_interval_hours` | 需 `has_futures` |

### Spot-only 面板（自上而下）

| id | 标题 | 数据字段 | 备注 |
|----|------|----------|------|
| `price` | Binance Spot 价格 (USD) | `price` | |
| `volume` | 成交量 | `volume_24h` | |
| `funding` | 资金费率 (%) | futures 历史的 `funding_rate` / `last_funding_rate` | 需 `has_futures` |
| `open_interest` | 未平仓合约总价值 | futures 历史的 `futures_open_interest` | 需 `has_futures`；USDT 名义价值，`$1.23M` 紧凑格式 |
| `position_ratio` | 持仓量多空比 | futures 历史的 **`futures_ls_position_ratio`** | 需 `has_futures`；参考线 1.0 中性 |

## 字段口径

- **持仓量多空比** 只用 `futures_ls_position_ratio`（Binance 大户持仓量多空比）。
- **不得**使用 `futures_ls_account_ratio`（人数多空比）。
- 未平仓合约总价值使用 `futures_open_interest`（USDT 名义价值 = 未平仓张数 × 标记价格）。

## 显示 / 隐藏规则

面板是否渲染必须同时满足：

1. 当前时间范围内该面板有数据。
2. 用户在「显示图表」中勾选了该面板。

`visible_panels is None`（未传）时，默认显示全部**有数据**的面板，保持升级后不丢信息。

### 页面勾选 vs 图例点击

| 操作 | 效果 |
|------|------|
| 「显示图表」取消勾选 | **整块面板消失**：标题、y 轴、折线、参考线、右侧最新值都不出现；剩余面板重新排布，图高按面板数缩放 |
| 点击 Plotly 图例把某条线变灰 | 只临时隐藏该 **trace**，面板和坐标轴仍在。这不是删面板的方式 |

不要依赖 legend 承担「删除面板」职责。

切代币或 Alpha / Spot 图类型切换时，勾选状态互不污染；新代币默认勾选其全部可用面板。

## Hover

每个 trace 的 hover 都必须同时显示：

1. 时间：`YYYY-MM-DD HH:mm`（`%{x|%Y-%m-%d %H:%M}`）
2. 该点数值（带单位，与原先 y 格式一致）

价格图不是唯一带时间的面板。跨子图灰色虚线 spike 仍保留。

## 其他交互（保持）

- K 线刻度：`dashboard/chart_timeframes.py`，默认 15m，固定约 384 根。
- 稀疏快照 `resample().last()` + 指定列 ffill（含 `futures_open_interest`、`futures_ls_position_ratio`）。
- Alpha 图：手工多行 layout + 底部共享 x 轴 + 右侧最新值。
- 导出 PNG 包含图上方摘要；外出快照邮件截取页面上**实际显示**的全部 Plotly 图。

## 明确不做

- 不改采集、不改 SQLite schema。
- 不把每个指标拆成独立 Plotly 图（会丢掉统一 hover / spike / 导出）。
- 不换 Altair / ECharts / 自定义前端。
- 新增指标时只加面板 spec，不要再手写一组错位的 row / yaxis。
