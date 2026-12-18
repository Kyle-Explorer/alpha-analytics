# 配置说明

## 配置文件一览

| 文件 | 用途 |
|------|------|
| [`config.yaml`](../config.yaml) | 采集频率、分级、策略阈值、代理、SMTP、时区 |
| [`labels.yaml`](../labels.yaml) | 看板表头中文、阶段/事件/等级枚举显示 |
| [`data/spot_listing_seeds.yaml`](../data/spot_listing_seeds.yaml) | 现货上币种子数据 |
| [`data/token_lifecycle_overrides.yaml`](../data/token_lifecycle_overrides.yaml) | 代币生命周期手动覆盖 |

修改 `labels.yaml` 里的 `columns` 段即可改变表格列名，无需改代码或重启服务。

## 时区（UTC+8）

- 全工具统一使用 **UTC+8（北京时间）** 写入与展示
- `captured_at`、事件时间等以 `+08:00` ISO 格式存储
- 曾以 UTC 存储的数据会在启动时自动加 8 小时迁移一次

## 网络代理

国内网络需启用代理：

```yaml
proxy:
  enabled: true
  use_env: true   # 读取终端 http_proxy / https_proxy
  http: ""        # 也可写死，如 http://127.0.0.1:33210
  https: ""
```

修改后重启：`bash stop_all.sh && bash start_all.sh`

## 采集等级（0–10）

| 等级 | 频率 | 说明 |
|------|------|------|
| 0 | 15 分钟（逐币可改，1 分钟刻度） | 仅手动添加，不参与自动划分 |
| 1 | 30 分钟 | 保留现有 1 级 + 从 2–9 池按优先级补入 top N |
| 2 | 1 小时 | 自动划分桶（2–9 均匀） |
| 3 | 2 小时 | 同上 |
| 4 | 4 小时 | 同上 |
| 5 | 8 小时 | 同上 |
| 6 | 1 天 | 同上 |
| 7 | 2 天 | 同上 |
| 8 | 3 天 | 同上 |
| 9 | 7 天 | 同上 |
| 10 | 不采集 | 归档（原 5 级；股票代币自动归入） |

完整间隔见 `config.yaml` → `tiers` 段。

### 自动划分规则

- **collector bootstrap（前 7 天）**：全量采集，不按等级间隔过滤
- **迁移后首 7 天**（`tier_redistribution_at` 前）：保持迁移后的等级号，不执行 `auto_assign_tiers`
- **到期一次性划分**：1 级 = 现有 1 级 ∪ 池中 top `tier1_promote_from_pool`（默认 20）；其余按优先级分数均匀划入 2–9 级；写入 `tier_auto_redistribution_done_at` 后**不再自动划分**，仅在「采集等级管理」手动调整
- **0 级、10 级**：不参与自动划分

### 相关配置项

```yaml
collector:
  scheduler_interval_minutes: 15   # 实际 ≤ 最细等级间隔（0 级 15 分钟）

tier_initial_redistribution_days: 7
tier1_promote_from_pool: 20
alpha_new_token_tier1_days: 7   # 新 Alpha 入库后 1 级锁定采集天数，期满按 priority_score 落入 2-9
tier_quotas:
  "1": 20    # 仅 1 级补入名额；原 2/3 级名额已废弃
```

- **新 Alpha 观察期**：首次入库默认 **1 级 + tier_locked**；满 `alpha_new_token_tier1_days`（默认 7）后采集周期内自动解锁并按分数划入 2–9 级
- **股票代币**：自动 `tier=10`、排除采集（`stockState=true`）

## 策略阈值（strategy 段）

关键参数（完整列表见 `config.yaml`）：

| 参数 | 默认 | 说明 |
|------|------|------|
| `top10_min_pct` | 95.0 | 高控盘阈值 |
| `funding_extreme_negative_rate` | -0.0088 | 极端负费率（回测优化值） |
| `funding_harvest_interval_hours` | 4 | 收割期资费间隔上限 |
| `funding_one_hour_alert_rate` | -0.005 | 1h 资费告警线 |

## Futures Probability（futures_probability 段）

- `level_thresholds`：very_high / high / medium 分数线
- `default_weights`：S/A/B 层特征权重
- 优化后权重写入 `app_meta`，**不自动**改 config.yaml

## 每日邮件日报（daily_report 段）

```yaml
daily_report:
  enabled: true
  send_time: "09:00"      # UTC+8
  day_boundary_hour: 8    # 统计日界：前一日 08:00 ~ 当日 08:00
  max_items_per_section: 5
  fetch_binance_announcements: true
```

SMTP 复用 `alerts.email` 配置。

## 邮箱告警（alerts 段）

```yaml
alerts:
  enabled: true
  max_silence_hours: 2
  check_interval_minutes: 30
  alert_cooldown_hours: 2
  email:
    smtp_host: smtp.qq.com
    smtp_port: 587
    use_tls: true
    username: "your@email.com"
    password: "授权码"      # 建议改用环境变量，见下方
    from_addr: "your@email.com"
    to_addrs: [recipient@email.com]
```

### 安全建议（P0）

**不要把真实密码提交到 git。** 任选其一：

1. 复制 `config.local.yaml.example` 为 `config.local.yaml`（已 gitignore），填写 `alerts.email.password`
2. 环境变量 `export ALERTS_SMTP_PASSWORD="授权码"`（优先级更高）

`load_config()` 会自动合并 `config.local.yaml` 并读取环境变量。

测试：`python collector/alerts.py --once --force`

## 现货采集池（spot_universe 段）

- 市值 Top200 + 2026 新上现货 + 公告检测
- `tier_bootstrap_days: 7`：先全 1 级高频，之后按市值分组
- `top_tier_locked_count: 20`：Top20 永久锁定 1 级

## 回测（backtest 段）

```yaml
backtest:
  min_interval_hours: 24
  min_samples: 5
```

## Cursor / Streamlit 相关

`User/settings.json` 中 `cursor.general.disableHttp2: true` 为 Cursor IDE 设置，与项目采集无关。
