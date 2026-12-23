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

## 单币分析加载慢或希望立即刷新

Turso 模式下，页面每次交互先读取采集、Mac 补采和分析进度。单币分析在当前会话内缓存币种列表 60 秒、最近三个币的详情各 30 秒。新进度写入后，下次交互会重新读取。页面静置时不会自动轮询。点击「刷新数据」可跳过缓存。手动添加代币或修改采集等级会清除本会话的快速缓存，笔记和提醒始终从数据库读取。

同一次页面渲染只复用已提交的空闲连接，渲染结束后关闭。云端数据库由采集端初始化和迁移。打开看板时直接读取已建好的表，无需写入 dashboard_schema_stamp。首次使用空库或升级后遇到缺表、缺字段提示，请先核对数据库地址和采集端迁移结果。本地 SQLite 仍会自动建表。

如果只在首次打开时慢，请区分进程启动和页面数据加载。如果切换刻度仍然慢，请分别记录切换同一币种的刻度、切换到新币、点击「刷新数据」的耗时，并检查是否出现断连提示。

## 看板出现 Turso 断连提示

`Hrana` 报 `tls handshake eof` 表示建立加密连接时连接意外结束。它与币安接口的 451 分属两条访问链路。仅凭这条错误不能定位是本机网络、中间链路还是数据库服务端导致。

- 看板在纯读取阶段遇到已识别的短暂断连时，最多重新连接两次。一旦该连接已执行写入或开启显式事务，就不再自动重放请求。保存笔记、调整等级等操作遇到断连后，先重新连接核对结果，再决定是否重新提交。
- 单币分析和数据概览保留当前会话最近一次完整读取。断连后若看到只读缓存提示，请先检查快照时间，点击「重新连接」可再次读取。单币详情只保留最近一个币种，不会把其他币的图表当成当前币显示。缓存模式暂停等级编辑和笔记操作。
- 首次访问、刷新浏览器产生新会话或重启进程后可能没有可用缓存。此时可点击「重新连接 Turso」。持续失败时，记录时间、受影响页面和故障范围，对照同一时段云端采集状态排查。不要发送数据库令牌，也不要因连接故障重新导入或清空数据库。

## 改 config 后不生效

修改 `config.yaml` 后必须：

```bash
bash stop_all.sh && bash start_all.sh
```

改 `labels.yaml` 只需刷新浏览器。改 `config.yaml` 或 Python 代码需重启服务（见 [01-quickstart.md](01-quickstart.md)）。

## 数据库体积过大

`data/alpha_analytics.db` 会随快照增长。可定期备份；清理历史快照需自行 SQL（暂无内置归档命令）。

## GitHub Actions 定时采集不出现

按 [云端采集和验收](11-cloud-collection.md) 逐层检查 `collect.yml` 调度、并发、采集质量和 `analyze.yml` 进度。旧包装工作流不再定时触发。HTTP 451 会造成数据降级，不能只看工作流是否绿色。

## 仍无法解决

1. 收集 `logs/collector.log` 最近一轮 `[scheduler] Cycle` 段落
2. 确认 Cursor/看板报错截图
3. 参考 [reviews/code-optimization-report.md](reviews/code-optimization-report.md)
