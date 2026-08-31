# -*- coding: utf-8 -*-
"""从 PDF 中提取代谢路径图、结构图、质谱图等图片，按文章图注编号命名。

流程：pdfplumber 逐页解析 → 按字符 top 聚类出文本行 → 识别图注行（Figure / Fig. / Scheme 编号）
→ 关联图注上方最近的图片对象（并集 bbox）→ 渲染该区域为高清 PNG。

输出目录：outputs/images/<PDF文件名>/<文章编号>.png（如 Figure 1.png、Scheme 2.png）
并生成 outputs/images/图片提取清单.csv。

用法：python extract_pdf_images.py [可选：data/某.pdf 或文件名，缺省处理 data/ 全部 PDF]
"""
from __future__ import annotations

import csv
import os
import re
import sys
from pathlib import Path
from typing import Any

import pdfplumber

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("LKY_DATA_DIR", str(ROOT / "data")))
OUTPUT_DIR = Path(os.environ.get("LKY_OUTPUT_DIR", str(ROOT / "outputs")))
IMG_DIR = OUTPUT_DIR / "images"
MANIFEST = IMG_DIR / "图片提取清单.csv"

# 与主流程一致：识别 Figure/Fig./Scheme 开头的图注行
CAPTION_RE = re.compile(r"^(figure|fig\.?|scheme)\s*[sS]?\d+", re.I)
# 引用句（"Figure 1 shows …"）通常不是图注，行文本以这些动词开头时跳过
REFERENCE_VERB = re.compile(r"^(figure|fig\.?|scheme)\s*[sS]?\d+\s+(shows?|illustrates?|presents?|summarizes?|depicts?|displays?|lists?|details?|outlines?|demonstrates?)\b", re.I)

MIN_WIDTH_PT = 50.0          # 显示宽度小于该值（页眉 logo 等）跳过
MIN_HEIGHT_PT = 50.0
MIN_PIXELS = 120             # srcsize 像素小于该值跳过
MARGIN_PT = 55.0             # 页面顶部/底部边距内的图片视为装饰，跳过
MERGE_GAP_PT = 40.0          # 与最近图片纵向间隙小于该值的相邻图片并入同一张图
CAPTION_MAX_CHARS = 400      # 图注行最长字符数


def caption_number(text: str) -> str:
    """提取图注编号，如 'Figure 1.' -> 'Figure 1'；'Fig. 3' -> 'Fig. 3'。"""
    match = CAPTION_RE.match(text.strip())
    if not match:
        return ""
    number = match.group(0).strip()
    return number.rstrip(". \t")


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", name).strip(". ")
    return cleaned or "unnamed"


def cluster_lines(chars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 top 聚类字符为文本行，返回 {text, x0, x1, top, bottom}。"""
    rows: list[list[dict[str, Any]]] = []
    for char in sorted(chars, key=lambda c: (round(c["top"], 1), c["x0"])):
        if not str(char.get("text", "")).strip():
            continue
        for row in reversed(rows):
            if abs(row[0]["top"] - char["top"]) < 3.0:
                row.append(char)
                break
        else:
            rows.append([char])
    lines: list[dict[str, Any]] = []
    for row in rows:
        row.sort(key=lambda c: c["x0"])
        text = "".join(str(c.get("text", "")) for c in row).strip()
        if not text:
            continue
        lines.append({
            "text": text,
            "x0": min(c["x0"] for c in row),
            "x1": max(c["x1"] for c in row),
            "top": min(c["top"] for c in row),
            "bottom": max(c["bottom"] for c in row),
        })
    return lines


CAPTION_BLOCK_GAP_PT = 16.0  # 图注说明块内相邻行最大纵向间隙


def collect_caption_block(lines: list[dict[str, Any]], caption: dict[str, Any]) -> tuple[float, float, float, float]:
    """收集图注说明块（图注起始行 + 其下连续说明行）的包围盒 (x0, top, x1, bottom)。

    水平范围固定为图注起始行（避免误收左/右栏正文），只向下扩展 bottom。
    遇到大间隙或水平明显错位的行即停止。
    返回的块至少包含图注起始行本身，保证"图片 + 下方说明"一起被截取。
    """
    x0, x1, top, bottom = caption["x0"], caption["x1"], caption["top"], caption["bottom"]
    prev_bottom = caption["bottom"]
    for line in sorted(lines, key=lambda item: item["top"]):
        if line["top"] <= caption["top"] + 0.5:
            continue
        if line["top"] - prev_bottom > CAPTION_BLOCK_GAP_PT:
            break
        # 仅收水平范围与图注对齐的行（缩进与图注一致才属于图注块）
        if line["x0"] < caption["x0"] - 8 or line["x1"] > caption["x1"] + 8:
            break
        bottom = max(bottom, line["bottom"])
        prev_bottom = line["bottom"]
    return x0, top, x1, bottom


def extract_pdf_images(pdf: Path, images_root: Path) -> list[dict[str, Any]]:
    """提取单篇 PDF 中的图注图片，返回清单条目。"""
    stem = sanitize_filename(pdf.stem)
    folder = images_root / stem
    folder.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    used_numbers: set[str] = set()

    with pdfplumber.open(str(pdf)) as source:
        for page_number, page in enumerate(source.pages, 1):
            images = [
                img for img in (page.images or [])
                if img.get("width", 0) >= MIN_WIDTH_PT
                and img.get("height", 0) >= MIN_HEIGHT_PT
                and img.get("bottom", 0) <= page.height - MARGIN_PT
                and img.get("top", 0) >= MARGIN_PT
            ]
            if not images:
                continue
            srcsize = [img.get("srcsize", (0, 0)) for img in images]
            images = [
                img for img, size in zip(images, srcsize)
                if size[0] >= MIN_PIXELS and size[1] >= MIN_PIXELS
            ]
            if not images:
                continue
            page_lines = cluster_lines(page.chars)
            caption_lines = [
                line for line in page_lines
                if CAPTION_RE.match(line["text"])
                and len(line["text"]) <= CAPTION_MAX_CHARS
                and not REFERENCE_VERB.match(line["text"])
            ]
            for caption in caption_lines:
                number = caption_number(caption["text"])
                if not number:
                    continue
                above = [
                    img for img in images
                    if img["bottom"] <= caption["top"] - 2.0
                ]
                if not above:
                    continue
                nearest = min(above, key=lambda img: caption["top"] - img["bottom"])
                gap = caption["top"] - nearest["bottom"]
                group = [
                    img for img in above
                    if caption["top"] - img["bottom"] <= max(gap, MERGE_GAP_PT)
                ]
                img_bbox = (
                    min(img["x0"] for img in group),
                    min(img["top"] for img in group),
                    max(img["x1"] for img in group),
                    max(img["bottom"] for img in group),
                )
                # 向下扩展：把图注说明块（含多行说明文字）并入渲染区域
                caption_block = collect_caption_block(page_lines, caption)
                bbox = (
                    min(img_bbox[0], caption_block[0]),
                    img_bbox[1],
                    max(img_bbox[2], caption_block[2]),
                    max(img_bbox[3], caption_block[3]),
                )
                width_pt = max(bbox[2] - bbox[0], 1.0)
                resolution = min(300, max(100, int(1400 * 72 / width_pt)))
                try:
                    cropped = page.crop(bbox)
                    pil_image = cropped.to_image(resolution=resolution)
                except Exception as exc:  # 渲染失败则跳过该图
                    print(f"    警告：{pdf.name} 第{page_number}页 {number} 渲染失败：{exc}")
                    continue
                filename = sanitize_filename(number)
                if filename in used_numbers:
                    suffix = 2
                    while f"{filename}_{suffix}" in used_numbers:
                        suffix += 1
                    filename = f"{filename}_{suffix}"
                used_numbers.add(filename)
                output_path = folder / f"{filename}.png"
                try:
                    pil_image.save(output_path)
                except Exception as exc:
                    print(f"    警告：{pdf.name} {number} 保存失败：{exc}")
                    continue
                entries.append({
                    "文献": pdf.name, "图注编号": number, "页码": page_number,
                    "图片文件": str(output_path.relative_to(images_root)),
                })
                print(f"  已提取：{output_path.relative_to(ROOT)}  ← 图注 {number}（第{page_number}页，{len(group)} 个图像对象）")
    return entries


def main() -> int:
    args = [arg for arg in sys.argv[1:] if not arg.startswith("-")]
    if args:
        target = Path(" ".join(args))
        # 兼容绝对路径、带 data/ 前缀的相对路径、或仅文件名
        pdf_path = next((candidate for candidate in (target, DATA_DIR / target) if candidate.exists()), None)
        if pdf_path is None or pdf_path.suffix.lower() != ".pdf":
            print(f"错误：找不到 PDF 文件：{target}", file=sys.stderr)
            return 3
        pdfs = [pdf_path]
    else:
        pdfs = sorted(DATA_DIR.glob("*.pdf"))
    if not pdfs:
        print(f"错误：{DATA_DIR} 中没有 PDF。", file=sys.stderr)
        return 3

    IMG_DIR.mkdir(parents=True, exist_ok=True)
    all_entries: list[dict[str, Any]] = []
    for pdf in pdfs:
        print(f"\n提取图片：{pdf.name}")
        all_entries.extend(extract_pdf_images(pdf, IMG_DIR))

    with MANIFEST.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["文献", "图注编号", "页码", "图片文件"])
        writer.writeheader()
        writer.writerows(all_entries)

    print(f"\n共提取 {len(all_entries)} 张图片，清单：{MANIFEST.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
