# 云端采集和验收

## 现在的问题

2026-12-21 北京时间 15:22 查询 Actions。自 12 月 20 日 21:17 左右上线定时包装工作流后，取 22:00 至次日 15:00 共 17 小时，按每小时两次共有 34 个计划时点。期间只看到了 3 个对应的 schedule 运行，均很快派发了真正的采集。此处只统计创建时间落入窗口的记录，无法把运行逐个对应到计划时点。手动运行单独统计。

| 包装工作流创建时间（北京） | 采集创建时间 | 采集结束时间 | 采集时长 |
| --- | --- | --- | --- |
| [03:23:00](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50669112867) | [03:23:10](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50669131642) | 04:21:24 | 58 分 14 秒 |
| [06:53:21](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50691212368) | [06:53:30](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50691227201) | 08:02:08 | 68 分 38 秒 |
| [10:16:35](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50713122613) | [10:16:43](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50713137114) | 11:23:57 | 67 分 14 秒 |

[最近一轮日志](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50713137114)中，10:17:14 进入采集，10:19:37 选币完成，10:34:35 进入事件检测，10:46:31 进入打分，11:23:28 打分结束。约 49 分钟消耗在事件和评分。现货和合约目录均返回 HTTP 451，385 个到期现货币被推迟，309 个其他代币产出快照。旧日志的 0 errors 不含延后项。

[GitHub 调度说明](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule)说明高负载下会延迟，部分排队任务可能丢失。运行列表不能证明具体哪个时点被丢弃。换分钟或增加一层同源定时器无法保证准点。[默认并发策略](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)还会替换同组旧的等待任务。排查时分开看触发记录、队列、运行时长和实际入库。

## 合并后的运行路径

1. `collect.yml` 直接按 UTC 每小时 17、47 分触发。支持手动派发和原来的 `repository_dispatch` 事件 `alpha-collect`。旧的 `collect-trigger.yml` 仅兼容手动入口。Actions 同一时间只跑一个采集，运行中的任务不会被下次触发取消。
2. 采集器在 Turso 的 `app_meta` 竞争一个有期限的写入权。相同时间只有一个新版调度器能开始。以最近成功轮的快照时间为准，云端 25 分钟内、Mac 35 分钟内跳过。跳过不刷新成功时间。锁在退出时按持有者释放，崩溃后至多 45 分钟过期，进程在 44 分钟后拒绝继续访问数据库。只保护新版调度器，旧进程、手动改库和单币采集不受此锁保护。
3. 逐币预算 25 分钟。已写入且无连续错误时，剩余不足 2 分钟就让未处理币保留到期状态。优先 Alpha，再处理现货。同层按未采和距上次时间排序。任务总上限 40 分钟。连续失败、错误率或超时熔断均不更新成功时间。没有到期币时保持原时间。缺少 Turso 配置直接失败。第 1 级允许提前 2 分钟抵消启动抖动。半小时轮询无法保证第 0 级每 15 分钟更新。
4. `analyze.yml` 在 main 的采集成功后运行，独立排队。读取最新完成轮，按上次分析进度筛出有变化的代币，共用 7 天历史做事件和收割分。合并积压时只评各币最新状态，可能错过中间瞬时事件。首次分析忽略 7 天以前的旧数据。FP 依赖全市场横截面，两次成功计算至少间隔 6 小时。FP 仍读执行时的活动库，不能作为严格冻结时点的历史回放。分析单独失败时可手动重跑，无需重复采集。Mac 单独接管期间，分析等下一次成功的云端运行或手动派发。
5. `daily_report.yml` 的邮件用 `--once` 发送最新完整窗口。旧命令默认启动常驻循环，[曾被 20 分钟超时取消](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50587841700)。按窗口防重，发送失败报错。AHR999 使用独立任务安装 Chromium，跳过本机 CSV 导入。历史人工拐点仍需来自已迁移库。生命周期任务每日补齐上市日期。日报和生命周期仍受原生定时延迟影响。

## 合并后接入独立时钟

**选择一种外部触发方式**。只合并工作流能缩短采集占用，无法补偿平台没有发出的定时事件。优先使用自己控制且获准访问 GitHub 的常开主机。若不使用常开主机，可选免费 HTTP 定时服务。两种方式都不需要 Turso、SMTP、交易所密钥或历史库。

**常开主机或仅负责触发的 Mac**

只复制 `scripts/trigger_cloud_collect.sh` 和 `scripts/install_cloud_collect_cron.sh` 到任意目录的 `scripts/` 下，保留执行权限。需要 bash、gh 和 crontab。用仓库所有者签发、只授权此仓库、可到期的细粒度令牌，权限为 Actions 读写。令牌可以触发其他工作流，须像密钥一样保管。不要复制个人完整 gh 配置到共享机器。脚本优先读当前用户的 `~/.config/alpha-analytics/actions-token` 纯文本文件（目录 700，文件 600），也支持 gh 的现有登录。不要写入仓库、crontab、URL 或日志。

```bash
bash scripts/trigger_cloud_collect.sh --dry-run
bash scripts/install_cloud_collect_cron.sh
tail -f logs/cloud_trigger_cron.log
# 仅移除本项目条目
bash scripts/install_cloud_collect_cron.sh --remove
```

安装时先只读预检，每 5 分钟检查一次 main 上的 collect.yml。busy 表示已有活动任务，recent 表示有 30 分钟内启动且已成功的任务，dispatch 才派发。dry-run 只显示判断。查询失败不盲发。成功运行可能是锁冲突或没有到期币，仍须检查数据库。若 触发主机休眠、令牌到期、GitHub 整体故障或外网中断，触发仍可能缺失。

**免费 HTTP 定时服务**

例如 [cron-job.org](https://cron-job.org/en/faq/) 支持带请求体的定时 POST。采用此方案意味着信任服务商托管令牌。若不能接受，请使用上面的两脚本方案。按 [GitHub workflow dispatch 文档](https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event)，每小时 17、47 分向下面地址派发。使用服务的私密请求头配置，关闭响应留存，开启失败通知，先手动测试一次。两种时钟同时触发时由并发组和数据库去重，仍会多启动短任务。

```http
POST https://api.github.com/repos/Kyle-Explorer/alpha-analytics/actions/workflows/collect.yml/dispatches
Authorization: Bearer <仅限此仓库的 Actions write 令牌>
Accept: application/vnd.github+json
Content-Type: application/json

{"ref":"main"}
```

**原采集 Mac 作为数据备机**

先停旧版 `bash stop_all.sh`，确认没有另装的旧 cron、launchd 或独立采集进程。将原有 Turso 两项凭证放在该 Mac 本机未跟踪的 `.env`，然后运行 `bash start_all.sh`。此模式只开本地看板和备用采集器，不开本地日报、watchdog、截图和 AHR999。机器清醒且进程在运行时才生效。仅打开看板可加载 `.env` 后运行 `bash run_dashboard.sh`。无 Turso 环境变量时保留本地 SQLite 模式。备机按整轮新鲜度接管，云端持续产出部分数据时不会自动补足每一个缺失字段。只在可正常、合规访问相应接口的环境中使用。

## 上线检查和回滚

- 保留现有生产库，已有数据时不要重跑建库上传或清理历史。在 GitHub Secrets 核对 TURSO_DATABASE_URL、TURSO_AUTH_TOKEN 与 ALPHA_SMTP_HOST、ALPHA_SMTP_PORT、ALPHA_SMTP_USER、ALPHA_SMTP_PASSWORD、ALPHA_SMTP_TO。PR 分支上不运行生产任务。
- 合并后先手动跑一次 Alpha collector，检查 Summary 的写入数、推迟数、合约目录状态和 Alpha analysis 的结果。再次触发时验证去重。观察至少 24 小时，按实际快照统计间隔和覆盖率，目标为大部分轮次 30 分钟左右、无连续两小时静默。告警随任务执行，平台完全不启动时无法自告警。外部时钟需另看失败通知和日志。
- 下列 SQL 只读。第二条将各层拆开看，不能用总量代替合约字段的可用性。历史值可能已被旧版回填，新版目录缺失时标记 `live_no_futures_catalog`，保留历史合约状态，未知的币仍可能按未上合约处理。遇到 451 不据此断言已下架、没合约或资金没有变化。
- [公开仓库标准 runner](https://docs.github.com/en/billing/concepts/product-billing/github-actions)无需付计算分钟费用。[Turso 免费档](https://turso.tech/pricing)当前列出 5 GB、每月 5 亿行读取、1000 万行写入。先确认账号实际配额、其他库占用及费用设置。按 30 天 1440 轮估算，所有作业合计平均每轮应低于约 34.7 万行读取、6944 行写入，索引和看板也会有开销。检查首日增量再推算月用量，不自动删除历史或启用付费。
- 回滚时先暂停独立触发器并停 Mac 备机。等在跑的采集结束，回退此 PR 后再选择一个写入端。新增进度只在 app_meta，快照沿用原表，回退无需删库。不要同时恢复旧版常驻采集和云端采集。

```sql
SELECT key, value FROM app_meta
WHERE key IN ('last_collector_status', 'last_collector_success_at',
              'cloud_collector_capture_at', 'cloud_collector_quality',
              'cloud_analyzed_capture_at', 'cloud_fp_success_at',
              'last_collector_abort_reason', 'daily_report_last_sent_window');

SELECT s.captured_at, t.is_spot_only, COUNT(*) AS captured,
       COUNT(s.price) AS prices, SUM(s.has_futures) AS known_or_prior_futures,
       COUNT(s.funding_rate) AS funding, COUNT(s.futures_open_interest) AS oi,
       COUNT(s.futures_ls_account_ratio) AS accounts,
       COUNT(s.futures_ls_position_ratio) AS top_positions
FROM tokens t JOIN snapshots s ON s.token_id = t.id
WHERE s.captured_at >= strftime('%Y-%m-%dT%H:%M:%S+08:00','now','+8 hours','-1 day')
  AND COALESCE(s.snapshot_source, 'live') <> 'kline_backfill'
GROUP BY s.captured_at, t.is_spot_only ORDER BY s.captured_at DESC;
```
