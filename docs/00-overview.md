# 项目概览

## 这是什么

**Alpha Analytics** 是 Binance Alpha 代币数据分析工具：通过公开 API 自动采集币价、前十持仓占比、持币地址数，并识别控盘收割期机会。

## 解决什么问题

| 问题 | 本工具的做法 |
|------|-------------|
| Alpha 代币数量多、变化快 | 自动同步代币列表 + 分级采集（降低 API 调用） |
| 需要识别「收割期」 | 基于 top10、funding rate、OI 等信号评分 |
| 未上合约代币谁可能先上合约 | Futures Probability 排序模型 |
| 人工盯盘成本高 | Streamlit 看板 + 邮件日报 + 采集健康告警 |

## 不解决什么

- **不是** LLM/AI 分析工具（不消耗 token，只有 HTTP API 请求）
- **不是** 自动交易系统（只读数据 + 展示 + 邮件通知）
- **不是** 7×24 云端服务（本地 `start_all.sh` 需电脑开机；见 [08-deployment.md](08-deployment.md)）

## 核心模块

```
alpha-analytics/
├── collector/     # API 采集 + 分级调度 + 日报/告警
├── db/            # SQLite schema + 数据访问
├── events/        # 生命周期事件检测
├── scorer/        # 收割评分 + Futures Probability + 回测
└── dashboard/     # Streamlit 看板
```

## 文档索引

| 文档 | 内容 |
|------|------|
| [01-quickstart.md](01-quickstart.md) | 安装、启动、重启后流程 |
| [02-operations.md](02-operations.md) | 日常运维、命令、日志 |
| [03-configuration.md](03-configuration.md) | config.yaml、labels.yaml、代理 |
| [04-data-flow.md](04-data-flow.md) | 数据从 API 到看板的流转 |
| [05-strategy-design.md](05-strategy-design.md) | 评分策略与回测 |
| [06-dashboard-guide.md](06-dashboard-guide.md) | 看板使用说明 |
| [07-database-schema.md](07-database-schema.md) | 数据库表与字段 |
| [08-deployment.md](08-deployment.md) | 部署与跨设备访问 |
| [09-troubleshooting.md](09-troubleshooting.md) | 常见问题排查 |
| [10-handoff-requirements.md](10-handoff-requirements.md) | **协作者交接**：业务 + 采集核心 + 云端验收 |
| [reviews/code-optimization-report.md](reviews/code-optimization-report.md) | 代码优化路线图 |
