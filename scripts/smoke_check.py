#!/usr/bin/env python3
"""One-click health check and end-to-end smoke test for mineru-ready.

Checks:
1. Local configuration & directory isolation (no ~/.mineru leak, no placeholder path).
2. Strict local privacy boundary (MINERU_MODEL_SOURCE=local, no remote server_url).
3. Python 3.12 + _lzma + Torch MPS availability.
4. MinerU CLI versions & doclib server status (read-only by default).
5. Local model verification (basic / standard).
6. End-to-end smoke parse using a self-generated minimal PDF in a temp directory.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


SMOKE_TEXT = "MinerU Ready Smoke Test 2026"


@dataclass
class CheckResult:
    name: str
    status: str  # PASS | WARN | FAIL | SKIP
    detail: str
    elapsed_sec: float = 0.0


def build_minimal_pdf(text: str = SMOKE_TEXT) -> bytes:
    """Create a valid minimal single-page PDF 1.4 containing ASCII text."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT\n/F1 18 Tf\n72 720 Td\n({escaped}) Tj\nET\n".encode("ascii")

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n"
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\n"
            b"endobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"endstream\nendobj\n"
        ),
    ]

    header = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"
    buf = bytearray(header)
    offsets: list[int] = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    buf.extend(
        (
            f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(buf)


def run_cmd(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def check_config_and_boundary(project_dir: Path) -> list[CheckResult]:
    results: list[CheckResult] = []
    config_path = Path(os.environ.get("MINERU_CONFIG", project_dir / "config" / "config.yaml"))
    mineru_home = Path(os.environ.get("MINERU_HOME", ""))
    expected_home = (project_dir / "runtime").resolve()

    if not config_path.is_file():
        results.append(
            CheckResult(
                "config",
                "FAIL",
                f"缺少配置文件 {config_path}，请先运行 ./mineru-setup",
            )
        )
    else:
        text = config_path.read_text(encoding="utf-8", errors="replace")
        if "/path/to/mineru/models" in text:
            results.append(
                CheckResult(
                    "config",
                    "FAIL",
                    f"{config_path} 仍含占位路径 /path/to/mineru/models",
                )
            )
        elif re.search(r"^\s*server_url\s*:\s*[^\s#]+", text, re.MULTILINE):
            results.append(
                CheckResult(
                    "config",
                    "FAIL",
                    f"{config_path} 中检测到非空 server_url（违反纯本地推理约束）",
                )
            )
        else:
            results.append(CheckResult("config", "PASS", str(config_path)))

    model_source = os.environ.get("MINERU_MODEL_SOURCE", "")
    remote_env = [
        k for k in ("MINERU_VLM_SERVER_URL", "MINERU_REMOTE_URL") if os.environ.get(k)
    ]
    if model_source != "local":
        results.append(
            CheckResult(
                "local_boundary",
                "FAIL",
                f"MINERU_MODEL_SOURCE={model_source!r}，预期为 'local'",
            )
        )
    elif remote_env:
        results.append(
            CheckResult(
                "local_boundary",
                "FAIL",
                f"检测到远程推理环境变量: {', '.join(remote_env)}",
            )
        )
    elif mineru_home.resolve() != expected_home:
        results.append(
            CheckResult(
                "local_boundary",
                "WARN",
                f"MINERU_HOME={mineru_home}，预期为 {expected_home}",
            )
        )
    else:
        results.append(
            CheckResult(
                "local_boundary",
                "PASS",
                "MINERU_MODEL_SOURCE=local，运行目录隔离在本项目 runtime/",
            )
        )
    return results


def check_python_and_torch(venv_dir: Path) -> CheckResult:
    t0 = time.monotonic()
    py = str(venv_dir / "bin" / "python")
    code = (
        "import json, lzma, sys, torch; "
        "print(json.dumps({"
        "'python': sys.version.split()[0], "
        "'lzma': True, "
        "'torch': torch.__version__, "
        "'mps_available': bool(torch.backends.mps.is_available())"
        "}))"
    )
    proc = run_cmd([py, "-B", "-c", code], timeout=60)
    elapsed = round(time.monotonic() - t0, 2)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip().splitlines()[-1:]
        return CheckResult(
            "python_torch",
            "FAIL",
            f"Python/lzma/torch 导入失败: {' '.join(err)}",
            elapsed,
        )
    try:
        info = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return CheckResult("python_torch", "FAIL", f"无法解析输出: {proc.stdout.strip()}", elapsed)

    mps_note = "MPS=available" if info["mps_available"] else "MPS=unavailable（沙箱下可能不可用，请在普通终端复查）"
    status = "PASS" if info["mps_available"] else "WARN"
    detail = f"Python {info['python']}, _lzma=ok, torch {info['torch']}, {mps_note}"
    return CheckResult("python_torch", status, detail, elapsed)


def check_cli_version(venv_dir: Path) -> CheckResult:
    t0 = time.monotonic()
    proc = run_cmd([str(venv_dir / "bin" / "mineru"), "version", "--json"], timeout=30)
    elapsed = round(time.monotonic() - t0, 2)
    if proc.returncode != 0:
        return CheckResult("cli_version", "FAIL", proc.stderr.strip() or proc.stdout.strip(), elapsed)
    try:
        data = json.loads(proc.stdout)
        return CheckResult(
            "cli_version",
            "PASS",
            f"mineru {data.get('mineru_version')} / python {data.get('python_version')}",
            elapsed,
        )
    except ValueError:
        return CheckResult("cli_version", "WARN", proc.stdout.strip(), elapsed)


def check_models(venv_dir: Path) -> tuple[list[CheckResult], dict[str, bool]]:
    kit = str(venv_dir / "bin" / "mineru-kit")
    ready: dict[str, bool] = {}
    results: list[CheckResult] = []
    for tier in ("basic", "standard"):
        t0 = time.monotonic()
        proc = run_cmd(
            [
                kit,
                "models",
                "verify",
                "--tier",
                tier,
                "--small-backend",
                "torch",
                "--vlm-engine",
                "llama-cpp",
            ],
            timeout=60,
        )
        elapsed = round(time.monotonic() - t0, 2)
        ok = proc.returncode == 0
        ready[tier] = ok
        if ok:
            results.append(CheckResult(f"models_{tier}", "PASS", f"{tier} 模型资产校验通过", elapsed))
        else:
            status = "WARN" if tier == "standard" and ready.get("basic") else "FAIL"
            msg = (proc.stderr or proc.stdout).strip().splitlines()
            tail = msg[-1] if msg else "模型缺失或校验失败"
            results.append(CheckResult(f"models_{tier}", status, tail, elapsed))
    return results, ready


def check_server_status(venv_dir: Path) -> CheckResult:
    t0 = time.monotonic()
    proc = run_cmd([str(venv_dir / "bin" / "mineru"), "server", "status", "--json"], timeout=20)
    elapsed = round(time.monotonic() - t0, 2)
    if proc.returncode != 0:
        return CheckResult("doclib_server", "WARN", "无法读取文档库服务状态", elapsed)
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        return CheckResult("doclib_server", "WARN", "文档库状态非 JSON 输出", elapsed)

    running = bool(data.get("running"))
    tcp_enabled = bool((data.get("tcp") or {}).get("enabled"))
    if tcp_enabled:
        return CheckResult(
            "doclib_server",
            "WARN",
            f"running={running}, 注意 tcp.enabled=true ({data.get('tcp')})",
            elapsed,
        )
    state = f"running (pid={data.get('pid')})" if running else "stopped"
    return CheckResult("doclib_server", "PASS", f"doclib={state}, tcp=disabled (Unix socket)", elapsed)


def run_smoke_parse(
    venv_dir: Path,
    tier: str,
    pdf_path: Path,
    expect_text: str | None,
    timeout: int,
) -> CheckResult:
    kit = str(venv_dir / "bin" / "mineru-kit")
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="mineru-check-") as tmpdir:
        out_md = Path(tmpdir) / f"smoke-{tier}.md"
        cmd = [kit, "parse", str(pdf_path), "-o", str(out_md), "--tier", tier]
        if tier == "flash":
            cmd.extend(["--ocr-mode", "txt"])
        proc = run_cmd(cmd, timeout=timeout)
        elapsed = round(time.monotonic() - t0, 2)
        if proc.returncode != 0:
            err_lines = (proc.stderr or proc.stdout).strip().splitlines()
            tail = " | ".join(err_lines[-3:]) if err_lines else f"exit={proc.returncode}"
            return CheckResult(f"smoke_{tier}", "FAIL", f"解析失败: {tail}", elapsed)
        if not out_md.is_file():
            return CheckResult(f"smoke_{tier}", "FAIL", "未生成输出 Markdown 文件", elapsed)
        content = out_md.read_text(encoding="utf-8", errors="replace").strip()
        if not content:
            return CheckResult(f"smoke_{tier}", "FAIL", "输出 Markdown 为空", elapsed)
        if expect_text and expect_text.lower() not in content.lower():
            return CheckResult(
                f"smoke_{tier}",
                "WARN",
                f"输出非空 ({len(content)} chars)，但未完整匹配预期文本 {expect_text!r}",
                elapsed,
            )
        return CheckResult(
            f"smoke_{tier}",
            "PASS",
            f"端到端解析成功 ({len(content)} chars)",
            elapsed,
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="mineru-check",
        description="mineru-ready 一键环境自检与端到端冒烟测试工具",
    )
    parser.add_argument(
        "--tier",
        choices=("auto", "flash", "basic", "standard", "advanced"),
        default="auto",
        help="冒烟解析档位（默认: auto，先测 flash，若 basic 模型就绪则追加测 basic）",
    )
    parser.add_argument(
        "--no-smoke",
        action="store_true",
        help="仅检查环境、本地边界与模型校验，跳过端到端 PDF 冒烟解析",
    )
    parser.add_argument(
        "--pdf",
        help="可选：使用指定 PDF 作为冒烟样本（默认动态生成 1 页最小测试 PDF，不污染 input/output）",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=300,
        help="单次冒烟解析超时秒数（默认: 300）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="以 JSON 格式输出检测结果（便于 AI Agent 或脚本消费）",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    project_dir = Path(os.environ.get("MINERU_READY_PROJECT_DIR", Path(__file__).resolve().parent.parent))
    venv_dir = Path(os.environ.get("MINERU_READY_VENV_DIR", project_dir / ".venv"))

    results: list[CheckResult] = []
    results.extend(check_config_and_boundary(project_dir))
    results.append(check_python_and_torch(venv_dir))
    results.append(check_cli_version(venv_dir))
    model_results, models_ready = check_models(venv_dir)
    results.extend(model_results)
    results.append(check_server_status(venv_dir))

    smoke_tiers: list[str] = []
    if args.no_smoke:
        results.append(CheckResult("smoke", "SKIP", "已通过 --no-smoke 跳过端到端解析"))
    else:
        if args.tier == "auto":
            smoke_tiers.append("flash")
            if models_ready.get("basic"):
                smoke_tiers.append("basic")
        else:
            smoke_tiers.append(args.tier)

        tmp_pdf_dir: Path | None = None
        try:
            if args.pdf:
                pdf_path = Path(args.pdf).expanduser().resolve()
                if not pdf_path.is_file():
                    results.append(CheckResult("smoke_input", "FAIL", f"找不到指定样本 PDF: {pdf_path}"))
                    smoke_tiers = []
                expect_text = None
            else:
                tmp_pdf_dir = Path(tempfile.mkdtemp(prefix="mineru-smoke-pdf-"))
                pdf_path = tmp_pdf_dir / "smoke_sample.pdf"
                pdf_path.write_bytes(build_minimal_pdf(SMOKE_TEXT))
                expect_text = "MinerU Ready"

            for tier in smoke_tiers:
                if tier in ("basic",) and not models_ready.get("basic"):
                    results.append(CheckResult(f"smoke_{tier}", "SKIP", "basic 模型未就绪，跳过"))
                    continue
                if tier in ("standard", "advanced") and not models_ready.get("standard"):
                    results.append(CheckResult(f"smoke_{tier}", "SKIP", "standard 模型未就绪，跳过"))
                    continue
                results.append(run_smoke_parse(venv_dir, tier, pdf_path, expect_text, args.timeout))
        finally:
            if tmp_pdf_dir and tmp_pdf_dir.exists():
                shutil.rmtree(tmp_pdf_dir, ignore_errors=True)

    failed = [r for r in results if r.status == "FAIL"]
    warned = [r for r in results if r.status == "WARN"]
    overall = "FAIL" if failed else ("WARN" if warned else "PASS")

    summary: dict[str, Any] = {
        "overall": overall,
        "project_dir": str(project_dir),
        "venv_dir": str(venv_dir),
        "models_ready": models_ready,
        "offline_verified": False,
        "offline_note": "断网离线验证未自动执行；请由用户在断开网络后对新文档复跑 ./mineru-check 验证。",
        "checks": [asdict(r) for r in results],
    }

    if args.as_json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"=== mineru-ready 一键检测报告 ({overall}) ===")
        print(f"项目目录: {project_dir}")
        print(f"活动环境: {venv_dir}")
        print()
        for r in results:
            timing = f" ({r.elapsed_sec:.2f}s)" if r.elapsed_sec > 0 else ""
            print(f"  [{r.status:4s}] {r.name:16s} {r.detail}{timing}")
        print()
        print("说明:")
        print("  - 软件安装、模型校验、样本解析结果已分项列出。")
        if args.tier == "auto" and models_ready.get("standard") and not args.no_smoke:
            print("  - auto 模式默认跳过耗时较长的 VLM 推理；如需验收 VLM，请运行: ./mineru-check --tier standard")
        print(f"  - {summary['offline_note']}")

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
