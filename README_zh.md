# MinerU Ready

**One Command. Fully Configured. Ready to Run.**

一键下载、一键部署、一键测试、一键运行，让 MinerU 真正开箱即用。

[English](README.md) | **简体中文**

---

面向 **macOS Apple Silicon** 的 [MinerU 4.x](https://github.com/opendatalab/MinerU) 本地化开箱即用工具集，提供**一键部署、一键测试、一键运行/停止、一键灰度升级**与大规模批量 PDF 转 Markdown 能力。

本项目参考官方 Agent Skill（[`opendatalab/MinerU/skills/mineru/SKILL.md`](https://github.com/opendatalab/MinerU/blob/master/skills/mineru/SKILL.md)）的本地优先与结构化 JSON 契约，全程坚持**纯本地推理**（自动拦截 `--remote`，不上传文档，不配置远程 VLM/LLM 或云端 `mineru-open-api`）。

## 命令一览

| 场景 | 命令 | 说明 |
| --- | --- | --- |
| **一键部署** | `./mineru-setup` | 环境预检、生成 `config/config.yaml`、创建 `.venv`、下载并校验模型（支持 `--skip-download` 配合 `scp` 迁移） |
| **一键测试** | `./mineru-check` | 校验配置、纯本地边界、Python `_lzma`/MPS、模型资产，并自动生成最小测试 PDF 完成端到端冒烟解析（支持 `--json`） |
| **一键启动** | `./mineru-start [doclib\|api\|webui]` | 默认启动本地 `doclib` 文档库后台服务（Unix Socket，不开放 TCP 端口）；显式指定 `api` 或 `webui` 时默认仅绑定 `127.0.0.1` |
| **一键停止** | `./mineru-stop [all\|doclib\|api\|webui]` | 默认优雅停止本项目全部运行中的本地服务 |
| **服务管理** | `./mineru-service status [--json]` / `logs` / `restart` | 一站式查看所有本地服务状态、PID、绑定地址与日志 |
| **一键升级** | `./mineru-upgrade` / `--rollback` | 停服务、备份配置、在固定新路径 `.venv-next-*` 灰度构建并验收，通过后切换指针，支持一键回滚且不破坏旧环境 |
| **单文件解析** | `./mineru-kit parse ...` | 直接输出 Markdown / JSON / ZIP |
| **批量转换** | `./mineru-batch ...` | 目录递归 / CSV 清单 / 断点续跑 / 分批重启回收内存 / 内存阈值保护 / 失败重试 |
| **Agent 文档库** | `./mineru parse\|read\|search\|show ... --json` | 与官方 `SKILL.md` 契约一致的文档库读写与定位器检索 |

## 环境要求

- **硬件**：Apple Silicon（M1/M2/M3/M4/Studio），建议 **16 GB 及以上统一内存**（Basic 可不用 VLM；Standard / Advanced 需加载 VLM 权重，模型总计约 2.0 GB）。
- **软件**：macOS、[`uv`](https://docs.astral.sh/uv/)（缺少带 `_lzma` 的系统 Python 3.12 时，`./mineru-setup` 会自动切换到 `uv` 托管的独立 Python 3.12）。

## 快速开始

### 方式 A：全新机器一键部署与测试

```bash
# 1. 克隆仓库
git clone https://github.com/linguiben/mineru-ready.git mineru-ready
cd mineru-ready

# 2. （可选）先只读预检
./mineru-setup --dry-run

# 3. 一键部署软件、生成本机配置并下载校验模型（Basic 或 Standard）
./mineru-setup --tier standard --source modelscope

# 4. 一键测试（环境 + 本地边界 + 模型校验 + 端到端冒烟解析）
./mineru-check
# 如需额外验证 VLM（Standard 档位）或输出 JSON 供 Agent 消费：
./mineru-check --tier standard
./mineru-check --json
```

### 方式 B：迁移到 Mac Studio 等新机器（Git + SCP 复制模型权重）

```bash
# 1. 新机器克隆仓库
git clone https://github.com/linguiben/mineru-ready.git mineru-ready
cd mineru-ready

# 2. 从旧机器 scp 复制模型权重目录到新机器的 models/ 下
# （无需复制 .venv/、runtime/、cache/ 或 .DS_Store）
# 示例（在旧机器执行）：
# scp -r models/MinerU-4_models_torch models/MinerU2.5-Pro-2605-1.2B-GGUF user@mac-studio:/path/to/mineru-ready/models/

# 3. 新机器原地重建隔离环境并校验已有权重（跳过模型下载）
./mineru-setup --tier standard --skip-download

# 4. 一键验收
./mineru-check --tier standard
```

## 一键运行、停止与服务管理

参考官方 `SKILL.md`，MinerU 4.x 的文档库模式（`./mineru parse` / `read` / `search`）依赖本地后台守护进程 `mineru server`：

```bash
# 启动文档库服务（默认 doclib，走项目内 runtime/doclib.sock，不开放任何网络端口）
./mineru-start

# 查看全部服务状态（人类可读 / JSON）
./mineru-service status
./mineru-service status --json

# 可选：显式启动本机 WebUI（默认 127.0.0.1:7860）或本地 API 服务（默认 127.0.0.1:8000）
./mineru-start webui
./mineru-start api

# 查看服务日志
./mineru-service logs doclib -n 50
./mineru-service logs webui -n 50

# 一键优雅停止本项目全部服务
./mineru-stop
```

> 安全限制：`api` 与 `webui` 默认仅允许绑定本机回环地址（`127.0.0.1` / `localhost` / `::1`）；如需在受信任局域网监听其他地址，必须显式同时传入 `--host <addr> --allow-non-local-bind`。

## 一键升级与回滚

`./mineru-upgrade` 采用**灰度候选环境机制**，绝不直接覆盖、移动或重命名现有 `.venv`：

```bash
# 1. 先预演升级计划
./mineru-upgrade --dry-run

# 2. 执行灰度升级（自动停服务 -> 备份配置/锁文件 -> 创建 .venv-next-* -> 安装验收 -> 切换活动指针）
./mineru-upgrade --spec "mineru>=4.0,<5" --smoke

# 3. 如需回滚到上一个环境（瞬时切回指针，旧环境完好保留）
./mineru-upgrade --rollback
```

升级完成后旧虚拟环境仍留在本地，确认新环境长期稳定后再由用户手动清理。

## 日常解析与批量转换

### 1. 单文件解析（`./mineru-kit`）

```bash
# Standard：小模型 + VLM，适合复杂版面、年报与公告
./mineru-kit parse "input/report.pdf" -o "output/report-standard.md" --tier standard

# Basic：OCR、表格与公式，不使用 VLM
./mineru-kit parse "input/scan.pdf" -o "output/scan-basic.md" --tier basic

# Advanced：复用 Standard 模型，投入更多推理计算
./mineru-kit parse "input/report.pdf" -o "output/report-advanced.md" --tier advanced

# Flash：仅抽取文本层（无推理模型，适合纯文本 PDF 或原生 Office）
./mineru-kit parse "input/text.pdf" -o "output/text.md" --tier flash --ocr-mode txt
```

### 2. 批量 PDF 转 Markdown（`./mineru-batch`）

```bash
# 预演扫描统计与路径映射（不加载模型、不写文件）
./mineru-batch -i "/path/to/pdfs" -o "/path/to/md_out" --tier standard --dry-run

# 正式运行（默认启用防休眠、断点续跑、分批重启回收内存与 macOS 内存阈值保护）
./mineru-batch -i "/path/to/pdfs" -o "/path/to/md_out" --tier standard

# 使用 CSV 清单批量处理
./mineru-batch --csv "manifest.csv" -o "/path/to/md_out" --tier standard

# 重试历史失败清单
./mineru-batch --retry-failed "logs/batch/run-YYYYMMDD-HHMMSS-failed.txt" -o "/path/to/md_out" --tier standard
```

### 3. 配合官方 Agent Skill 使用

如需让 AI Agent（Claude Code / Codex / OpenClaw 等）按官方 [`skills/mineru/SKILL.md`](https://github.com/opendatalab/MinerU/blob/master/skills/mineru/SKILL.md) 方式读写长文档，先审阅官方 `SKILL.md` 的版本要求，并指向本项目的 `./mineru` 包装入口（避免误用系统全局环境或 `~/.mineru`）：

```bash
# 启动本地文档库守护进程
./mineru-start

# 按官方 SKILL.md 契约使用 JSON 与定位器按需分页读取
./mineru parse "input/report.pdf" --json
./mineru read "doc:<short_id>/tier:standard/page:1" --json
./mineru search "关键词" --json
```

## 目录结构

```text
mineru-ready/
├── README.md                    # 英文说明文档
├── README_zh.md                 # 中文说明文档
├── LICENSE                      # MIT 开源协议
├── AGENTS.md                    # AI 助手协作与本地推理安全约束
├── env.sh                       # 动态定位项目根目录的环境变量脚本（兼容 bash/zsh）
├── requirements.lock.txt        # 已验证的精确 Python 依赖清单
├── config/
│   ├── config.yaml.example      # 配置模板（Git 跟踪）
│   └── config.yaml              # 本机实际配置（Git 忽略，由 ./mineru-setup 自动生成）
├── bin/
│   ├── _mineru-common.sh        # 公共路径解析、活动环境指针与本地边界校验库
│   ├── mineru-setup             # 一键部署
│   ├── mineru-check             # 一键测试
│   ├── mineru-upgrade           # 一键灰度升级 / 回滚
│   ├── mineru-service           # 服务控制器（start/stop/restart/status/logs）
│   ├── mineru-start             # 一键启动快捷入口
│   ├── mineru-stop              # 一键停止快捷入口
│   ├── mineru                   # 文档库 CLI（自动拦截 --remote）
│   ├── mineru-kit               # 单文件解析 / 模型管理 / WebUI / API CLI
│   └── mineru-batch             # 本地批量 PDF 转 Markdown 入口
├── scripts/
│   ├── smoke_check.py           # 一键自检与端到端冒烟解析实现
│   └── batch_pdf_to_md.py       # 批量转换核心实现
└── [本地生成，Git 忽略] .venv/ .venv-next*/ .mineru-venv models/ runtime/ cache/ input/ output/ logs/
```

## 隐私与离线边界

- 固定 `MINERU_MODEL_SOURCE=local`，`./mineru` 自动拦截 `--remote`，所有解析入口在执行前校验未配置远程 `server_url` 或远程推理环境变量。
- `models download` 与 `mineru-upgrade` 默认需要联网拉取包/权重；离线机器可通过 `scp` 同步 `models/` 并使用 `./mineru-setup --skip-download`。
- 如需严格验证完全离线可用，请在断开网络后对未解析过的新文档运行 `./mineru-check --pdf <new.pdf>`。

## 开源协议

本项目基于 [MIT License](LICENSE) 开源。上游 MinerU 及其模型权重请遵循 [opendatalab/MinerU](https://github.com/opendatalab/MinerU) 各自的许可协议。
