# 快速开始

## 首次部署

```bash
cd alpha-analytics
bash setup.sh              # 创建 .venv、安装依赖、初始化 SQLite
bash start_all.sh          # 后台启动看板 + 采集器 + 告警 + 日报
```

浏览器打开：**http://localhost:8501**

停止服务：

```bash
bash stop_all.sh
```

## 重启 / 开机后流程

项目**不会**随 macOS 自动启动；代理客户端也需单独打开。

```bash
# 1. 先开网络代理，确认本地端口已监听
#    config.yaml 若 proxy.use_env: true，需与终端 http_proxy 一致（常见 127.0.0.1:33210）
nc -z 127.0.0.1 33210 && echo "代理 OK" || echo "代理未启动"

# 2. 启动看板 + 采集器 + 告警/日报
cd alpha-analytics
bash start_all.sh

# 3. （推荐）立即验证一轮采集
source .venv/bin/activate
python collector/scheduler.py --once

# 4. 打开看板 http://localhost:8501
```

| 步骤 | 必须？ | 说明 |
|------|--------|------|
| 开代理 | **是**（国内网络） | 未开代理时采集会 `Connection refused` |
| `bash start_all.sh` | **是** | 启动 dashboard、scheduler、watchdog、日报 |
| `scheduler.py --once` | 建议 | 立刻补采；成功应出现 `Captured N snapshots` |
| 打开看板 | 按需 | dashboard 已在跑时可直接访问 |

**不需要重复**：`bash setup.sh`（除非重装依赖）

### 改动后何时只需刷新浏览器

| 改动类型 | 是否只需刷新浏览器 |
|----------|-------------------|
| `labels.yaml` 表头中文 | **是**，保存后刷新或 Rerun |
| `dashboard/`、`collector/` Python 代码 | **否**，需 `bash stop_all.sh && bash start_all.sh` |
| `config.yaml` | **否**，需重启服务 |
| 看板仍显示旧 UI（刻度、等级等） | 硬刷新 `Cmd+Shift+R`，或 Streamlit 菜单 Rerun；仍无效则重启 dashboard |

**改 `config.yaml` 或 Python 代码后**：`bash stop_all.sh && bash start_all.sh`

## 常用脚本

| 脚本 | 作用 |
|------|------|
| `setup.sh` | 一次性环境安装 |
| `start_all.sh` | 后台启动全部服务 |
| `stop_all.sh` | 停止全部后台服务 |
| `run_dashboard.sh` | 前台 Streamlit 看板 |
| `run_collector.sh` | 前台采集调度（可加 `--once`） |

## 下一步

- 日常运维命令 → [02-operations.md](02-operations.md)
- 配置说明 → [03-configuration.md](03-configuration.md)
- 出问题 → [09-troubleshooting.md](09-troubleshooting.md)
