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
2. 采集器在 Turso 的 `app_meta` 竞争一个有期限的写入权。相同时间只有一个新版调度器能开始。以最近成功轮的快照时间为准，云端 25 分钟内、Mac 35 分钟内跳过整轮采集，备机可以单独补缺。跳过不刷新成功时间。锁在退出时按持有者释放，崩溃后至多 45 分钟过期，进程在 44 分钟后拒绝继续访问数据库。只保护新版调度器，旧进程、手动改库和单币采集不受此锁保护。
3. 逐币预算 25 分钟。已写入且无连续错误时，剩余不足 2 分钟就让未处理币保留到期状态。优先 Alpha，再处理现货。同层按未采和距上次时间排序。任务总上限 40 分钟。连续失败、错误率或超时熔断均不更新成功时间。没有到期币时保持原时间。缺少 Turso 配置直接失败。第 1 级允许提前 2 分钟抵消启动抖动。半小时轮询无法保证第 0 级每 15 分钟更新。
4. main 上的采集和健康检查成功后，独立的 `Dispatch Alpha analysis` 作业使用 GitHub 内置令牌对 `analyze.yml` 发起 `workflow_dispatch`。该作业只请求 Actions 写权限，不检出代码，不读取 Turso 凭证。分析独立排队，运行标题包含来源采集的运行 ID。派发失败会显示在采集工作流中，派发成功后还需核实分析本身的结果。读取最新完成轮，按上次分析进度筛出有变化的代币，共用 7 天历史做事件和收割分。合并积压时只评各币最新状态，可能错过中间瞬时事件。首次分析忽略 7 天以前的旧数据。FP 依赖全市场横截面，两次成功计算至少间隔 6 小时。FP 仍读执行时的活动库，不能作为严格冻结时点的历史回放。分析单独失败时可手动重跑，无需重复采集。Mac 单独接管期间，分析等下一次成功的云端运行或手动派发。
5. `daily_report.yml` 的邮件用 `--once` 发送最新完整窗口。旧命令默认启动常驻循环，[曾被 20 分钟超时取消](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50587841700)。按窗口防重，发送失败报错。AHR999 使用独立任务安装 Chromium，跳过本机 CSV 导入。历史人工拐点仍需来自已迁移库。生命周期任务每日补齐上市日期。日报和生命周期仍受原生定时延迟影响。

### 排查缺少分析任务

[一次成功采集](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50799711984)通过兼容入口派发，旧的 `workflow_run` 没有创建下游运行。GitHub 的运行列表无法说明事件未投递的确切原因。[内置令牌触发规则](https://docs.github.com/en/actions/concepts/security/github_token)明确支持显式派发。现在每个成功的主分支采集工作流只保留这一条派发路径。

1. 先看 Alpha collector 的 `Dispatch Alpha analysis` 作业。采集或健康检查失败、被取消、非 main 分支均不自动派发。兼容入口 Alpha collector schedule 变绿只表示已请求采集。
2. 复制采集运行 URL 末尾的数字，在 Alpha analysis 运行标题中核对来源。即使采集因近期已有快照而跳过，仍会派发分析以消费 Mac 补采或上次积压。没有新数据时可正常返回 0 条。
3. 如果派发或评分失败，先检查是否已有排队或运行中的分析。确认没有后，在 main 手动运行 Alpha analysis 即可，来源 ID 可以留空。核对分析日志和 cloud_analyzed_capture_at，避免为了补分析重新采集。

## 合约数据降级和验收

[一次失败的采集](https://github.com/Kyle-Explorer/alpha-analytics/actions/runs/50790860063)在读取 Turso 的 bootstrap_started_at 时断连。采集连接在新一组操作的首次 SELECT 遇到同类断连时仅重连一次。写操作不自动重试。服务端模式先比对 Alpha 名单，跳过未变动的普通币。现货目录不可用时跳过现货池同步及分级。

### 配置备用源

在采集环境使用 COINALYZE_API_KEY，Actions 使用同名仓库 Secret。个人备机也可只设置 COINALYZE_API_KEY_FILE 指向仓库外的私有单行文件，建议权限 600。没有密钥时自动停用，撤去密钥即可关闭。密钥只通过请求头发给 api.coinalyze.net，禁止写入配置文件、命令行参数和日志。

服务端定时采集先查币安。如果币安确认没有对应合约，或下表三项齐全，不请求备用源。缺字段时只补空值，保留币安实测的 0。只匹配 [Coinalyze](https://api.coinalyze.net/v1/doc/) 目录中 Binance 的 USDT 永续合约，按交易对精确匹配，不推断乘数。未找到匹配时不据此判定没有合约。

| 快照字段 | 备用来源 | 限制 |
| --- | --- | --- |
| funding_rate | predicted-funding-rate 的百分数除以 100 | 最长 5 分钟。funding-rate 是上次结算口径，不能替代 |
| futures_open_interest | open-interest 并启用 convert_to_usd | 最长 5 分钟。与币安标记价折算有时点差异 |
| futures_ls_account_ratio | long-short-ratio-history 最新 5 分钟点的 r | 最长 15 分钟。仅作全市场账户比，不代表大户持仓比 |

上次结算费率、结算周期、下次结算时间和大户持仓比缺失时保持空值。快照 futures_provenance 为 JSON，仅列出备用源实际补入的字段，observed 和 received 为 Unix 秒。captured_at 仍是本轮统一时间。新币合约状态未知时不进入未上合约候选池。状态未知或已知有合约但无实时费率时，跳过本轮收割分与做空风险，保留历史记录。

同一进程按 61 秒最多 36 个额度单位控制，每个合约每个指标消耗一个单位。目录故障时一次预取至多 10 个合约，自选和第 0 级优先。遇到 429 遵守 Retry-After，跳过额度不足的请求，不等待额度恢复。多个进程同时使用同一密钥会共享上游限额。免费额度无法保证全市场每轮覆盖，也不能恢复现货接口。

### 补采与独立监控

Mac 和云端共用互斥锁。主轮完成未满 35 分钟且有缺口时，每个主轮最多尝试一次小批补采。直连可用才补相应数据，优先自选，最多 15 个 Alpha、5 个到期现货，逐币阶段预算 3 分钟。按当前时间另存快照，保留原始历史。补采更新对应币的到期时间，不更新整轮成功时间。分析任务读取主轮和补采两个进度的较新值。

可选用 [Healthchecks](https://healthchecks.io/docs/) 创建三个独立检查，将各自的 https://hc-ping.com/ 加 UUID 的完整地址配置为对应 Secret。可先以 30 分钟周期、30 分钟宽限期试运行。心跳只发送空 GET，不带数据库内容，失败不阻断采集。没有配置就不发送。

| Secret | 发送成功心跳的条件 |
| --- | --- |
| ALPHA_HC_CAPTURE_URL | 整轮有快照写入且成功记录已保存 |
| ALPHA_HC_FUTURES_URL | 整轮无逐币错误和预算推迟，至少一币三项齐全，且三项齐全数占本轮采到的已知合约至少 80% |
| ALPHA_HC_ANALYSIS_URL | 至少一次新收割评分写入且分析流程完成 |

局部补采不发送整轮心跳。80% 是初始告警阈值，分母不含未知币和推迟的现货。核对 Actions Summary 及看板的 unknown、contracts、complete_core、fallback 和大户持仓比覆盖数，不能仅凭心跳判断数据完整。建议观察连续 48 小时的 96 个计划窗口，记录自选币各指标实际覆盖和最长空档。

### 离线复盘

例如运行 `python scripts/archive_futures_metrics.py 2026-12-20 BTCUSDT FOGOUSDT AIAUSDT`，按完整 UTC 日读取[币安公开归档](https://github.com/binance/binance-public-data)中的 USDT 永续 metrics。数据单独保存到 data/research/binance_metrics.sqlite 的 daily_metrics 表，不读取 Turso 配置，也不改动实盘快照及评分。按合约和观测时间去重，保留首次本机获取时间 first_seen_utc。该时间不等于文件发布时间。文件尚未发布时可稍后重试。

## 可选的独立时钟

仅可使用获得授权的个人资源。只合并工作流能缩短采集占用，无法补偿平台没有发出的定时事件。优先使用自己控制且获准访问 GitHub 的常开主机。若不使用常开主机，可选免费 HTTP 定时服务。两种方式都不需要 Turso、SMTP、交易所密钥或历史库。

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

先停旧版 `bash stop_all.sh`，确认没有另装的旧 cron、launchd 或独立采集进程。将原有 Turso 两项凭证放在该 Mac 本机未跟踪的 `.env`，然后运行 `bash start_all.sh`。此模式只开本地看板和备用采集器，不开本地日报、watchdog、截图和 AHR999。机器清醒且进程在运行时才生效。仅打开看板可加载 `.env` 后运行 `bash run_dashboard.sh`。无 Turso 环境变量时保留本地 SQLite 模式。备机按整轮新鲜度接管，也可在云端部分成功时补采。只在可正常、合规访问相应接口的环境中使用。

## 上线检查和回滚

- 保留现有生产库，已有数据时不要重跑建库上传或清理历史。在 GitHub Secrets 核对 TURSO_DATABASE_URL、TURSO_AUTH_TOKEN 与 ALPHA_SMTP_HOST、ALPHA_SMTP_PORT、ALPHA_SMTP_USER、ALPHA_SMTP_PASSWORD、ALPHA_SMTP_TO。PR 分支上不运行生产任务。
- 合并后先手动跑一次 Alpha collector，检查 Summary 的写入数、推迟数、合约目录状态和 Alpha analysis 的结果。再次触发时验证去重。观察至少 24 小时，按实际快照统计间隔和覆盖率，目标为大部分轮次 30 分钟左右、无连续两小时静默。告警随任务执行，平台完全不启动时无法自告警。外部时钟需另看失败通知和日志。
- 下列 SQL 只读。第二条将各层拆开看，不能用总量代替合约字段的可用性。历史值可能已被旧版回填，新版目录缺失时标记 `live_no_futures_catalog`，仅保留历史阳性状态，其余未确认币标记为未知。遇到 451 不据此断言已下架、没合约或资金没有变化。
- [公开仓库标准 runner](https://docs.github.com/en/billing/concepts/product-billing/github-actions)无需付计算分钟费用。[Turso 免费档](https://turso.tech/pricing)当前列出 5 GB、每月 5 亿行读取、1000 万行写入。先确认账号实际配额、其他库占用及费用设置。按 30 天 1440 轮估算，所有作业合计平均每轮应低于约 34.7 万行读取、6944 行写入，索引和看板也会有开销。检查首日增量再推算月用量，不自动删除历史或启用付费。
- 回滚时先暂停独立触发器并停 Mac 备机。等在跑的采集结束，回退此 PR 后再选择一个写入端。新增进度在 app_meta，快照表新增可空的 futures_provenance 列，回退时保留该列。不要同时恢复旧版常驻采集和云端采集。

```sql
SELECT key, value FROM app_meta
WHERE key IN ('last_collector_status', 'last_collector_success_at',
              'cloud_collector_capture_at', 'cloud_collector_quality',
              'cloud_repair_capture_at', 'cloud_repair_quality',
              'cloud_analyzed_capture_at', 'cloud_fp_success_at',
              'last_collector_abort_reason', 'daily_report_last_sent_window');

SELECT s.captured_at, t.is_spot_only, COUNT(*) AS captured,
       COUNT(s.price) AS prices, SUM(s.has_futures) AS known_or_prior_futures,
       SUM(s.has_futures IS NULL) AS unknown, COUNT(s.futures_provenance) AS fallback,
       COUNT(s.funding_rate) AS funding, COUNT(s.futures_open_interest) AS oi,
       COUNT(s.futures_ls_account_ratio) AS accounts,
       COUNT(s.futures_ls_position_ratio) AS top_positions
FROM tokens t JOIN snapshots s ON s.token_id = t.id
WHERE s.captured_at >= strftime('%Y-%m-%dT%H:%M:%S+08:00','now','+8 hours','-1 day')
  AND COALESCE(s.snapshot_source, 'live') <> 'kline_backfill'
GROUP BY s.captured_at, t.is_spot_only ORDER BY s.captured_at DESC;
```
