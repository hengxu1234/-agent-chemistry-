"""将 DeepSeek 结构化提取结果写入分篇 Excel 和总表。"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

ROOT = Path(__file__).resolve().parent
INPUT_JSON = Path(os.environ.get("LKY_OUTPUT_JSON", str(ROOT / "llm_extraction.json")))
OUTPUT_DIR = Path(os.environ.get("LKY_OUTPUT_DIR", str(ROOT / "outputs")))
SUMMARY_FILE = OUTPUT_DIR / "粮科院_隐蔽型真菌毒素文献信息.xlsx"
RUN_SUMMARY = OUTPUT_DIR / "文献处理汇总.xlsx"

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

STATUS_SOURCE_TYPES_FOR_EXCEL = {
    "explicit": "原文直接", "summarized": "上下文归纳",
    "inferred": "路径推断", "group_derived": "关系继承",
    "not_reported": "文献未报告", "insufficient_context": "上下文不足",
}


def safe_cell(value: Any) -> str | int:
    if isinstance(value, int):
        return value
    if isinstance(value, list):
        value = "；".join(str(v) for v in value) or "无"
    text = str(value if value not in (None, "") else "无")
    return text[:32700]


def format_sheet(ws, widths: list[int] | None = None) -> None:
    header_fill = PatternFill("solid", fgColor="E7E6E6")
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    if widths:
        for index, width in enumerate(widths, 1):
            ws.column_dimensions[ws.cell(1, index).column_letter].width = width
    else:
        for column in ws.columns:
            letter = column[0].column_letter
            ws.column_dimensions[letter].width = min(max(max(len(str(c.value or "")) for c in column) + 2, 14), 45)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions


def compound_row(compound: dict[str, Any], source_pdf: str) -> list[Any]:
    data = dict(compound)
    data["source_pdf"] = source_pdf
    if isinstance(data.get("relationships"), list):
        data["relationships"] = "；".join(
            f"{item.get('source', '无')} -[{item.get('relation', '无')}]-> {item.get('target', '无')}"
            for item in data["relationships"] if isinstance(item, dict)
        ) or "无"
    return [safe_cell(data.get(key, "无")) for key, _ in FIELDS]


def build_workbook(documents: list[dict[str, Any]]) -> Workbook:
    wb = Workbook()
    info = wb.active
    info.title = "毒素信息"
    info.append([label for _, label in FIELDS])
    has_rows = False
    for document in documents:
        group_sources = "；".join(document.get("source_pdfs", [document["source_pdf"]]))
        for compound in document.get("compounds", []):
            info.append(compound_row(compound, group_sources))
            has_rows = True
    if not has_rows:
        info.append(["无"] * len(FIELDS))
    format_sheet(info)

    evidence = wb.create_sheet("证据与审核")
    evidence_headers = [
        "来源文献", "毒素名称", "字段", "字段值", "原文证据", "PDF页码",
        "章节", "段落编号", "表/图位置", "信息来源类型", "置信度",
        "字段状态", "证据等级", "证据引用ID", "是否冲突", "是否建议复核",
        "证据校验", "审核状态", "审核意见",
    ]
    evidence.append(evidence_headers)
    for document in documents:
        for compound in document.get("compounds", []):
            written_fields: set[str] = set()
            for item in compound.get("evidence", []):
                metadata = compound.get("field_metadata", {}).get(item.get("field", ""), {})
                written_fields.add(str(item.get("field", "无")))
                evidence.append([
                    item.get("source_pdf", document["source_pdf"]), compound.get("toxin_name", "无"),
                    item.get("field", "无"), safe_cell(item.get("value", "无")),
                    safe_cell(item.get("quote", "无")), item.get("page", "无"),
                    item.get("section", "无"), item.get("paragraph_id", "无"),
                    item.get("location", "无"), item.get("source_type", "原文直接"),
                    item.get("confidence", metadata.get("confidence", 0.5)),
                    item.get("status", metadata.get("status", "explicit")),
                    metadata.get("evidence_level", "无"), item.get("evidence_ref", "无"),
                    "Yes" if metadata.get("conflict") else "No",
                    "Yes" if metadata.get("review_required") else "No",
                    item.get("validation", "已通过或待人工确认"),
                    compound.get("review_status", "待人工审核"), "",
                ])
            for field, metadata in compound.get("field_metadata", {}).items():
                if field in written_fields:
                    continue
                evidence.append([
                    document["source_pdf"], compound.get("toxin_name", "无"), field,
                    safe_cell(compound.get(field, "无")), "无", "无", "无", "无", "无",
                    STATUS_SOURCE_TYPES_FOR_EXCEL.get(metadata.get("status"), "无"),
                    metadata.get("confidence", 0.5), metadata.get("status", "insufficient_context"),
                    metadata.get("evidence_level", "无"), "无",
                    "Yes" if metadata.get("conflict") else "No",
                    "Yes" if metadata.get("review_required") else "No", "待人工复核",
                    compound.get("review_status", "待人工审核"), "",
                ])
    if evidence.max_row == 1:
        evidence.append(["无"] * len(evidence_headers))
    format_sheet(evidence, [42, 30, 26, 35, 80, 12, 30, 12, 28, 18, 10, 18, 10, 20, 12, 14, 22, 18, 35])

    document_sheet = wb.create_sheet("文献信息")
    document_sheet.append([
        "主文献文件名", "同组处理文件", "文献标题", "总页数", "结构化段落数", "结构化表格数", "模型", "提示词来源",
        "毒素记录数", "处理状态", "处理警告", "文件SHA256",
    ])
    for document in documents:
        document_sheet.append([
            document["source_pdf"],
            "；".join(document.get("source_pdfs", [document["source_pdf"]])),
            document.get("document_title", "无"),
            document.get("page_count", "无"), document.get("paragraph_count", "无"),
            document.get("table_count", 0),
            document.get("model", "无"), document.get("prompt_source", "无"),
            len(document.get("compounds", [])), document.get("processing_status", "无"),
            safe_cell(document.get("processing_warnings", [])),
            document.get("source_sha256", "无"),
        ])
    format_sheet(document_sheet, [45, 80, 75, 10, 14, 14, 18, 32, 14, 22, 60, 68])
    return wb


def verify_workbook(path: Path) -> None:
    wb = load_workbook(path, read_only=True, data_only=False)
    required = {"毒素信息", "证据与审核", "文献信息"}
    if not required.issubset(wb.sheetnames):
        raise RuntimeError(f"{path.name} 缺少工作表：{required - set(wb.sheetnames)}")
    if wb["毒素信息"].max_column != len(FIELDS):
        raise RuntimeError(f"{path.name} 字段数不正确")


def save_with_fallback(workbook: Workbook, preferred: Path) -> Path:
    """保存工作簿；目标被 Excel 占用时自动另存，避免流程整体失败。"""
    try:
        workbook.save(preferred)
        return preferred
    except PermissionError:
        for index in range(1, 100):
            suffix = "_new" if index == 1 else f"_new{index}"
            candidate = preferred.with_name(f"{preferred.stem}{suffix}{preferred.suffix}")
            try:
                workbook.save(candidate)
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
    output_paths: list[Path] = []
    per_document_outputs: dict[str, str] = {}
    for document in documents:
        path = OUTPUT_DIR / f"{Path(document['source_pdf']).stem}.xlsx"
        actual_path = save_with_fallback(build_workbook([document]), path)
        output_paths.append(actual_path)
        per_document_outputs[document["source_pdf"]] = actual_path.name
        print(f"已生成：{actual_path}（{len(document.get('compounds', []))} 条毒素记录）")
    actual_summary = save_with_fallback(build_workbook(documents), SUMMARY_FILE)
    output_paths.append(actual_summary)

    summary = Workbook()
    ws = summary.active
    ws.title = "处理汇总"
    ws.append(["主文献文件名", "同组处理文件", "标题", "总页数", "结构化段落数", "结构化表格数", "模型", "毒素记录数", "处理状态", "处理警告", "输出文件"])
    for document in documents:
        ws.append([
            document["source_pdf"],
            "；".join(document.get("source_pdfs", [document["source_pdf"]])),
            document.get("document_title", "无"),
            document.get("page_count", "无"), document.get("paragraph_count", "无"),
            document.get("table_count", 0),
            document.get("model", "无"), len(document.get("compounds", [])),
            document.get("processing_status", "无"), safe_cell(document.get("processing_warnings", [])),
            per_document_outputs[document["source_pdf"]],
        ])
    format_sheet(ws, [45, 80, 75, 10, 14, 14, 18, 16, 22, 60, 48])
    actual_run_summary = save_with_fallback(summary, RUN_SUMMARY)
    output_paths.append(actual_run_summary)
    for path in output_paths:
        verify_workbook(path) if path != actual_run_summary else load_workbook(path, read_only=True)
    print(f"已生成总表：{actual_summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
