# -*- coding: utf-8 -*-
"""离线重建模式：不调用大模型，直接从 .cache/progress 缓存重建结果并生成全部输出。

适用场景：
- 已成功跑过的文献组再次运行（缓存 complete=True）
- 只想重新生成 Excel / Word / 图片，不重新调用 DeepSeek
- 缓存按文献组独立匹配，忽略模型差异（flash/pro 结果均可用）

用法：
  python build_from_cache.py                     # 重建并生成 Excel / 图片 / Word
  python build_from_cache.py --rebuild-only      # 只重建 llm_extraction.json（供 run_all --from-cache 使用）
  python build_from_cache.py "某.pdf"            # 只重建包含该 PDF 的文献组
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
PROGRESS_DIR = ROOT / ".cache" / "progress"
OUTPUT_JSON = ROOT / "llm_extraction.json"


def resolve_pdf_targets(raw_args: list[str]) -> list[Path]:
    """从命令行参数中解析 PDF 路径（绝对路径、带 data/ 前缀的相对路径、或仅文件名）。"""
    targets: list[Path] = []
    for arg in raw_args:
        if arg.startswith("-"):
            continue
        path = Path(arg)
        if path.suffix.lower() != ".pdf":
            continue
        for candidate in (path, DATA_DIR / path):
            if candidate.exists():
                targets.append(candidate.resolve())
                break
    return targets


def scan_progress(pdf_targets: list[Path]) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
    """扫描 progress 缓存，返回 (可用文档列表, 跳过项列表)；指定 PDF 时按 source_pdfs 过滤。"""
    documents: list[dict[str, Any]] = []
    skipped: list[tuple[str, str]] = []
    for path in sorted(PROGRESS_DIR.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            skipped.append((path.name, f"读取失败：{exc}"))
            continue
        result = data.get("document_result")
        if not (data.get("complete") and isinstance(result, dict) and result.get("compounds")):
            skipped.append((path.name, "未完成或无结果"))
            continue
        if pdf_targets:
            # source_pdfs 存的是纯文件名，按文件名匹配（跨路径解析更稳）
            target_names = {path.name for path in pdf_targets}
            group_names = {
                Path(name).name
                for name in result.get("source_pdfs", [result.get("source_pdf", "")])
            }
            if not group_names & target_names:
                skipped.append((path.name, "不属于本次指定 PDF"))
                continue
        documents.append(result)
    documents.sort(key=lambda item: str(item.get("source_pdf", "")))
    return documents, skipped


def rebuild_json(pdf_targets: list[Path]) -> int:
    """重建 llm_extraction.json，返回写入的文献组数；失败返回 0。"""
    documents, skipped = scan_progress(pdf_targets)
    if not documents:
        print("错误：缓存中没有可用的完成结果", file=sys.stderr)
        return 0
    json.dump({"documents": documents}, OUTPUT_JSON.open("w", encoding="utf-8"),
              ensure_ascii=False, indent=1)
    total = sum(len(doc.get("compounds", [])) for doc in documents)
    print(f"已从缓存重建 llm_extraction.json：{len(documents)} 个文献组 / {total} 条记录（零 API 调用）")
    for name, reason in skipped:
        print(f"  跳过 {name}（{reason}）")
    return len(documents)


def main() -> int:
    raw_args = sys.argv[1:]
    rebuild_only = "--rebuild-only" in raw_args
    pdf_targets = resolve_pdf_targets(raw_args)

    count = rebuild_json(pdf_targets)
    if count == 0:
        return 1
    if rebuild_only:
        return 0

    # 顺序：Excel → 图片 → Word（Word 生成时图片已存在，可在字段中附“已提取”提示）
    steps = [
        ("生成毒素 Excel", "build_toxin_excel.py"),
        ("提取 PDF 图片（代谢图等）", "extract_pdf_images.py"),
        ("生成毒素 Word 报告", "build_toxin_word.py"),
    ]
    for label, script in steps:
        print(f"\n{'=' * 40}\n[{label}]\n{'=' * 40}")
        result = subprocess.run([sys.executable, script], cwd=ROOT)
        if result.returncode != 0:
            print(f"[错误] {label} 失败，流程终止。", file=sys.stderr)
            return result.returncode

    try:
        OUTPUT_JSON.unlink(missing_ok=True)
    except OSError as exc:
        # 部分受管环境会劫持 unlink 为回收站删除；失败仅警告，不影响结果
        print(f"警告：清理中间文件失败（可忽略）：{exc}", file=sys.stderr)
    print(f"\n{'=' * 40}\n离线重建完成：Excel / Word / 图片均已生成，零大模型调用。\n{'=' * 40}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
