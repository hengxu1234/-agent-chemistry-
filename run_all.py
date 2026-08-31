"""总启动脚本：可选择从缓存离线重建结果，或重新调用大模型抽取，并输出 Excel / Word / 图片。

用法：
  python run_all.py                       # 正常：调用 DeepSeek 提取（文献进度缓存命中则跳过）
  python run_all.py --from-cache          # 离线：从 .cache 重建结果，不调用大模型
  python run_all.py --force               # 强制：忽略文献进度缓存，重新抽取（请求级缓存仍命中）
  python run_all.py "某.pdf"              # 只处理包含该 PDF 的文献组
  python run_all.py --from-cache "某.pdf" # 离线重建且只重建该文献组
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

RAW_ARGS = sys.argv[1:]
FROM_CACHE = "--from-cache" in RAW_ARGS
FORCE = "--force" in RAW_ARGS
FILTERED = [arg for arg in RAW_ARGS if arg not in ("--from-cache", "--force")]

INTERMEDIATE_FILES = [ROOT / "llm_extraction.json"]


def build_steps() -> list[tuple[str, list[str]]]:
    steps: list[tuple[str, list[str]]] = []
    if FROM_CACHE:
        steps.append((
            "从缓存重建 llm 结果（不调用大模型）",
            [sys.executable, "build_from_cache.py", "--rebuild-only", *FILTERED],
        ))
    else:
        extract_cmd = [sys.executable, "extract_masked_mycotoxins.py", *FILTERED]
        if FORCE:
            extract_cmd.append("--force")
        steps.append(("调用 DeepSeek 提取隐蔽型真菌毒素", extract_cmd))
    steps.append(("生成毒素 Excel", [sys.executable, "build_toxin_excel.py"]))
    steps.append(("提取 PDF 图片（代谢图等）", [
        sys.executable, "extract_pdf_images.py",
        *[arg for arg in FILTERED if not arg.startswith("-")],
    ]))
    steps.append(("生成毒素 Word 报告", [sys.executable, "build_toxin_word.py"]))
    return steps


def main() -> int:
    steps = build_steps()
    for i, (name, cmd) in enumerate(steps, 1):
        print(f"\n{'=' * 40}\n[{i}/{len(steps)}] {name}\n{'=' * 40}")
        result = subprocess.run(cmd, cwd=ROOT)
        if result.returncode != 0:
            print(f"[错误] {name} 失败，流程终止。", file=sys.stderr)
            return result.returncode
    for path in INTERMEDIATE_FILES:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            print(f"警告：清理中间文件失败（可忽略）：{exc}", file=sys.stderr)
    print(f"\n{'=' * 40}\n全部完成。\n{'=' * 40}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
