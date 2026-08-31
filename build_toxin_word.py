# -*- coding: utf-8 -*-
"""将 DeepSeek 结构化提取结果生成为 Word 报告（outputs/粮科院_隐蔽型真菌毒素文献信息.docx）。

读取 llm_extraction.json（由 extract_masked_mycotoxins.py 生成），输出：
- 报告摘要（处理规模统计）
- 每篇文献一节：文献信息表 + 每条毒素记录的字段表 + 证据明细表
- 附录：处理警告

用法：python build_toxin_word.py
依赖：python-docx（中文字体需设置 eastAsia）
"""
from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

ROOT = Path(__file__).resolve().parent
INPUT_JSON = Path(os.environ.get("LKY_OUTPUT_JSON", str(ROOT / "llm_extraction.json")))
OUTPUT_DIR = Path(os.environ.get("LKY_OUTPUT_DIR", str(ROOT / "outputs")))
WORD_FILE = OUTPUT_DIR / "粮科院_隐蔽型真菌毒素文献信息.docx"

HEI = "黑体"
SONG = "宋体"
GRAY = RGBColor(0x44, 0x44, 0x41)
BLUE = RGBColor(0x1E, 0x4F, 0xA8)

FIELDS = [
    ("toxin_name", "毒素名称"), ("aliases", "别名/缩写"),
    ("canonical_key", "规范物质键"), ("result_reused", "是否复用规范结果"),
    ("reused_from", "规范结果复用来源"), ("relationships", "物质关系"),
    ("molecular_formula", "分子式"), ("chemical_structure", "化学结构式"),
    ("physicochemical_properties", "理化相关属性"), ("toxic_effects", "毒性效应"),
    ("precursor_exact_mz", "一级质谱：母离子精确m/z"),
    ("scan_parameters", "一级质谱：扫描参数"),
    ("full_scan_features", "一级质谱：全扫描图谱特征"),
    ("extracted_ion_information", "一级质谱：提取离子信息"),
    ("fragment_ions", "二级质谱：特征碎片离子"),
    ("fragmentation_sites", "二级质谱：主要碎裂位点"),
    ("collision_energy", "二级质谱：碰撞能"),
    ("ms2_spectrum_present", "是否有二级谱图"),
    ("ms2_spectrum_location", "二级谱图位置"),
    ("metabolic_pathway", "代谢路径"), ("reaction_type", "反应类型"),
    ("reaction_conditions", "反应条件"), ("catalyst", "催化物质"),
    ("reaction_steps", "反应步数"), ("conversion_conditions", "转化条件"),
    ("intermediates", "中间产物"),
    ("metabolic_diagram_present", "是否有代谢路径图"),
    ("metabolic_diagram_location", "代谢路径图位置"),
    ("source_pdf", "来源文献"), ("review_status", "审核状态"),
    ("review_notes", "审核备注"),
]

STATUS_LABELS = {
    "explicit": "原文直接", "summarized": "上下文归纳",
    "inferred": "路径推断", "group_derived": "关系继承",
    "not_reported": "文献未报告", "insufficient_context": "上下文不足",
}

IMG_DIR = OUTPUT_DIR / "images"


def set_run(run, name=SONG, size=10.5, bold=False, color=None):
    run.font.name = name
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    run.font.size = Pt(size)
    run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color


def para(doc, text, size=10.5, bold=False, name=SONG, align=None,
         space_after=4, color=None, indent=False):
    p = doc.add_paragraph()
    if align is not None:
        p.alignment = align
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.28
    if indent:
        p.paragraph_format.first_line_indent = Pt(21)
    r = p.add_run(text)
    set_run(r, name=name, size=size, bold=bold, color=color)
    return p


def heading(doc, text, size=14, space_before=10, color=None):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(space_before)
    p.paragraph_format.space_after = Pt(5)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    set_run(r, name=HEI, size=size, bold=True, color=color)
    return p


def shade_cell(cell, fill="E7E6E6"):
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), fill)
    cell._tc.get_or_add_tcPr().append(shd)


def add_table(doc, headers, rows, widths=None, font_size=9, header_fill="E7E6E6"):
    t = doc.add_table(rows=1 + len(rows), cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for j, h in enumerate(headers):
        cell = t.cell(0, j)
        cell.text = ""
        r = cell.paragraphs[0].add_run(h)
        set_run(r, name=HEI, size=font_size, bold=True)
        shade_cell(cell, header_fill)
    for i, row in enumerate(rows, 1):
        for j, value in enumerate(row):
            cell = t.cell(i, j)
            cell.text = ""
            r = cell.paragraphs[0].add_run(str(value))
            set_run(r, size=font_size)
    if widths:
        # 列级设置列宽（比逐单元格设置快得多），并同步表头单元格
        for j, w in enumerate(widths):
            t.columns[j].width = Cm(w)
            t.cell(0, j).width = Cm(w)
    for row in t.rows:
        for cell in row.cells:
            cell.paragraphs[0].paragraph_format.space_after = Pt(1)
            cell.paragraphs[0].paragraph_format.line_spacing = 1.1
    return t


def safe(value: Any) -> str:
    if isinstance(value, list):
        parts = []
        for v in value:
            if isinstance(v, dict):
                parts.append(
                    f"{v.get('source', '无')} -[{v.get('relation', '无')}]-> {v.get('target', '无')}"
                )
            else:
                parts.append(str(v))
        value = "；".join(parts)
    text = str(value if value not in (None, "") else "无")
    return text


def image_hint(pdf_name: str, location: str) -> str:
    """若提取脚本已产出对应编号图片，在字段后附加文件路径提示。"""
    stem = Path(pdf_name).stem
    folder = IMG_DIR / stem
    if not folder.exists():
        return ""
    number = re_number(location)
    if not number:
        return ""
    candidates = list(folder.glob(f"{number}.*"))
    if candidates:
        return f"（已提取：images/{stem}/{candidates[0].name}）"
    return ""


def re_number(text: str) -> str:
    """从 'Figure 2.' / 'Scheme 1' 等位置文本中提取编号 token。"""
    import re
    match = re.search(r"(?:figure|fig\.?|scheme)\s*[sS]?\d+", str(text), re.I)
    return match.group(0).replace(".", "") if match else ""


def build_document(documents: list[dict[str, Any]]) -> Document:
    doc = Document()
    sec = doc.sections[0]
    sec.top_margin = sec.bottom_margin = Cm(2.0)
    sec.left_margin = sec.right_margin = Cm(2.2)
    normal = doc.styles["Normal"]
    normal.font.name = SONG
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), SONG)
    normal.font.size = Pt(10.5)

    # 标题区
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(2)
    r = p.add_run("粮科院隐蔽型真菌毒素文献信息")
    set_run(r, name=HEI, size=18, bold=True)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(6)
    r = p.add_run("——智能提取系统结构化输出报告")
    set_run(r, name=HEI, size=13, bold=True, color=BLUE)

    total_records = sum(len(d.get("compounds", [])) for d in documents)
    total_evidence = sum(
        len(c.get("evidence", [])) for d in documents for c in d.get("compounds", [])
    )
    total_pages = sum(int(d.get("page_count", 0)) for d in documents)
    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    meta.paragraph_format.space_after = Pt(10)
    r = meta.add_run(
        f"生成日期：{date.today().isoformat()}    文献组：{len(documents)} 个    毒素记录：{total_records} 条    "
        f"证据条目：{total_evidence} 条    页数合计：{total_pages} 页"
    )
    set_run(r, size=9.5, color=GRAY)

    # 摘要
    heading(doc, "一、报告摘要", size=14)
    para(doc,
         f"本报告汇总了智能提取系统对 {len(documents)} 个文献组（{total_pages} 页 PDF）的自动化抽取结果："
         f"共输出 {total_records} 条隐蔽型真菌毒素（masked mycotoxins）及代谢物记录、{total_evidence} 条可追溯证据。"
         "每条字段均标注页码、章节、段落、表/图位置、来源类型与置信度，可在证据明细中逐字段核验。"
         "代谢路径图等图片已按文章编号提取至 outputs/images/ 目录（详见各文献图片清单）。",
         indent=True)

    # 每篇文献
    for doc_index, document in enumerate(documents, 1):
        heading(doc, f"二、文献组 {doc_index}：{safe(document.get('document_title', '无'))}",
                size=15, space_before=14, color=BLUE)
        sources = "；".join(document.get("source_pdfs", [document.get("source_pdf", "无")]))
        review_counts = {"建议复核": 0, "待人工审核": 0}
        compounds = document.get("compounds", [])
        for compound in compounds:
            status = str(compound.get("review_status", ""))
            if "复核" in status:
                review_counts["建议复核"] += 1
            elif "审核" in status:
                review_counts["待人工审核"] += 1
        add_table(doc,
                  ["项目", "内容"],
                  [
                      ["主文献文件", safe(document.get("source_pdf", "无"))],
                      ["同组处理文件", sources],
                      ["文献标题", safe(document.get("document_title", "无"))],
                      ["规模", f"{document.get('page_count', '无')} 页 / {document.get('paragraph_count', '无')} 段 / {document.get('table_count', 0)} 个表格"],
                      ["模型", safe(document.get("model", "无"))],
                      ["记录数", f"{len(compounds)} 条毒素记录（建议复核 {review_counts['建议复核']} 条）"],
                      ["处理状态", safe(document.get("processing_status", "无"))],
                  ],
                  widths=[3.4, 12.6], font_size=9.5)

        img_files = list((IMG_DIR / Path(document["source_pdf"]).stem).glob("*.*")) if (
            IMG_DIR / Path(document["source_pdf"]).stem).exists() else []
        if img_files:
            para(doc, f"已提取图片 {len(img_files)} 张：{', '.join(sorted(f.name for f in img_files))}",
                 size=9.5, color=GRAY, space_after=6)

        for compound_index, compound in enumerate(compounds, 1):
            name = safe(compound.get("toxin_name", "无"))
            heading(doc, f"{doc_index}.{compound_index}  {name}", size=12, space_before=8)
            rows = []
            for key, label in FIELDS:
                if key == "source_pdf":
                    continue
                value = safe(compound.get(key))
                hint = image_hint(document["source_pdf"], str(compound.get(key, ""))) or ""
                rows.append([label, value + hint])
            add_table(doc, ["字段", "内容"], rows, widths=[3.6, 12.4], font_size=9)

            evidence = compound.get("evidence", [])
            if evidence:
                heading(doc, f"{doc_index}.{compound_index} 证据明细", size=11, space_before=6)
                rows = []
                for item in evidence:
                    metadata = compound.get("field_metadata", {}).get(item.get("field", ""), {})
                    status = item.get("status", metadata.get("status", "explicit"))
                    rows.append([
                        item.get("field", "无"),
                        safe(item.get("quote", "无")),
                        item.get("page", "无"),
                        item.get("location", "无"),
                        STATUS_LABELS.get(str(item.get("source_type", "")), str(item.get("source_type", "无"))),
                        metadata.get("confidence", "无"),
                        STATUS_LABELS.get(str(status), str(status)),
                        "是" if metadata.get("review_required") else "",
                    ])
                add_table(doc,
                          ["字段", "原文证据", "页码", "表/图位置", "来源类型", "置信度", "状态", "建议复核"],
                          rows, widths=[2.6, 5.2, 1.0, 2.0, 1.7, 1.2, 1.4, 1.4], font_size=8.5)

    # 附录：处理警告
    warnings = []
    for document in documents:
        for w in document.get("processing_warnings", []):
            warnings.append(f"{document.get('source_pdf', '无')}：{w}")
    if warnings:
        heading(doc, "附录：处理警告", size=13)
        for w in warnings:
            para(doc, f"· {w}", size=9.5, color=GRAY)

    para(doc, "", size=6)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("—— 报告完 ——")
    set_run(r, size=9, color=GRAY)
    return doc


def save_with_fallback(doc: Document, preferred: Path) -> Path:
    try:
        doc.save(preferred)
        return preferred
    except PermissionError:
        for index in range(1, 100):
            suffix = "_new" if index == 1 else f"_new{index}"
            candidate = preferred.with_name(f"{preferred.stem}{suffix}{preferred.suffix}")
            try:
                doc.save(candidate)
                print(f"警告：{preferred.name} 正被占用，已另存为 {candidate.name}")
                return candidate
            except PermissionError:
                continue
        raise RuntimeError(f"无法保存 {preferred.name}：目标及备用文件均被占用")


def main() -> int:
    payload = json.loads(INPUT_JSON.read_text(encoding="utf-8"))
    documents = payload.get("documents", [])
    if not documents:
        raise RuntimeError("大模型提取结果中没有文献记录")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    doc = build_document(documents)
    actual = save_with_fallback(doc, WORD_FILE)
    print(f"已生成 Word 报告：{actual}（{len(documents)} 个文献组，"
          f"{sum(len(d.get('compounds', [])) for d in documents)} 条毒素记录）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
