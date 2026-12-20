# 部署与跨设备访问

## 采集如何运行？需要一直开电脑吗？

| 方式 | 电脑要开吗 | 说明 |
|------|------------|------|
| 本地 `start_all.sh` | **要** | Mac 休眠/关机则停止 |
| 云服务器 VPS | 否 | 推荐：轻量云 + `start_all.sh` |
| GitHub Actions 定时 | 否 | 免费额度内可每 30min 触发 `scheduler.py --once`（见 `.github/workflows/`） |
| macOS `launchd` / cron | 要（开机时跑） | 可只跑采集器 |
| Turso + Actions | 否 | 数据库在 Turso；本机看板可导出 `TURSO_*` 直连云端库 |

**结论**：若希望「人不在、电脑关着也采集」，需部署到 **云 VPS**、**Turso + GitHub Actions**，或两者组合。

### Turso / 无服务器（GitHub Actions）

- 工作流：`collect-trigger.yml`（UTC `:17`/`:47` 定时触发）→ `collect.yml`（`scheduler.py --once` + `alerts.py --check-only`）、`daily_report.yml`（北京时间约 09:17 日报）。
- Actions 里 **Alpha collector schedule** 应出现 `schedule` 事件；**Alpha collector** 为被触发的 `workflow_dispatch`（属正常）。
- GitHub `schedule` 可能**延迟**（本库日报曾晚 ~5h）或在高负载下**丢弃**队列任务（官方文档描述，Runs API 看不到被丢刻度）。若长时间无 `schedule`，改 `collect-trigger.yml` 的 cron 或见 [09-troubleshooting.md](09-troubleshooting.md)。单轮采集含 Turso 评分常 **50–60 分钟**，workflow `timeout-minutes` 已设 **90**。
- 在仓库 Secrets 配置：`TURSO_DATABASE_URL`、`TURSO_AUTH_TOKEN`、以及 `ALPHA_SMTP_*`（或沿用 `ALERTS_SMTP_*` 于本机）。
- Actions 环境变量：`ALPHA_PROXY_ENABLED=false`、`ALPHA_SERVERLESS=true`（已写入 workflow）。
- 本机若存在 **`.env`**，`start_all.sh` 会自动加载，看板与采集器连 **Turso**（与 Actions 同库）；删掉 `.env` 则退回本地 `data/alpha_analytics.db`。
- 仅开看板且不跑 `start_all.sh` 时：`set -a && source .env && set +a` 后再 `streamlit run dashboard/app.py`。
- 工作流：`collect.yml`（约每 30min 采集）、`lifecycle.yml`（每日 lifecycle 推断）、`daily_report.yml`（每日约 09:17 日报）。
- 正式库迁移步骤（瘦身 + `turso db create --from-file`）：`bash scripts/migrate_to_turso.sh`

## VPS 部署要点

1. 克隆/上传项目，执行 `bash setup.sh`
2. 配置代理（若在国内机房需出站代理访问 Binance）
3. `bash start_all.sh`；用 `screen`/`tmux` 或 systemd 保活
4. 数据库与看板同机；外网访问看板需 Nginx 反代 + 鉴权

## 手机 / 跨设备查看

| 方案 | 难度 | 说明 |
|------|------|------|
| **Streamlit Community Cloud** | 低 | 免费托管看板（DB 需云存储或 Postgres） |
| **VPS + Nginx 反代** | 中 | `your-domain.com` → 8501 |
| **Tailscale** | 低 | 手机访问家里 Mac 的 `http://100.x.x.x:8501` |
| **Cloudflare Tunnel** | 中 | 免费暴露本地 8501（需设访问密码） |

本地 `localhost:8501` 只能本机访问。

## macOS 开机自启（可选）

项目默认**不**随系统启动。可自建 `launchd` plist：

- 先确保代理客户端自启
- plist 中 `WorkingDirectory` 指向项目根
- `ProgramArguments`：`/bin/bash` `start_all.sh`
- 日志重定向到 `logs/`

具体 plist 示例未内置，需按本机路径自行编写。

## 代理与部署

国内 VPS 或本地均需代理访问 Binance API，见 [03-configuration.md](03-configuration.md)。

## 安全提醒

- 公网暴露 Streamlit 务必加密码或 VPN
- 不要把含 SMTP 密码的 `config.yaml` 提交到 git
- 见 [09-troubleshooting.md](09-troubleshooting.md)
