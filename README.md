# MinerU Ready

**One Command. Fully Configured. Ready to Run.**

An out-of-the-box toolkit for downloading, installing, configuring, testing, and running [MinerU 4.x](https://github.com/opendatalab/MinerU) with minimal effort on **macOS Apple Silicon**.

一键下载、一键部署、一键测试、一键运行，让 MinerU 真正开箱即用。

**English** | [简体中文](README_zh.md)

---

Designed around the local-first, structured-JSON contract of the official MinerU Agent Skill ([`opendatalab/MinerU/skills/mineru/SKILL.md`](https://github.com/opendatalab/MinerU/blob/master/skills/mineru/SKILL.md)), **MinerU Ready** keeps Python environments, model weights, caches, configs, and runtime data strictly inside the project directory—with **100% local inference** (`--remote` is blocked by default, no document uploads, no remote VLM/LLM endpoints).

## Command Overview

| Task | Command | Description |
| --- | --- | --- |
| **Setup** | `./mineru-setup` | Pre-flight hardware check, generate `config/config.yaml`, create isolated `.venv`, download & verify models (supports `--skip-download` for `scp` migrations) |
| **Test / Verify** | `./mineru-check` | Verify config, local-only boundary, Python `_lzma`/MPS, model weights, and run an end-to-end smoke parse on a self-generated PDF (supports `--json`) |
| **Start Services** | `./mineru-start [doclib\|api\|webui]` | Starts the local `doclib` daemon by default (Unix socket only, no TCP port); explicit `api` / `webui` binds to `127.0.0.1` only |
| **Stop Services** | `./mineru-stop [all\|doclib\|api\|webui]` | Gracefully stops all project-managed local services |
| **Service Control** | `./mineru-service status [--json]` / `logs` / `restart` | Inspect status, PIDs, sockets/URLs, and logs across `doclib`, `api`, and `webui` |
| **Upgrade / Rollback** | `./mineru-upgrade` / `--rollback` | Safe side-by-side upgrade in a new `.venv-next-*` directory with backup, verification, pointer switch, and instant rollback |
| **Single-File Parse** | `./mineru-kit parse ...` | Convert PDF / Office / scanned documents directly to Markdown, JSON, or ZIP |
| **Batch Convert** | `./mineru-batch ...` | Recursive directory or CSV manifest batch PDF-to-Markdown with resume, chunked memory reclamation, macOS memory guard, and failed-file retry |
| **Agent Doc Library** | `./mineru parse\|read\|search\|show ... --json` | Official `SKILL.md`-compatible local document library CLI |

## Requirements

- **Hardware**: Apple Silicon (M1 / M2 / M3 / M4 / Studio), **16 GB+ unified memory recommended** (`basic` runs without VLM; `standard` / `advanced` loads local GGUF VLM weights, ~2.0 GB total model disk footprint).
- **Software**: macOS and [`uv`](https://docs.astral.sh/uv/) (if the system Python 3.12 lacks `_lzma`, `./mineru-setup` automatically falls back to a `uv`-managed standalone Python 3.12).

## Quick Start

### Option A: Fresh Machine (One-Command Setup & Test)

```bash
# 1. Clone the repository
git clone https://github.com/linguiben/mineru-ready.git mineru-ready
cd mineru-ready

# 2. (Optional) Read-only pre-flight check
./mineru-setup --dry-run

# 3. Install dependencies, generate local config, download & verify models
./mineru-setup --tier standard --source modelscope
# Use --source huggingface if preferred, or --tier basic to skip VLM weights

# 4. Run one-command health check & end-to-end smoke test
./mineru-check
# Verify VLM (standard tier) or emit JSON for AI agents:
./mineru-check --tier standard
./mineru-check --json
```

### Option B: Migrate to Another Mac (e.g., Mac Studio via Git + SCP)

Skip re-downloading model weights by copying `models/` over `scp` and rebuilding `.venv` locally:

```bash
# 1. Clone on the target machine
git clone https://github.com/linguiben/mineru-ready.git mineru-ready
cd mineru-ready

# 2. Copy model weight directories from the source machine (do NOT copy .venv/ or runtime/)
# Example on source machine:
# scp -r models/MinerU-4_models_torch models/MinerU2.5-Pro-2605-1.2B-GGUF user@mac-studio:/path/to/mineru-ready/models/

# 3. Rebuild isolated .venv and verify local weights without downloading
./mineru-setup --tier standard --skip-download

# 4. Verify end-to-end
./mineru-check --tier standard
```

## Start, Stop & Manage Local Services

Following the official `SKILL.md` architecture, the document library CLI (`./mineru parse` / `read` / `search`) talks to a local background server (`doclib`) over a Unix domain socket:

```bash
# Start local document library daemon (Unix socket at runtime/doclib.sock, no TCP port opened)
./mineru-start

# Check all service statuses (human-readable or JSON)
./mineru-service status
./mineru-service status --json

# Optional: start local WebUI (127.0.0.1:7860) or local API server (127.0.0.1:8000)
./mineru-start webui
./mineru-start api

# Tail service logs
./mineru-service logs doclib -n 50
./mineru-service logs webui -n 50

# Gracefully stop all project-managed services
./mineru-stop
```

> **Security note**: `api` and `webui` only allow loopback binds (`127.0.0.1` / `localhost` / `::1`) by default. Binding to another interface requires explicitly passing both `--host <addr>` and `--allow-non-local-bind`.

## Safe Side-by-Side Upgrade & Rollback

`./mineru-upgrade` never mutates, moves, or renames an existing virtual environment:

```bash
# 1. Preview upgrade plan
./mineru-upgrade --dry-run

# 2. Stop services -> backup config & lockfile -> build .venv-next-* -> verify -> switch pointer
./mineru-upgrade --spec "mineru>=4.0,<5" --smoke

# 3. Instantly roll back to the previous environment if needed
./mineru-upgrade --rollback
```

Previous environments remain untouched on disk until you decide to remove them manually.

## Daily Parsing & Batch Conversion

### 1. Single-File Parsing (`./mineru-kit`)

```bash
# Standard: small models + local GGUF VLM (recommended for complex layouts & financial reports)
./mineru-kit parse "input/report.pdf" -o "output/report-standard.md" --tier standard

# Basic: OCR, tables, and formulas without VLM
./mineru-kit parse "input/scan.pdf" -o "output/scan-basic.md" --tier basic

# Advanced: reuses Standard weights with deeper inference
./mineru-kit parse "input/report.pdf" -o "output/report-advanced.md" --tier advanced

# Flash: text-layer extraction without ML inference (digital PDFs / native Office files)
./mineru-kit parse "input/text.pdf" -o "output/text.md" --tier flash --ocr-mode txt
```

### 2. Batch PDF-to-Markdown (`./mineru-batch`)

```bash
# Dry-run scan and output path mapping (no model loading, no file writes)
./mineru-batch -i "/path/to/pdfs" -o "/path/to/md_out" --tier standard --dry-run

# Run batch job (resume, caffeinate, chunked worker restart, macOS memory guard enabled by default)
./mineru-batch -i "/path/to/pdfs" -o "/path/to/md_out" --tier standard

# Process from a CSV manifest
./mineru-batch --csv "manifest.csv" -o "/path/to/md_out" --tier standard

# Retry previously failed files
./mineru-batch --retry-failed "logs/batch/run-YYYYMMDD-HHMMSS-failed.txt" -o "/path/to/md_out" --tier standard
```

### 3. Using with the Official Agent Skill

Point AI coding agents (Claude Code, Codex, OpenClaw, etc.) to this repository's `./mineru` wrapper so all state stays isolated inside this workspace:

```bash
./mineru-start
./mineru parse "input/report.pdf" --json
./mineru read "doc:<short_id>/tier:standard/page:1" --json
./mineru search "keyword" --json
```

## Project Layout

```text
mineru-ready/
├── README.md                    # English documentation
├── README_zh.md                 # Chinese documentation
├── LICENSE                      # MIT License
├── AGENTS.md                    # Agent collaboration & local-only safety rules
├── env.sh                       # Dynamic project-scoped environment variables (bash/zsh)
├── requirements.lock.txt        # Verified Python dependency lockfile
├── config/
│   ├── config.yaml.example      # Config template (tracked)
│   └── config.yaml              # Machine-local config (gitignored, generated by ./mineru-setup)
├── bin/
│   ├── _mineru-common.sh        # Shared path resolver, active venv pointer & privacy guards
│   ├── mineru-setup             # One-command setup
│   ├── mineru-check             # One-command health check & smoke test
│   ├── mineru-upgrade           # Side-by-side upgrade & rollback
│   ├── mineru-service           # Service controller (start/stop/restart/status/logs)
│   ├── mineru-start             # Quick start shortcut
│   ├── mineru-stop              # Quick stop shortcut
│   ├── mineru                   # Document library CLI (blocks --remote)
│   ├── mineru-kit               # Single-file parse / models / WebUI / API CLI
│   └── mineru-batch             # Local batch PDF-to-Markdown wrapper
├── scripts/
│   ├── smoke_check.py           # Health check & minimal PDF smoke test runner
│   └── batch_pdf_to_md.py       # Batch converter implementation
└── [Local & gitignored] .venv/ .venv-next*/ .mineru-venv models/ runtime/ cache/ input/ output/ logs/
```

## Privacy & Offline Guarantees

- `MINERU_MODEL_SOURCE=local` is enforced across all entrypoints; `--remote` is actively blocked in `./mineru`, and any non-empty remote `server_url` causes an immediate error.
- Network access is only used when explicitly downloading packages or models (`./mineru-setup` / `./mineru-upgrade`).
- To strictly verify offline operation, disconnect your network and run `./mineru-check --pdf <new.pdf>` against an unseen document.

## License

Released under the [MIT License](LICENSE). Upstream MinerU and model weights are governed by their respective licenses in [opendatalab/MinerU](https://github.com/opendatalab/MinerU).
