#!/usr/bin/env python3
"""Local MinerU batch PDF-to-Markdown converter for macOS Apple Silicon.

Features:
- Strictly local inference (validates MINERU_MODEL_SOURCE=local and no remote VLM URL).
- Recursive PDF discovery OR explicit CSV manifest input with stock-code subdirectory output layout.
- Resume/skip already-generated non-empty outputs + atomic temp-file writes.
- Two-level fault tolerance: per-file Python exception handling and subprocess
  crash/timeout isolation so one corrupted PDF never aborts a large batch.
- Chunked single-worker execution (concurrency=1) with file-count and page-count
  budgets so the OS periodically reclaims Torch/MPS/Metal/llama.cpp memory.
"""

from __future__ import annotations

import argparse
import csv
import gc
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_DIR = PROJECT_ROOT / "logs" / "batch"

SUPPORTED_TIERS = ("flash", "basic", "standard", "advanced")
SUPPORTED_OCR_MODES = ("auto", "txt", "ocr")
SUPPORTED_FORMATS = ("markdown", "middle_json", "zip")
FORMAT_SUFFIX = {
    "markdown": ".md",
    "middle_json": ".json",
    "zip": ".zip",
}

STOCK_CODE_RE = re.compile(r"^(?:\d{4,6}|[A-Za-z0-9]{1,8}\.(?:HK|SH|SZ|US))$")
YEAR_DIR_RE = re.compile(r"^(?:19|20)\d{2}$")
FREE_MEM_PCT_RE = re.compile(r"System-wide memory free percentage:\s*(\d+)%")
MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
HTML_IMG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
MULTI_BLANK_LINES_RE = re.compile(r"\n{3,}")
CSV_PATH_HEADER_CANDIDATES = frozenset(
    {
        "pdf",
        "pdf_path",
        "pdf_file",
        "pdf_filename",
        "path",
        "file",
        "filepath",
        "file_path",
        "filename",
        "file_name",
        "source",
        "src",
        "文件路径",
        "文件名",
        "pdf路径",
    }
)


@dataclass
class TaskItem:
    src: str
    dst: str
    stock: str
    size_bytes: int


@dataclass
class MissingEntry:
    src: str
    dst: str
    stock: str
    reason: str


@dataclass
class CsvLoadResult:
    tasks: list[TaskItem]
    missing: list[MissingEntry]
    duplicates_skipped: int
    column_index: int
    header_skipped: bool


def looks_like_stock_code(name: str) -> bool:
    if YEAR_DIR_RE.match(name):
        return False
    return bool(STOCK_CODE_RE.match(name))


def read_memory_free_pct() -> int | None:
    """Query macOS memory_pressure -Q without requiring elevated privileges."""
    try:
        proc = subprocess.run(
            ["memory_pressure", "-Q"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    match = FREE_MEM_PCT_RE.search(proc.stdout)
    return int(match.group(1)) if match else None


def check_local_env(require_strict: bool = True) -> list[str]:
    """Ensure MinerU environment points to this project and stays strictly local."""
    errors: list[str] = []
    source = os.environ.get("MINERU_MODEL_SOURCE", "")
    mineru_home = os.environ.get("MINERU_HOME", "")
    mineru_config = os.environ.get("MINERU_CONFIG", "")
    if source != "local":
        errors.append("MINERU_MODEL_SOURCE 未设为 'local'（请通过 ./mineru-batch 运行或先 source env.sh）。")
    if not mineru_home:
        errors.append("MINERU_HOME 未设置，避免误用 ~/.mineru。")
    if not mineru_config or not Path(mineru_config).is_file():
        errors.append("MINERU_CONFIG 未指向有效配置文件。")
    if require_strict and errors:
        return errors
    return errors


def parse_stock_filter(raw: str | None) -> set[str] | None:
    if not raw:
        return None
    items = {part.strip() for part in raw.split(",") if part.strip()}
    return items or None


def is_hidden_or_appledouble(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part.startswith("."):
            return True
    return False


def discover_tasks(
    input_dir: Path,
    output_dir: Path,
    *,
    out_format: Literal["markdown", "middle_json", "zip"],
    stock_code: str | None = None,
    stocks_filter: set[str] | None = None,
    auto_stock_subdir: bool = True,
    flat_stock: bool = False,
) -> list[TaskItem]:
    if not input_dir.exists() or not input_dir.is_dir():
        raise FileNotFoundError(f"源目录不存在或不是目录：{input_dir}")

    input_root = input_dir.resolve()
    output_root = output_dir.expanduser().resolve()
    out_ext = FORMAT_SUFFIX[out_format]

    # Determine whether input_root itself represents a single stock directory.
    explicit_stock = stock_code.strip() if stock_code else None
    single_stock_name: str | None = None
    if explicit_stock:
        single_stock_name = explicit_stock
    elif auto_stock_subdir and looks_like_stock_code(input_root.name):
        single_stock_name = input_root.name

    pdf_paths: list[Path] = []
    for root, dirs, files in os.walk(input_root):
        # Skip hidden directories in-place and keep deterministic traversal order.
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for fname in sorted(files):
            if fname.startswith("."):
                continue
            if not fname.lower().endswith(".pdf"):
                continue
            pdf_paths.append(Path(root) / fname)

    tasks: list[TaskItem] = []
    seen_destinations: dict[Path, Path] = {}

    for pdf_path in pdf_paths:
        rel = pdf_path.relative_to(input_root)
        if is_hidden_or_appledouble(rel):
            continue

        if single_stock_name:
            stock = single_stock_name
            if output_root.name == stock:
                base_out = output_root
            else:
                base_out = output_root / stock
            if flat_stock:
                dest = base_out / f"{pdf_path.stem}{out_ext}"
            else:
                dest = base_out / rel.with_suffix(out_ext)
        else:
            if len(rel.parts) > 1:
                stock = rel.parts[0]
                inner_rel = Path(*rel.parts[1:])
                base_out = output_root / stock
                if flat_stock:
                    dest = base_out / f"{pdf_path.stem}{out_ext}"
                else:
                    dest = base_out / inner_rel.with_suffix(out_ext)
            else:
                stock = input_root.name
                dest = output_root / f"{pdf_path.stem}{out_ext}"

        if stocks_filter is not None and stock not in stocks_filter:
            continue

        dest_resolved = dest.resolve()
        if dest_resolved == pdf_path.resolve():
            raise ValueError(f"输出路径与源文件相同：{pdf_path}")
        if dest_resolved in seen_destinations:
            raise ValueError(
                f"输出文件名冲突：{seen_destinations[dest_resolved]} 与 {pdf_path} 均映射到 {dest_resolved}。"
                "请避免使用 --flat-stock 或检查源目录重名文件。"
            )
        seen_destinations[dest_resolved] = pdf_path

        try:
            size_bytes = pdf_path.stat().st_size
        except OSError:
            size_bytes = 0

        tasks.append(
            TaskItem(
                src=str(pdf_path),
                dst=str(dest),
                stock=stock,
                size_bytes=size_bytes,
            )
        )

    return tasks


def _resolve_csv_pdf_path(raw_entry: str, csv_dir: Path, base_dir: Path | None) -> Path:
    candidate = Path(raw_entry).expanduser()
    if candidate.is_absolute():
        return candidate
    if base_dir is not None:
        return base_dir / candidate
    rel_to_csv = csv_dir / candidate
    if rel_to_csv.exists():
        return rel_to_csv
    rel_to_cwd = Path.cwd() / candidate
    if rel_to_cwd.exists():
        return rel_to_cwd
    return rel_to_csv


def _map_csv_pdf_to_dest(
    pdf_path: Path,
    output_root: Path,
    out_ext: str,
    *,
    base_root: Path | None,
    explicit_stock: str | None,
    auto_stock_subdir: bool,
    flat_stock: bool,
) -> tuple[str, Path]:
    if explicit_stock:
        stock = explicit_stock
        base_out = output_root if output_root.name == stock else (output_root / stock)
        if base_root is not None and not flat_stock:
            try:
                rel = pdf_path.relative_to(base_root)
                return stock, base_out / rel.with_suffix(out_ext)
            except ValueError:
                pass
        return stock, base_out / f"{pdf_path.stem}{out_ext}"

    if base_root is not None:
        try:
            rel = pdf_path.relative_to(base_root)
            if auto_stock_subdir and looks_like_stock_code(base_root.name):
                stock = base_root.name
                base_out = output_root if output_root.name == stock else (output_root / stock)
                dest = (base_out / f"{pdf_path.stem}{out_ext}") if flat_stock else (base_out / rel.with_suffix(out_ext))
                return stock, dest
            if len(rel.parts) > 1:
                stock = rel.parts[0]
                inner_rel = Path(*rel.parts[1:])
                base_out = output_root / stock
                dest = (base_out / f"{pdf_path.stem}{out_ext}") if flat_stock else (base_out / inner_rel.with_suffix(out_ext))
                return stock, dest
            return base_root.name, output_root / f"{pdf_path.stem}{out_ext}"
        except ValueError:
            pass

    if auto_stock_subdir:
        parts = pdf_path.parts
        # Walk parent directories from innermost to outermost to find a stock-code folder (e.g. .../00001/foo.pdf).
        for idx in range(len(parts) - 2, -1, -1):
            part = parts[idx]
            if looks_like_stock_code(part):
                stock = part
                inner_rel = Path(*parts[idx + 1 :])
                base_out = output_root if output_root.name == stock else (output_root / stock)
                dest = (base_out / f"{pdf_path.stem}{out_ext}") if flat_stock else (base_out / inner_rel.with_suffix(out_ext))
                return stock, dest

    stock = pdf_path.parent.name or "root"
    return stock, output_root / f"{pdf_path.stem}{out_ext}"


def load_csv_tasks(
    csv_path: Path,
    output_dir: Path,
    *,
    out_format: Literal["markdown", "middle_json", "zip"],
    base_dir: Path | None = None,
    csv_column: str | None = None,
    stock_code: str | None = None,
    stocks_filter: set[str] | None = None,
    auto_stock_subdir: bool = True,
    flat_stock: bool = False,
) -> CsvLoadResult:
    if not csv_path.exists() or not csv_path.is_file():
        raise FileNotFoundError(f"CSV 清单文件不存在或不是文件：{csv_path}")

    csv_resolved = csv_path.resolve()
    csv_dir = csv_resolved.parent
    output_root = output_dir.expanduser().resolve()
    base_root = base_dir.expanduser().resolve() if base_dir is not None else None
    out_ext = FORMAT_SUFFIX[out_format]
    explicit_stock = stock_code.strip() if stock_code else None

    rows: list[list[str]] = []
    with csv_resolved.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            if row[0].lstrip().startswith("#"):
                continue
            rows.append(row)

    if not rows:
        return CsvLoadResult(tasks=[], missing=[], duplicates_skipped=0, column_index=0, header_skipped=False)

    col_idx = 0
    header_skipped = False
    first_row = rows[0]

    if csv_column is not None and csv_column.strip() != "":
        spec = csv_column.strip()
        if spec.isdigit():
            col_idx = int(spec)
            if col_idx < len(first_row) and first_row[col_idx].strip().lower() in CSV_PATH_HEADER_CANDIDATES:
                header_skipped = True
        else:
            lowered = [cell.strip().lower() for cell in first_row]
            target = spec.lower()
            if target not in lowered:
                raise ValueError(f"CSV 首行中未找到列名 '{spec}'；可用列名：{first_row}")
            col_idx = lowered.index(target)
            header_skipped = True
    else:
        pdf_cols_row0 = [i for i, cell in enumerate(first_row) if cell.strip().lower().endswith(".pdf")]
        if pdf_cols_row0:
            col_idx = pdf_cols_row0[0]
            header_skipped = False
        else:
            header_cols = [i for i, cell in enumerate(first_row) if cell.strip().lower() in CSV_PATH_HEADER_CANDIDATES]
            if header_cols:
                col_idx = header_cols[0]
                header_skipped = True
            elif len(rows) > 1:
                pdf_cols_row1 = [i for i, cell in enumerate(rows[1]) if cell.strip().lower().endswith(".pdf")]
                if pdf_cols_row1:
                    col_idx = pdf_cols_row1[0]
                    header_skipped = True

    data_rows = rows[1:] if header_skipped else rows

    tasks: list[TaskItem] = []
    missing: list[MissingEntry] = []
    seen_sources: set[str] = set()
    seen_destinations: dict[Path, Path] = {}
    duplicates_skipped = 0

    for row in data_rows:
        if col_idx >= len(row):
            continue
        raw_entry = row[col_idx].strip()
        if not raw_entry:
            continue

        candidate = _resolve_csv_pdf_path(raw_entry, csv_dir, base_root)
        exists = candidate.is_file()
        dedup_key = str(candidate.resolve()) if exists else os.path.abspath(str(candidate))
        if dedup_key in seen_sources:
            duplicates_skipped += 1
            continue
        seen_sources.add(dedup_key)

        if not exists:
            inferred_stock, inferred_dest = _map_csv_pdf_to_dest(
                Path(os.path.abspath(str(candidate))),
                output_root,
                out_ext,
                base_root=base_root,
                explicit_stock=explicit_stock,
                auto_stock_subdir=auto_stock_subdir,
                flat_stock=flat_stock,
            )
            missing.append(
                MissingEntry(
                    src=str(candidate),
                    dst=str(inferred_dest),
                    stock=inferred_stock,
                    reason="FileNotFoundError: CSV 清单中的 PDF 文件不存在",
                )
            )
            continue
        if candidate.suffix.lower() != ".pdf":
            missing.append(
                MissingEntry(
                    src=str(candidate),
                    dst="",
                    stock="",
                    reason=f"ValueError: CSV 清单中的文件不是 PDF（后缀：{candidate.suffix or '无'}）",
                )
            )
            continue

        pdf_path = candidate.resolve()
        stock, dest = _map_csv_pdf_to_dest(
            pdf_path,
            output_root,
            out_ext,
            base_root=base_root,
            explicit_stock=explicit_stock,
            auto_stock_subdir=auto_stock_subdir,
            flat_stock=flat_stock,
        )

        if stocks_filter is not None and stock not in stocks_filter:
            continue

        dest_resolved = dest.resolve()
        if dest_resolved == pdf_path:
            raise ValueError(f"输出路径与源文件相同：{pdf_path}")
        if dest_resolved in seen_destinations:
            raise ValueError(
                f"输出文件名冲突：{seen_destinations[dest_resolved]} 与 {pdf_path} 均映射到 {dest_resolved}。"
                "请检查 CSV 中是否存在不同目录的同名 PDF，或配合 -i 指定公共源根目录。"
            )
        seen_destinations[dest_resolved] = pdf_path

        try:
            size_bytes = pdf_path.stat().st_size
        except OSError:
            size_bytes = 0

        tasks.append(
            TaskItem(
                src=str(pdf_path),
                dst=str(dest),
                stock=stock,
                size_bytes=size_bytes,
            )
        )

    return CsvLoadResult(
        tasks=tasks,
        missing=missing,
        duplicates_skipped=duplicates_skipped,
        column_index=col_idx,
        header_skipped=header_skipped,
    )


def load_retry_tasks(failed_list_path: Path) -> list[TaskItem]:
    if not failed_list_path.is_file():
        raise FileNotFoundError(f"失败清单文件不存在：{failed_list_path}")
    tasks: list[TaskItem] = []
    seen: set[str] = set()
    with failed_list_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            src, dst, stock = parts[0], parts[1], parts[2]
            if not src or not dst:
                continue
            if src in seen:
                continue
            seen.add(src)
            src_path = Path(src)
            if not src_path.is_file():
                print(f"[WARN] 重试清单中的源文件已不存在，跳过：{src}", file=sys.stderr)
                continue
            tasks.append(
                TaskItem(
                    src=src,
                    dst=dst,
                    stock=stock,
                    size_bytes=src_path.stat().st_size,
                )
            )
    return tasks


def cleanup_stale_tmp(dest_path: Path) -> None:
    parent = dest_path.parent
    if not parent.is_dir():
        return
    prefix = f".{dest_path.name}.tmp."
    try:
        for child in parent.iterdir():
            if child.name.startswith(prefix) and child.is_file():
                try:
                    child.unlink()
                except OSError:
                    pass
    except OSError:
        pass


def render_markdown_content(result: Any, *, keep_images: bool = False) -> str:
    """Render Markdown; by default keep only text and tables without embedded images."""
    if keep_images:
        return result.markdown()
    content = result.markdown(image_renderer=lambda _block: "")
    content = MD_IMAGE_RE.sub("", content)
    content = HTML_IMG_RE.sub("", content)
    lines = [line.rstrip() if not line.strip() else line for line in content.splitlines()]
    cleaned = "\n".join(lines)
    cleaned = MULTI_BLANK_LINES_RE.sub("\n\n", cleaned).strip()
    return f"{cleaned}\n" if cleaned else ""


def atomic_write_result(
    result: Any,
    dest: Path,
    out_format: Literal["markdown", "middle_json", "zip"],
    *,
    keep_images: bool = False,
) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest.parent / f".{dest.name}.tmp.{os.getpid()}"
    try:
        if out_format == "markdown":
            content = render_markdown_content(result, keep_images=keep_images)
            data = content.encode("utf-8", errors="replace")
            if not data.strip():
                raise ValueError("解析输出的 Markdown 为空内容")
            with tmp_path.open("wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        elif out_format == "middle_json":
            content = result.to_json()
            data = content.encode("utf-8", errors="replace")
            if not data.strip():
                raise ValueError("解析输出的 middle_json 为空内容")
            with tmp_path.open("wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        elif out_format == "zip":
            from mineru.kit.common import save_parse_result

            save_parse_result(result, tmp_path, "zip")
            if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
                raise ValueError("解析输出的 zip 为空文件")
        else:
            raise ValueError(f"不支持的输出格式：{out_format}")

        os.replace(tmp_path, dest)
        return dest.stat().st_size
    except BaseException:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def worker_release_memory() -> None:
    gc.collect()
    try:
        import torch

        if hasattr(torch, "mps") and torch.backends.mps.is_available():
            torch.mps.empty_cache()
    except Exception:
        pass


def run_worker(manifest_path: Path, event_fd: int) -> int:
    """Worker subprocess: loads MinerU models once and processes one chunk."""
    with manifest_path.open("r", encoding="utf-8") as f:
        manifest = json.load(f)

    event_stream = os.fdopen(event_fd, "w", encoding="utf-8", buffering=1)

    def emit(payload: dict[str, Any]) -> None:
        event_stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
        event_stream.flush()

    stop_requested = False

    def handle_signal(signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True
        raise KeyboardInterrupt(f"signal {signum}")

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    try:
        from mineru.config import config as mineru_config
        from mineru.parser import MinerUParser

        if mineru_config.model.source != "local":
            raise RuntimeError(f"禁止非本地模型源：config.model.source={mineru_config.model.source!r}")
        if getattr(mineru_config.model.vlm, "server_url", None):
            raise RuntimeError("检测到远程 VLM server_url 配置，已拒绝执行本地批处理。")

        tier = manifest["tier"]
        ocr_mode = manifest["ocr_mode"]
        out_format = manifest["format"]
        pages_arg = manifest["pages"] or ""
        image_analysis = bool(manifest.get("image_analysis", False))
        keep_images = bool(manifest.get("keep_images", False))
        overwrite = bool(manifest["overwrite"])
        chunk_max_pages = int(manifest["chunk_max_pages"])
        items: list[dict[str, Any]] = manifest["items"]

        parser = MinerUParser(
            tier=tier,
            parse_mode=ocr_mode,
            image_analysis=image_analysis,
        )
        emit({"event": "ready", "pid": os.getpid()})

        worker_pages = 0
        for idx, item in enumerate(items):
            if stop_requested:
                emit({"event": "interrupted", "idx": idx})
                return 130

            src = Path(item["src"])
            dst = Path(item["dst"])
            stock = item["stock"]

            if not overwrite and dst.is_file() and dst.stat().st_size > 0:
                emit({"event": "skipped", "idx": idx, "src": str(src), "dst": str(dst), "stock": stock})
                continue

            cleanup_stale_tmp(dst)
            emit({"event": "start", "idx": idx, "src": str(src), "dst": str(dst), "stock": stock})
            t0 = time.perf_counter()
            try:
                result = parser.parse(src, page_range=pages_arg)
                page_count = len(result.pages)
                out_bytes = atomic_write_result(result, dst, out_format, keep_images=keep_images)
                del result
                elapsed = time.perf_counter() - t0
                worker_pages += page_count
                worker_release_memory()
                emit(
                    {
                        "event": "done",
                        "idx": idx,
                        "src": str(src),
                        "dst": str(dst),
                        "stock": stock,
                        "pages": page_count,
                        "bytes": out_bytes,
                        "elapsed_s": round(elapsed, 3),
                    }
                )
            except KeyboardInterrupt:
                cleanup_stale_tmp(dst)
                emit({"event": "interrupted", "idx": idx})
                return 130
            except Exception as exc:
                cleanup_stale_tmp(dst)
                elapsed = time.perf_counter() - t0
                worker_release_memory()
                emit(
                    {
                        "event": "error",
                        "idx": idx,
                        "src": str(src),
                        "dst": str(dst),
                        "stock": stock,
                        "error_type": type(exc).__name__,
                        "error": str(exc).replace("\n", " ")[:500],
                        "elapsed_s": round(elapsed, 3),
                    }
                )

            if chunk_max_pages > 0 and worker_pages >= chunk_max_pages and idx < len(items) - 1:
                emit({"event": "page_limit", "idx": idx, "worker_pages": worker_pages})
                break

        return 0
    except KeyboardInterrupt:
        emit({"event": "interrupted"})
        return 130
    except Exception as exc:
        emit(
            {
                "event": "fatal",
                "error_type": type(exc).__name__,
                "error": str(exc).replace("\n", " ")[:500],
            }
        )
        return 2
    finally:
        try:
            event_stream.close()
        except Exception:
            pass


def terminate_process(proc: subprocess.Popen[Any], grace_s: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
    except OSError:
        return
    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.SubprocessError:
        pass


def wait_for_memory_headroom(min_free_pct: int, retries: int = 3, sleep_s: float = 15.0) -> tuple[bool, int | None]:
    if min_free_pct <= 0:
        return True, read_memory_free_pct()
    free_pct = read_memory_free_pct()
    if free_pct is None or free_pct >= min_free_pct:
        return True, free_pct
    for attempt in range(1, retries + 1):
        print(
            f"[MEM-GUARD] 当前可用内存仅 {free_pct}%（低于阈值 {min_free_pct}%），"
            f"等待 {int(sleep_s)}s 后复查（{attempt}/{retries}）...",
            flush=True,
        )
        time.sleep(sleep_s)
        free_pct = read_memory_free_pct()
        if free_pct is None or free_pct >= min_free_pct:
            return True, free_pct
    return False, free_pct


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def append_failed(path: Path, src: str, dst: str, stock: str, reason: str) -> None:
    clean_reason = reason.replace("\t", " ").replace("\n", " ").strip()
    with path.open("a", encoding="utf-8") as f:
        f.write(f"{src}\t{dst}\t{stock}\t{clean_reason}\n")


def print_dry_run_report(
    all_tasks: list[TaskItem],
    pending_tasks: list[TaskItem],
    skipped_existing: list[TaskItem],
    skipped_size: list[TaskItem],
    args: argparse.Namespace,
    *,
    source_desc: str = "",
    missing_entries: list[MissingEntry] | None = None,
    duplicates_skipped: int = 0,
) -> None:
    missing_entries = missing_entries or []
    per_stock: dict[str, Counter[str]] = defaultdict(Counter)
    for t in all_tasks:
        per_stock[t.stock]["total"] += 1
    for t in skipped_existing:
        per_stock[t.stock]["done"] += 1
    for t in skipped_size:
        per_stock[t.stock]["too_large"] += 1
    for t in pending_tasks:
        per_stock[t.stock]["pending"] += 1

    print("=" * 72)
    print("MinerU 本地批量转换预演（--dry-run，不加载模型、不写文件）")
    print("=" * 72)
    if source_desc:
        print(f"任务来源               : {source_desc}")
    image_analysis_enabled = bool(args.enable_image_analysis and not args.disable_image_analysis)
    img_mode_desc = "保留内嵌图片" if args.keep_images else "仅纯文本+表格（不输出图片）"
    img_analysis_desc = "开启" if image_analysis_enabled else "关闭"
    print(f"档位 / 格式 / OCR 模式 : {args.tier} / {args.format} / {args.ocr_mode}")
    print(f"图片处理策略           : {img_mode_desc} | 图片分析={img_analysis_desc}")
    print(f"分批释放策略           : 每 {args.chunk_size} 份或累计 {args.chunk_max_pages} 页重启 worker（严格单并发）")
    print(f"内存保护阈值           : 可用内存 < {args.min_free_mem_pct}% 时暂停保护")
    if args.max_size_mb > 0:
        print(f"单文件体积上限         : {args.max_size_mb:.1f} MB")
    extra_parts: list[str] = []
    if duplicates_skipped > 0:
        extra_parts.append(f"清单去重 {duplicates_skipped}")
    if missing_entries:
        extra_parts.append(f"缺失/无效 {len(missing_entries)}")
    extra_suffix = f" | {' | '.join(extra_parts)}" if extra_parts else ""
    print(
        f"扫描总计               : {len(all_tasks)} 份有效 PDF | "
        f"已完成跳过 {len(skipped_existing)} | 超体积跳过 {len(skipped_size)} | 待处理 {len(pending_tasks)}{extra_suffix}"
    )
    print("-" * 72)
    print(f"{'股票/分组':<14} {'总计':>6} {'已存在跳过':>10} {'超体积跳过':>10} {'待处理':>8}")
    for stock in sorted(per_stock):
        c = per_stock[stock]
        print(f"{stock:<14} {c['total']:>6} {c['done']:>10} {c['too_large']:>10} {c['pending']:>8}")
    if missing_entries:
        print("-" * 72)
        preview_missing = min(5, len(missing_entries))
        print(f"缺失/无效条目预览（共 {len(missing_entries)} 条，显示前 {preview_missing} 条）：")
        for m in missing_entries[:preview_missing]:
            print(f"  [MISS] {m.src} ({m.reason})")
    print("-" * 72)
    preview_count = min(10, len(pending_tasks))
    if preview_count > 0:
        print(f"待处理路径映射预览（前 {preview_count} 条）：")
        for item in pending_tasks[:preview_count]:
            size_kb = item.size_bytes / 1024.0
            print(f"  [{item.stock}] ({size_kb:.0f} KB) {item.src}")
            print(f"           -> {item.dst}")
    else:
        print("没有待处理的 PDF 文件。")
    print("=" * 72)


def run_coordinator(args: argparse.Namespace) -> int:
    env_errors = check_local_env(require_strict=not args.dry_run)
    if env_errors:
        prefix = "[WARN]" if args.dry_run else "[ERROR]"
        for err in env_errors:
            print(f"{prefix} {err}", file=sys.stderr)
        if not args.dry_run:
            return 2

    stocks_filter = parse_stock_filter(args.stocks)
    missing_entries: list[MissingEntry] = []
    duplicates_skipped = 0
    source_desc = ""

    csv_manifest_path: Path | None = Path(args.csv).expanduser() if args.csv else None
    input_path: Path | None = Path(args.input).expanduser() if args.input else None

    # Allow passing a .csv file directly to -i/--input for convenience.
    if csv_manifest_path is None and input_path is not None and input_path.is_file() and input_path.suffix.lower() == ".csv":
        csv_manifest_path = input_path
        input_path = None

    if args.retry_failed:
        all_tasks = load_retry_tasks(Path(args.retry_failed).expanduser())
        source_desc = f"失败清单重试 ({args.retry_failed})"
    elif csv_manifest_path is not None:
        if not args.output:
            print("[ERROR] 使用 CSV 清单模式时必须指定 -o/--output 目标目录。", file=sys.stderr)
            return 2
        if input_path is not None and (not input_path.exists() or not input_path.is_dir()):
            print(f"[ERROR] 与 --csv 同用时，-i/--input 必须是有效的源根目录：{input_path}", file=sys.stderr)
            return 2
        csv_result = load_csv_tasks(
            csv_manifest_path,
            Path(args.output).expanduser(),
            out_format=args.format,
            base_dir=input_path,
            csv_column=args.csv_column,
            stock_code=args.stock_code,
            stocks_filter=stocks_filter,
            auto_stock_subdir=not args.no_auto_stock_subdir,
            flat_stock=args.flat_stock,
        )
        all_tasks = csv_result.tasks
        missing_entries = csv_result.missing
        duplicates_skipped = csv_result.duplicates_skipped
        header_note = "已跳过表头" if csv_result.header_skipped else "无表头"
        source_desc = f"CSV 清单 ({csv_manifest_path}, 第 {csv_result.column_index} 列, {header_note})"
    else:
        if input_path is None or not args.output:
            print("[ERROR] 必须指定 -i/--input（目录或 .csv）或 --csv，并指定 -o/--output（或使用 --retry-failed）。", file=sys.stderr)
            return 2
        all_tasks = discover_tasks(
            input_path,
            Path(args.output).expanduser(),
            out_format=args.format,
            stock_code=args.stock_code,
            stocks_filter=stocks_filter,
            auto_stock_subdir=not args.no_auto_stock_subdir,
            flat_stock=args.flat_stock,
        )
        source_desc = f"目录递归扫描 ({input_path})"

    max_bytes = int(args.max_size_mb * 1024 * 1024) if args.max_size_mb > 0 else 0
    skipped_existing: list[TaskItem] = []
    skipped_size: list[TaskItem] = []
    pending_all: list[TaskItem] = []

    for task in all_tasks:
        dst_path = Path(task.dst)
        if not args.overwrite and dst_path.is_file() and dst_path.stat().st_size > 0:
            skipped_existing.append(task)
            continue
        if max_bytes > 0 and task.size_bytes > max_bytes:
            skipped_size.append(task)
            continue
        pending_all.append(task)

    if args.limit > 0:
        pending_tasks = pending_all[: args.limit]
    else:
        pending_tasks = pending_all

    if args.dry_run:
        print_dry_run_report(
            all_tasks,
            pending_tasks,
            skipped_existing,
            skipped_size,
            args,
            source_desc=source_desc,
            missing_entries=missing_entries,
            duplicates_skipped=duplicates_skipped,
        )
        return 0

    log_dir = Path(args.log_dir).expanduser().resolve()
    log_dir.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
    jsonl_log = log_dir / f"run-{run_id}.jsonl"
    failed_log = log_dir / f"run-{run_id}-failed.txt"
    summary_log = log_dir / f"run-{run_id}-summary.json"

    image_analysis_enabled = bool(args.enable_image_analysis and not args.disable_image_analysis)
    dup_str = f" | 清单去重={duplicates_skipped}" if duplicates_skipped else ""
    miss_str = f" | 缺失/无效={len(missing_entries)}" if missing_entries else ""
    img_str = "保留图片" if args.keep_images else "仅文本+表格"
    ia_str = "开" if image_analysis_enabled else "关"
    print(
        f"[START] run_id={run_id} | 来源={source_desc} | tier={args.tier} | format={args.format} | "
        f"输出={img_str} | 图片分析={ia_str} | 有效PDF={len(all_tasks)} | 已存在跳过={len(skipped_existing)} | "
        f"超体积跳过={len(skipped_size)}{dup_str}{miss_str} | 本次待处理={len(pending_tasks)}",
        flush=True,
    )
    print(f"[LOG] 进度日志：{jsonl_log}", flush=True)

    for entry in missing_entries:
        print(f"  [MISS] {entry.src} -> {entry.reason}", file=sys.stderr, flush=True)
        append_jsonl(
            jsonl_log,
            {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "status": "failed",
                "stock": entry.stock,
                "src": entry.src,
                "dst": entry.dst,
                "error": entry.reason,
            },
        )
        append_failed(failed_log, entry.src, entry.dst, entry.stock, entry.reason)

    for task in skipped_size:
        append_jsonl(
            jsonl_log,
            {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "status": "skipped_size_limit",
                "stock": task.stock,
                "src": task.src,
                "dst": task.dst,
                "size_bytes": task.size_bytes,
            },
        )

    if not pending_tasks:
        print("[DONE] 所有有效目标文件均已存在或被过滤，无需解析。", flush=True)
        return 1 if missing_entries else 0

    started_wall = time.perf_counter()
    ok_count = 0
    fail_count = len(missing_entries)
    skip_runtime_count = 0
    total_pages = 0
    processed_count = 0
    worker_restarts = 0
    interrupted = False

    stop_flag = False

    def on_signal(signum: int, _frame: Any) -> None:
        nonlocal stop_flag
        stop_flag = True
        print(f"\n[SIGNAL] 收到中断信号 ({signum})，正在优雅停止当前 worker 并保存进度...", flush=True)

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    queue: list[TaskItem] = list(pending_tasks)
    chunk_idx = 0

    while queue and not stop_flag:
        if not args.ignore_mem_guard:
            ok_mem, free_pct = wait_for_memory_headroom(args.min_free_mem_pct)
            if not ok_mem:
                print(
                    f"[ABORT] 可用内存持续偏低（{free_pct}% < {args.min_free_mem_pct}%），"
                    "为避免 16 GB 内存过载已安全停止。重跑命令将自动从断点继续。",
                    file=sys.stderr,
                    flush=True,
                )
                interrupted = True
                break
        else:
            free_pct = read_memory_free_pct()

        chunk_idx += 1
        worker_restarts += 1
        batch = queue[: args.chunk_size]
        manifest_path = log_dir / f".manifest-{run_id}-{chunk_idx}.json"
        manifest_payload = {
            "tier": args.tier,
            "ocr_mode": args.ocr_mode,
            "format": args.format,
            "pages": args.pages or "",
            "image_analysis": image_analysis_enabled,
            "keep_images": args.keep_images,
            "overwrite": args.overwrite,
            "chunk_max_pages": args.chunk_max_pages,
            "items": [asdict(item) for item in batch],
        }
        manifest_path.write_text(json.dumps(manifest_payload, ensure_ascii=False), encoding="utf-8")

        r_fd, w_fd = os.pipe()
        os.set_inheritable(w_fd, True)
        cmd = [
            sys.executable,
            "-u",
            str(Path(__file__).resolve()),
            "--worker-manifest",
            str(manifest_path),
            "--worker-event-fd",
            str(w_fd),
        ]
        mem_str = f"{free_pct}%" if free_pct is not None else "N/A"
        print(
            f"[CHUNK #{chunk_idx}] 启动干净 worker（本批最多 {len(batch)} 份 / {args.chunk_max_pages} 页，"
            f"剩余队列 {len(queue)} 份，当前可用内存 {mem_str}）",
            flush=True,
        )

        worker_stdout = None if args.verbose else subprocess.DEVNULL
        worker_stderr = None if args.verbose else subprocess.DEVNULL
        proc = subprocess.Popen(
            cmd,
            pass_fds=(w_fd,),
            stdout=worker_stdout,
            stderr=worker_stderr,
        )
        os.close(w_fd)

        current_idx: int | None = None
        current_start_mono: float | None = None
        last_completed_idx = -1
        worker_ready = False
        fatal_error: str | None = None
        timed_out_idx: int | None = None
        hit_page_limit = False

        buf = b""
        try:
            while True:
                if stop_flag:
                    interrupted = True
                    terminate_process(proc)
                    break

                ready_r, _, _ = select.select([r_fd], [], [], 1.0)
                if ready_r:
                    chunk_bytes = os.read(r_fd, 65536)
                    if not chunk_bytes:
                        break
                    buf += chunk_bytes
                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        ev = json.loads(line)
                        ev_type = ev.get("event")

                        if ev_type == "ready":
                            worker_ready = True
                        elif ev_type == "start":
                            current_idx = int(ev["idx"])
                            current_start_mono = time.monotonic()
                        elif ev_type == "skipped":
                            idx = int(ev["idx"])
                            last_completed_idx = max(last_completed_idx, idx)
                            current_idx = None
                            current_start_mono = None
                            skip_runtime_count += 1
                            processed_count += 1
                        elif ev_type == "done":
                            idx = int(ev["idx"])
                            last_completed_idx = max(last_completed_idx, idx)
                            current_idx = None
                            current_start_mono = None
                            ok_count += 1
                            processed_count += 1
                            pages = int(ev.get("pages", 0))
                            total_pages += pages
                            elapsed_s = float(ev.get("elapsed_s", 0.0))
                            out_bytes = int(ev.get("bytes", 0))
                            item = batch[idx]
                            append_jsonl(
                                jsonl_log,
                                {
                                    "ts": datetime.now().isoformat(timespec="seconds"),
                                    "status": "ok",
                                    "stock": item.stock,
                                    "src": item.src,
                                    "dst": item.dst,
                                    "pages": pages,
                                    "bytes": out_bytes,
                                    "elapsed_s": elapsed_s,
                                },
                            )
                            print(
                                f"  [{processed_count}/{len(pending_tasks)}] OK   "
                                f"{item.stock}/{Path(item.src).name} -> "
                                f"{pages}p, {out_bytes/1024:.1f}KB, {elapsed_s:.1f}s",
                                flush=True,
                            )
                        elif ev_type == "error":
                            idx = int(ev["idx"])
                            last_completed_idx = max(last_completed_idx, idx)
                            current_idx = None
                            current_start_mono = None
                            fail_count += 1
                            processed_count += 1
                            item = batch[idx]
                            reason = f"{ev.get('error_type', 'Error')}: {ev.get('error', '')}"
                            append_jsonl(
                                jsonl_log,
                                {
                                    "ts": datetime.now().isoformat(timespec="seconds"),
                                    "status": "failed",
                                    "stock": item.stock,
                                    "src": item.src,
                                    "dst": item.dst,
                                    "elapsed_s": float(ev.get("elapsed_s", 0.0)),
                                    "error": reason,
                                },
                            )
                            append_failed(failed_log, item.src, item.dst, item.stock, reason)
                            print(
                                f"  [{processed_count}/{len(pending_tasks)}] FAIL "
                                f"{item.stock}/{Path(item.src).name} -> {reason}",
                                file=sys.stderr,
                                flush=True,
                            )
                        elif ev_type == "page_limit":
                            hit_page_limit = True
                            print(
                                f"[CHUNK #{chunk_idx}] 已达单 worker 页数上限（{ev.get('worker_pages')} 页），"
                                "主动退出并重启释放内存。",
                                flush=True,
                            )
                        elif ev_type == "fatal":
                            fatal_error = f"{ev.get('error_type', 'Fatal')}: {ev.get('error', '')}"
                        elif ev_type == "interrupted":
                            interrupted = True
                else:
                    if (
                        args.file_timeout > 0
                        and current_idx is not None
                        and current_start_mono is not None
                        and (time.monotonic() - current_start_mono) > args.file_timeout
                    ):
                        timed_out_idx = current_idx
                        item = batch[timed_out_idx]
                        print(
                            f"  [TIMEOUT] {item.stock}/{Path(item.src).name} 超过 {args.file_timeout}s，终止当前 worker...",
                            file=sys.stderr,
                            flush=True,
                        )
                        terminate_process(proc)
                        break
                    if proc.poll() is not None:
                        break
        finally:
            try:
                os.close(r_fd)
            except OSError:
                pass
            rc = proc.wait()
            try:
                manifest_path.unlink()
            except OSError:
                pass

        if stop_flag or interrupted:
            if current_idx is not None:
                cleanup_stale_tmp(Path(batch[current_idx].dst))
            break

        if fatal_error is not None:
            print(f"[FATAL] Worker 初始化失败：{fatal_error}", file=sys.stderr, flush=True)
            interrupted = True
            break

        if timed_out_idx is not None:
            item = batch[timed_out_idx]
            cleanup_stale_tmp(Path(item.dst))
            reason = f"TimeoutError: exceeded --file-timeout={args.file_timeout}s"
            fail_count += 1
            processed_count += 1
            append_jsonl(
                jsonl_log,
                {
                    "ts": datetime.now().isoformat(timespec="seconds"),
                    "status": "failed",
                    "stock": item.stock,
                    "src": item.src,
                    "dst": item.dst,
                    "error": reason,
                },
            )
            append_failed(failed_log, item.src, item.dst, item.stock, reason)
            consumed = timed_out_idx + 1
        elif rc != 0:
            if not worker_ready and current_idx is None:
                print(
                    f"[FATAL] Worker 在处理任何文件前异常退出（exit_code={rc}）。"
                    "请检查是否在普通终端运行（非沙箱，Metal/MPS 可用）或加 --verbose 查看详细日志。",
                    file=sys.stderr,
                    flush=True,
                )
                interrupted = True
                break
            crashed_idx = current_idx if current_idx is not None else (last_completed_idx + 1)
            if crashed_idx < len(batch):
                item = batch[crashed_idx]
                cleanup_stale_tmp(Path(item.dst))
                reason = f"WorkerCrashed: exit_code={rc}"
                fail_count += 1
                processed_count += 1
                append_jsonl(
                    jsonl_log,
                    {
                        "ts": datetime.now().isoformat(timespec="seconds"),
                        "status": "failed",
                        "stock": item.stock,
                        "src": item.src,
                        "dst": item.dst,
                        "error": reason,
                    },
                )
                append_failed(failed_log, item.src, item.dst, item.stock, reason)
                print(
                    f"  [{processed_count}/{len(pending_tasks)}] CRASH "
                    f"{item.stock}/{Path(item.src).name} -> {reason}（已跳过并将在新 worker 继续）",
                    file=sys.stderr,
                    flush=True,
                )
                consumed = crashed_idx + 1
            else:
                consumed = len(batch)
        else:
            consumed = (last_completed_idx + 1) if hit_page_limit else len(batch)

        queue = queue[consumed:]
        if queue and not stop_flag and args.chunk_pause > 0:
            time.sleep(args.chunk_pause)

    total_wall = time.perf_counter() - started_wall
    summary = {
        "run_id": run_id,
        "finished_at": datetime.now().isoformat(timespec="seconds"),
        "source": source_desc,
        "tier": args.tier,
        "format": args.format,
        "ocr_mode": args.ocr_mode,
        "image_analysis": image_analysis_enabled,
        "keep_images": args.keep_images,
        "total_discovered": len(all_tasks),
        "csv_duplicates_skipped": duplicates_skipped,
        "csv_missing_entries": len(missing_entries),
        "skipped_existing": len(skipped_existing) + skip_runtime_count,
        "skipped_size_limit": len(skipped_size),
        "attempted": len(pending_tasks) - len(queue),
        "succeeded": ok_count,
        "failed": fail_count,
        "remaining": len(queue),
        "total_pages": total_pages,
        "worker_restarts": worker_restarts,
        "wall_seconds": round(total_wall, 2),
        "avg_sec_per_page": round(total_wall / total_pages, 2) if total_pages > 0 else None,
        "post_memory_free_pct": read_memory_free_pct(),
        "interrupted": interrupted,
        "jsonl_log": str(jsonl_log),
        "failed_log": str(failed_log) if failed_log.exists() else None,
    }
    summary_log.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=" * 72, flush=True)
    print(
        f"[SUMMARY] run_id={run_id} | 成功={ok_count} | 失败={fail_count} | "
        f"已跳过={summary['skipped_existing']} | 剩余={len(queue)} | "
        f"总页数={total_pages} | 耗时={total_wall:.1f}s | worker批次={worker_restarts}",
        flush=True,
    )
    if summary["avg_sec_per_page"] is not None:
        print(f"          均速={summary['avg_sec_per_page']:.2f} s/页 | 当前可用内存={summary['post_memory_free_pct']}%", flush=True)
    if failed_log.exists():
        print(f"          失败清单={failed_log}（可用 --retry-failed 重试）", flush=True)
    print(f"          汇总文件={summary_log}", flush=True)
    print("=" * 72, flush=True)

    if interrupted:
        return 130
    return 1 if fail_count > 0 else 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mineru-batch",
        description="MinerU 本地批量 PDF 转 Markdown 工具（目录递归 / CSV 清单 / 按股票代码分目录 / 断点续跑 / 容错 / 分批释放内存）",
    )
    parser.add_argument(
        "-i",
        "--input",
        help="源 PDF 目录（多股票根目录或单只股票目录），或直接传入 .csv 清单文件；与 --csv 同用时作为相对路径与镜像目录的源根目录",
    )
    parser.add_argument(
        "--csv",
        help="待转换 PDF 清单 CSV 文件路径（每行一个 PDF 路径，兼容无表头单列或带表头多列 CSV）",
    )
    parser.add_argument(
        "--csv-column",
        help="可选：CSV 中存放 PDF 路径的列名或 0 基列号（默认自动识别）",
    )
    parser.add_argument("-o", "--output", help="目标输出根目录（如 /path/to/output_md）")
    parser.add_argument(
        "--tier",
        choices=SUPPORTED_TIERS,
        default="advanced",
        help="解析档位（默认：advanced；基于 00175 实测，长年报可改用 standard）",
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=SUPPORTED_FORMATS,
        default="markdown",
        help="输出格式（默认：markdown；如需保留裁剪图片可用 zip）",
    )
    parser.add_argument(
        "--ocr-mode",
        choices=SUPPORTED_OCR_MODES,
        default="auto",
        help="OCR 模式：auto / txt / ocr（默认：auto）",
    )
    parser.add_argument("-p", "--pages", default="", help="可选页码范围（如 '1-10'；默认全部页）")
    parser.add_argument(
        "--enable-image-analysis",
        action="store_true",
        help="开启 VLM 图像内容分析（默认关闭）",
    )
    parser.add_argument(
        "--disable-image-analysis",
        action="store_true",
        help="禁用 VLM 图像内容分析（已是默认行为，保留兼容）",
    )
    parser.add_argument(
        "--keep-images",
        action="store_true",
        help="保留 Markdown 中的内嵌图片（默认关闭，仅输出纯文本 + 表格）",
    )

    parser.add_argument("--stocks", help="仅处理指定股票代码子目录，逗号分隔（如 '00175,00700'）")
    parser.add_argument("--stock-code", help="显式指定单只股票代码作为输出子目录名")
    parser.add_argument(
        "--no-auto-stock-subdir",
        action="store_true",
        help="当 --input 本身形如股票代码目录时，不自动在 --output 下补建该股票代码子目录",
    )
    parser.add_argument(
        "--flat-stock",
        action="store_true",
        help="每只股票下平铺输出 .md，不保留股票目录内部更深层子目录（重名会报错）",
    )

    parser.add_argument("--overwrite", action="store_true", help="强制覆盖已存在的非空输出文件（默认断点续跑跳过）")
    parser.add_argument("--limit", type=int, default=0, help="本次最多处理 N 份待处理 PDF（0 表示不限，适合先小批试跑）")
    parser.add_argument(
        "--max-size-mb",
        type=float,
        default=0.0,
        help="跳过超过指定体积（MB）的大 PDF（0 表示不限；可先跑完短公告再单独处理大年报）",
    )

    parser.add_argument(
        "--chunk-size",
        type=int,
        default=20,
        help="单个 worker 子进程最多连续处理多少份 PDF 后重启释放内存（默认：20）",
    )
    parser.add_argument(
        "--chunk-max-pages",
        type=int,
        default=300,
        help="单个 worker 累计解析页数达到该值后主动重启释放内存（默认：300；0 表示不限）",
    )
    parser.add_argument(
        "--chunk-pause",
        type=float,
        default=1.0,
        help="批次切换时等待 OS 回收内存的秒数（默认：1.0）",
    )
    parser.add_argument(
        "--file-timeout",
        type=int,
        default=0,
        help="单份 PDF 超时秒数，超时强杀 worker 并跳过该文件（默认：0 不限时，长年报建议留 0 或设较大值如 1800）",
    )
    parser.add_argument(
        "--min-free-mem-pct",
        type=int,
        default=12,
        help="批次启动前检查 macOS 可用内存比例阈值（默认：12%%，过低时等待保护）",
    )
    parser.add_argument("--ignore-mem-guard", action="store_true", help="忽略批次启动前的内存阈值保护")

    parser.add_argument("--retry-failed", help="从历史失败清单（run-*-failed.txt）重试失败文件")
    parser.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR), help=f"日志目录（默认：{DEFAULT_LOG_DIR}）")
    parser.add_argument("--dry-run", action="store_true", help="仅预演扫描统计与路径映射，不加载模型、不写文件")
    parser.add_argument("-v", "--verbose", action="store_true", help="透传底层 MinerU 进度条与推理日志到终端")

    # Internal worker arguments (hidden from normal help)
    parser.add_argument("--worker-manifest", help=argparse.SUPPRESS)
    parser.add_argument("--worker-event-fd", type=int, help=argparse.SUPPRESS)
    return parser


def main() -> int:
    parser = build_arg_parser()
    args = parser.parse_args()

    if args.worker_manifest is not None:
        if args.worker_event_fd is None:
            print("[ERROR] 缺少 --worker-event-fd。", file=sys.stderr)
            return 2
        return run_worker(Path(args.worker_manifest), args.worker_event_fd)

    if args.chunk_size < 1:
        print("[ERROR] --chunk-size 必须 >= 1。", file=sys.stderr)
        return 2

    return run_coordinator(args)


if __name__ == "__main__":
    sys.exit(main())
