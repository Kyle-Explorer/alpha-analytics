# Alpha Analytics

Binance Alpha 数据分析工具：通过公开 API 自动采集币价、前十持仓占比、持币地址数，并识别控盘收割期机会。

## 云端运行

使用 Turso + GitHub Actions 时先读 [云端采集和验收](docs/11-cloud-collection.md)。为半小时采集接入独立时钟。带 Turso 环境变量的 `start_all.sh` 只启动看板和备用采集器。

## 快速开始

```bash
cd alpha-analytics
bash setup.sh
bash start_all.sh
```

浏览器打开：**http://localhost:8501** · 停止：`bash stop_all.sh`

代码或 `config.yaml` 变更后需重启服务（仅改 `labels.yaml` 可只刷新浏览器），详见 [docs/01-quickstart.md](docs/01-quickstart.md)。

重启后需先开代理，再执行 `start_all.sh`；详见 [docs/01-quickstart.md](docs/01-quickstart.md)。

## 文档

| 文档 | 说明 |
|------|------|
| [项目概览](docs/00-overview.md) | 目标、模块、不解决什么 |
| [快速开始](docs/01-quickstart.md) | 安装、启动、重启流程 |
| [日常运维](docs/02-operations.md) | 命令、日志、自动/手动任务 |
| [配置说明](docs/03-configuration.md) | config.yaml、分级、代理、告警 |
| [数据流转](docs/04-data-flow.md) | API → SQLite → 评分 → 看板 |
| [策略设计](docs/05-strategy-design.md) | 收割评分、FP、回测 |
| [看板指南](docs/06-dashboard-guide.md) | 筛选、单币分析、手动代币 |
| [单币图需求](docs/chart-requirements-single-token.md) | 面板、hover、勾选隐藏、字段口径 |
| [数据库](docs/07-database-schema.md) | 表结构、迁移、时区 |
| [部署](docs/08-deployment.md) | VPS、手机访问、24h 采集 |
| [故障排查](docs/09-troubleshooting.md) | 代理、采集失败、告警 |
| [**交接与需求（给协作者）**](docs/10-handoff-requirements.md) | 业务目标、**数据采集核心**、云端验收 |

### 设计与变更

| 文档 | 说明 |
|------|------|
| [代码优化报告](docs/reviews/code-optimization-report.md) | 模块调研、优先级路线图 |
| [ADR-0001 文档结构](docs/decisions/ADR-0001-docs-structure.md) | 为何拆分 README |
| [ADR-0002 评分设计](docs/decisions/ADR-0002-scoring-design.md) | 收割 vs FP 边界 |
| [2026-07 变更摘要](docs/changelog/2026-07.md) | 本月重要改动（含 7/14 分级 0–10、看板 K 线） |

## 项目结构

```
alpha-analytics/
├── config.yaml         # 采集与策略配置
├── labels.yaml         # 看板中文表头
├── collector/          # 采集 + 调度 + 日报/告警
├── db/                 # SQLite
├── dashboard/          # Streamlit 看板
├── events/             # 事件检测
├── scorer/             # 评分与回测
└── docs/               # 详细文档
```
