# mineru-ready 仓库协作与安全约束

先完整阅读 [README.md](README.md)。本仓库（`mineru-ready`）用于 **macOS Apple Silicon** 上 MinerU 4.x 的纯本地开箱部署、测试、灰度升级、服务管理与批量 PDF 转 Markdown。

## 1. 仓库结构与标准入口

- 公共库与入口脚本位于 `bin/`，根目录保留同名相对软链接：
  - `./mineru-setup`：一键部署（支持 `--dry-run` 预检、`--skip-download` 配合 `scp` 迁移）
  - `./mineru-check`：一键健康检查与端到端冒烟测试（支持 `--no-smoke`、`--tier`、`--json`）
  - `./mineru-upgrade`：灰度候选环境升级与 `--rollback` 回滚（基于 `.mineru-venv` 指针）
  - `./mineru-service` / `./mineru-start` / `./mineru-stop`：本地服务启停与状态管理（默认仅管理本地 Unix Socket 的 `doclib` 服务）
  - `./mineru` / `./mineru-kit` / `./mineru-batch`：文档库 CLI、单文件解析/模型管理、本地批量转换
- 核心 Python 脚本位于 `scripts/`（`smoke_check.py`、`batch_pdf_to_md.py`）。
- 动态环境变量位于 `env.sh`（须同时兼容 `bash` 与 `zsh`）；配置模板为 `config/config.yaml.example`，本机实际配置 `config/config.yaml` 由 `.gitignore` 忽略。
- 所有脚本应通过 `bin/_mineru-common.sh` 解析项目真实根目录、活动虚拟环境路径（`.venv` 或 `.mineru-venv` 指针）与本地推理边界。

## 2. 部署与变更前置规则

- 在新机器或当前环境执行安装、下载模型、升级、启停服务或修改持久配置前，先做只读检查（如 `./mineru-setup --dry-run`、`./mineru-upgrade --dry-run`、`./mineru-check --no-smoke`），给出明确范围与影响，获用户确认后再执行。
- 仅使用本项目目录内的隔离虚拟环境（Python 3.12 且具备 `_lzma` 模块）和 `uv`，禁止使用全局 `pip`、`sudo pip` 或云端 `mineru-open-api`。
- Basic 与 Standard 档位选择需结合芯片、统一内存（建议 >= 16 GB）、磁盘空间和用户需求；下载模型前说明磁盘与缓存占用。
- 新终端或任意包装脚本必须通过 `env.sh` 将配置、模型、缓存与运行数据严格收敛到本项目目录内，禁止误用 `~/.mineru`。

## 3. 纯本地推理与安全边界

- 严禁上传文档、严禁使用 `--remote`（`bin/mineru` 已拦截），严禁配置远程 VLM/LLM `server_url`；本地推理失败时报告具体原因并讨论本地修复方案。
- 不擅自开放网络端口或监听非回环地址（`api` / `webui` 默认仅允许 `127.0.0.1`，除非用户显式授权）；不擅自配置开机自启。
- 不擅自安装或替换全局 Agent Skill、写入全局偏好。接入官方本地 `skills/mineru/SKILL.md` 前须先审阅内容与版本要求，避免混用旧版远程 API Skill。
- 修改任何文件前先检查已有内容并保留用户更改。禁止输出 API Key、Token、密码或完整环境变量列表。

## 4. 升级、数据保护与验收规范

- 保护 `input/`、`output/`、`runtime/` 与 `models/`，未经用户明确授权不得删除数据或旧环境。
- **虚拟环境创建后严禁移动或重命名**。升级必须通过 `./mineru-upgrade` 在固定新路径（`.venv-next-*`）创建候选环境并验收，通过后再更新 `.mineru-venv` 指针，旧环境保留至用户确认可清理。
- 修改脚本或配置后，需执行对应验证；向用户汇报状态时必须明确区分**软件安装、模型就绪、样本解析、服务启停、断网验证**并提供实际证据，未执行的检查须如实标注。
- Git 提交前确保 `.venv/`、`.venv-next*`、`.mineru-venv*`、`models/`、`runtime/`、`cache/`、`input/`、`output/`、`logs/`、`test/`、`config/config.yaml` 与 `__pycache__/` 均被忽略，不提交敏感信息或本机硬编码路径。
