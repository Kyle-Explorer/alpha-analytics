# 日常运维

> 除 `bash setup.sh` / `start_all.sh` 外，Python 命令需先激活虚拟环境：`source .venv/bin/activate`  
> 多数命令支持 `--config /path/to/config.yaml`（默认读项目根目录 `config.yaml`）。

## 一、需手动操作

| 场景 | 命令 | 说明 |
|------|------|------|
| **首次部署** | `bash setup.sh` | 创建 `.venv`、安装依赖、初始化 SQLite |
| **重启 / 开机后** | 见 [01-quickstart.md](01-quickstart.md) | 先开代理 → `start_all.sh` → 建议 `--once` |
| **启动服务** | `bash start_all.sh` | 后台启动看板 + 采集 + watchdog + 日报 |
| **停止服务** | `bash stop_all.sh` | 停止全部进程并清理 orphan |
| **改配置后重启** | `bash stop_all.sh && bash start_all.sh` | 修改 config.yaml 或 collector/dashboard 代码后需重启 |
| **改表头中文** | 编辑 `labels.yaml` | 保存后刷新看板，**无需**重启 |
| **看最近新上** | 看板侧边栏 → **最近新上** | 默认近 14 天，可切换 7/30 天；表格页底部可一键打开单币分析 |
| **回归测试** | `pytest tests/ -v` | 变更后验证 |
| **前台调试看板** | `bash run_dashboard.sh` | 或 `streamlit run dashboard/app.py` |
| **前台调试采集** | `bash run_collector.sh` | 可加 `--once` |
| **验证采集一轮** | `python collector/scheduler.py --once` | 含评分、回测 |
| **补全合约资费** | `python collector/fetch_snapshots.py --backfill-funding` | funding 为空时补写 |
| **补采集缺口（手动）** | `python collector/backfill_snapshot_gaps.py --dry-run` | 按等级频率用 K 线补价格；`--since-hours 72` 缩窗口；去掉 `--dry-run` 写库 |
| **Spot 脏 pair dry-run** | `python scripts/cleanup_spot_pair_anomalies.py` | 只列出异常 spot-only / candidate，不写库 |
| **Spot 脏 pair 清理** | `python scripts/cleanup_spot_pair_anomalies.py --apply` | 将异常 spot-only 归档到 10 级，并标记 candidate skipped |
| **评分历史瘦身 dry-run** | `python scripts/prune_score_history.py` | 保留 14 天完整、90 天内每日每币 1 条、90 天外每日 TopN |
| **评分历史瘦身** | `python scripts/prune_score_history.py --apply` | 执行历史表清理；latest 表不受影响 |
| **健康巡检** | `python scripts/health_report.py` | 每周运行，输出 DB / 采集 / 脏 pair / 回测摘要 |
| **单币立即采集** | `python collector/fetch_snapshots.py --token-id <ID>` | 手动添加代币后 |
| **告警联调** | `python collector/alerts.py --once --force` | 强制发测试邮件 |
| **日报预览** | `python collector/daily_report.py --print` | 打印正文不发邮件 |
| **日报立即发送** | `python collector/daily_report.py --once --force` | 忽略已发送标记 |
| **指定日期日报** | `python collector/daily_report.py --date 2026-06-30 --force` | 以该日 08:00 为窗口终点 |
| **外出守护查看代币** | `python collector/away_snapshot_report.py --print-tokens` | 只列出会发送快照的 0 级代币 |
| **外出守护立即发送** | `python collector/away_snapshot_report.py --once --force` | 立即截取 0 级单币分析页并邮件发送 PNG 附件 |
| **关闭外出守护** | 将 `config.yaml` 里的 `away_snapshot_report.enabled` 改为 `false` 后重启 | 默认开启，回来后可关闭 |
| **看日志** | 见下方「日志文件」 | |

### 回测与权重优化（按需）

| 命令 | 说明 |
|------|------|
| `python scorer/backtest_runner.py --force` | 立即跑 FP + 策略两套回测 |
| `python scorer/futures_probability.py --backtest` | 仅 FP 回测 |
| `python scorer/harvest_backtest.py --backtest` | 仅策略榜单回测 |
| `python scorer/futures_probability.py --optimize-weights` | FP 权重随机搜索 |
| `python scorer/harvest_backtest.py --optimize` | 策略阈值建议 |

## 二、自动运行（也可手动触发）

`start_all.sh` 启动后，采集调度器每 **15 分钟**检查一次（取配置与最细等级间隔的较小值），只采集「到期」代币。

**每个采集周期内的自动顺序：**

1. 同步 Alpha 代币列表 → 2. 拉快照 → 3. 自动分级 → 4. 事件检测 → 5. 收割评分 → 6. FP 评分 → 7. 每日回测（≥24h 间隔）

| 自动步骤 | 手动等价命令 |
|----------|--------------|
| 同步代币列表 | `python collector/fetch_token_list.py` |
| 采集快照 + 评分/回测 | `python collector/fetch_snapshots.py` |
| 定时调度 | `python collector/scheduler.py` |
| 事件检测 | `python events/detect_changes.py` |
| 收割评分 | `python scorer/harvest_score.py` |
| FP 评分 | `python scorer/futures_probability.py` |
| 每日回测 | `python scorer/backtest_runner.py` |
| 采集健康 watchdog | `python collector/alerts.py` |
| 每日邮件日报 | `python collector/daily_report.py` |
| 外出守护快照邮件 | `python collector/away_snapshot_report.py` |

## 三、完全自动（无需手动）

| 能力 | 说明 |
|------|------|
| 数据库初始化与迁移 | 首次连接时自动建表、补列 |
| Bootstrap 全量采集 | 前 7 天全代币，之后分级 |
| 自动分级 | 迁移后首 7 天冻结；到期**一次性**划分 1/2–9 级，之后仅手动（见 [03-configuration.md](03-configuration.md)） |
| 合约状态防抖 | Futures API 失败时保留上一轮 has_futures |
| 资费字段沿用 | funding 为空时沿用上一条非空值 |
| 事件去重 | futures_listed 仅首次写入 |
| 回测节流 | 样本不足时不覆盖生产权重 |
| 界面状态持久化 | 表格视图、上次分析代币存 app_meta |

## 日志文件

```bash
tail -f logs/dashboard.log
tail -f logs/collector.log
tail -f logs/watchdog.log
tail -f logs/daily_report.log
tail -f logs/away_snapshot_report.log
```

采集日志应含 `[scheduler] Cycle start/done`；成功采集出现 `Captured N snapshots (0 errors)`。

## 采集器运维要点

- `stop_all.sh` 会清理 orphan `collector/scheduler.py` 进程
- `start_all.sh` 检测已有进程，避免重复启动
- 采集停止常见原因：代理未开、同一合约重复插入（已修复合并逻辑）

## 看板内手动操作

手动添加代币、改采集等级、编辑表格字段/筛选视图、单币分析等，均在 http://localhost:8501 完成。详见 [06-dashboard-guide.md](06-dashboard-guide.md)。
