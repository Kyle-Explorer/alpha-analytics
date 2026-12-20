# 常见问题排查

## 重启后服务未运行

**现象**：看板打不开、快照时间不更新。

**原因**：项目不会随 macOS 自动启动。

**处理**：

```bash
nc -z 127.0.0.1 33210 && echo "代理 OK" || echo "代理未启动"
cd alpha-analytics && bash start_all.sh
source .venv/bin/activate && python collector/scheduler.py --once
```

详见 [01-quickstart.md](01-quickstart.md)。

## 看板改了代码但刷新无效

**现象**：已改 K 线刻度、采集等级等，刷新 `http://localhost:8501` 仍显示旧界面。

**原因**：

1. Streamlit 进程仍在跑旧 Python 代码，普通 F5 不会重载
2. `st.session_state` 可能保留旧选项（如 K 线 `30m`、`1h`）

**处理**：

```bash
bash stop_all.sh && bash start_all.sh
```

浏览器 **硬刷新**（`Cmd+Shift+R`）或菜单 **Rerun**。单币分析在「单币分析」标签页（第 2 个 tab）。

## Spot universe 同步警告（已修复）

若日志仍出现 `fetch_and_cache_announcements is not defined`，说明运行的是旧代码，请重启采集器。当前版本已在 `spot_universe.py` 补全 import。

## 单个代币采集跳过（如 BA / BATRY）

**现象**：`Skipped BA: spot pair BAUSDT not listed on Binance yet`

**说明**：该 spot-only 代币在 Binance 尚无有效 K 线交易对，采集器**跳过**而非报错；不影响整轮 `Captured N snapshots`。

## 采集器中途停更

**现象**：`last_collected_at` 长时间不更新。

**排查**：

1. `tail -f logs/collector.log`，确认有 `[scheduler] Cycle start` / `Cycle done`
2. 若进程崩溃，常见原因为 import 错误（如 `fp_config`、`load_hot_sectors`）—— 2026-07-14 已修复
3. `bash stop_all.sh && bash start_all.sh` 后执行 `python collector/scheduler.py --once`

## 代理 / Connection refused

**现象**：`logs/collector.log` 出现 `Connection refused`，快照时间不更新。

**处理**：

1. 打开梯达 / Clash / Surge 等代理客户端
2. 确认 `nc -z 127.0.0.1 33210` 成功
3. `config.yaml` 中 `proxy.enabled: true` 且 `use_env: true` 时，终端需有 `http_proxy`
4. 重启采集：`bash stop_all.sh && bash start_all.sh`

## 单个代币采集失败（历史：BA / BATRY 400）

旧版本可能对未上市 spot 交易对报 `400 Bad Request` 并刷屏。当前版本改为 `Skipped ... not listed`，见上文「单个代币采集跳过」。

## 采集器重复 / orphan 进程

**处理**：

```bash
bash stop_all.sh
pgrep -fl scheduler || echo "无残留"
bash start_all.sh
```

## 日报 / 告警未收到

1. 确认 `config.yaml` 中 `daily_report.enabled` / `alerts.enabled` 为 true
2. 检查 SMTP 配置（勿将密码提交 git）
3. 测试：`python collector/alerts.py --once --force`
4. 日志：`tail -f logs/daily_report.log` / `watchdog.log`

## 看板慢 / 卡顿

**可能原因**：Streamlit 每次交互全量查库，无缓存（见优化报告 P1）。

**临时**：减少表格显示字段、避免「全部代币」+ 复杂筛选同时开。

## 改 config 后不生效

修改 `config.yaml` 后必须：

```bash
bash stop_all.sh && bash start_all.sh
```

改 `labels.yaml` 只需刷新浏览器。改 `config.yaml` 或 Python 代码需重启服务（见 [01-quickstart.md](01-quickstart.md)）。

## 数据库体积过大

`data/alpha_analytics.db` 会随快照增长。可定期备份；清理历史快照需自行 SQL（暂无内置归档命令）。

## GitHub Actions 定时采集不出现

**现象**：Actions 里 `Alpha collector` 只有手动的 `workflow_dispatch`，没有 `Alpha collector schedule` 的 `schedule` 事件。

**原因**（官方文档 + 本仓库 API 可对账）：

- **延迟（有据）**：GitHub 写明 schedule 在高负载时可能**推迟**运行，整点前后更易延迟。  
  出处：[Events — schedule](https://docs.github.com/en/actions/using-workflows/events-that-trigger-workflows#schedule)、[Troubleshooting workflows](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows)。  
  本仓库实证：`daily_report` 设 `0 1 * * *`（UTC 01:00），实际 `schedule` 约在 **05:49–05:51 UTC** 才出现 run（延迟约 4h50m），Runs API 里能看到该次 `event=schedule`。
- **丢弃（官方允许、API 无法单条证明）**：同页写明负载足够高时 **“some queued jobs may be dropped”**。被丢的刻度**不会**出现在 Runs 列表；只能看到「应有的一次 `schedule` run 从未出现」。  
  本仓库推断：`collect` 曾用 `*/30` 约 40h 内 API 仅 **10** 次 `schedule`（约 80 个理论刻度），且 `07:43 UTC` 之后至今**零**次任何 workflow 的 `schedule`（含 `collect-trigger`）。
- **长时间不跑 schedule、手动仍可用**：文档 [Troubleshooting](https://docs.github.com/en/actions/how-tos/troubleshoot-workflows) 称可能与 workflow 关联 **actor** 有关，建议在默认分支**改 cron 值**重新注册（见 `collect-trigger.yml`）。
- 采集 job 常 **50–56 分钟**（见下），与 30 分钟 cron **不可能严格对齐**；`cancel-in-progress: false` 时只会有一个 pending，不是「没调度」的唯一解释。

**看「丢弃」不是看某张隐藏报表**：在 GitHub **Actions → 对应工作流 → Runs** 用 `event=schedule` 过滤，或 CLI：`gh api 'repos/Kyle-Explorer/alpha-analytics/actions/runs?event=schedule'`。没有某时刻的 run 记录 ≠ 证明官方丢弃了该刻度，但在文档允许丢弃 + 长期缺口时，是合理推断。

**处理**：

1. 确认 [Actions](https://github.com/Kyle-Explorer/alpha-analytics/actions) 中存在工作流 **Alpha collector schedule**（UTC `:17`/`:47`）。
2. 手动验证链路：`bash scripts/trigger_cloud_collect.sh`（需本机 `gh auth login`）→ 应先后出现 schedule 的 dispatch 与 collector 运行。
3. 若数小时内仍无任何 `schedule`：用外部 cron（如 [cron-job.org](https://cron-job.org)）每 30 分钟对同一仓库调用 `POST /repos/{owner}/{repo}/dispatches`（`event_type: alpha-collect`），或 `POST .../actions/workflows/collect-trigger.yml/dispatches`，PAT 需 `actions:write`。
4. 长期仅依赖本机：在 Mac `crontab` 中定时执行 `scripts/trigger_cloud_collect.sh`（电脑需在线）。

详见 [08-deployment.md](08-deployment.md)。

## 仍无法解决

1. 收集 `logs/collector.log` 最近一轮 `[scheduler] Cycle` 段落
2. 确认 Cursor/看板报错截图
3. 参考 [reviews/code-optimization-report.md](reviews/code-optimization-report.md)
