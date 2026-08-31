"""解析 PDF 文本、调用 DeepSeek，并输出可追溯的结构化提取结果。

流程：相关 PDF 运行时分组 -> 各自解析正文/表格/图注 -> 多路候选召回 -> 物质中心 Context Pack
     -> 单物质一次精简 JSON 抽取 -> 按需补查 -> 证据校验 -> llm_extraction.json

只解析 PDF 内嵌文本，不提取或发送图片。API 请求和文献进度均缓存，
中断后重新运行 run_all.py 会从缓存继续。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import random
import re
import socket
import ssl
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from collections import Counter
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import pdfplumber
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("LKY_DATA_DIR", str(ROOT / "data")))
PROMPT_FILE = ROOT / "promote.txt"
OUTPUT_JSON = Path(os.environ.get("LKY_OUTPUT_JSON", str(ROOT / "llm_extraction.json")))
CONFIG_FILE = ROOT / "config.json"
CACHE_DIR = ROOT / ".cache"
FAILED_TASKS_FILE = CACHE_DIR / "failed_tasks.json"
STRUCTURED_DIR = CACHE_DIR / "structured"
REQUEST_CACHE_DIR = CACHE_DIR / "deepseek"
PROGRESS_DIR = CACHE_DIR / "progress"
PARSER_VERSION = "structured-v10-context-blocks"
PIPELINE_VERSION = "full-catalog-context-pack-v6"

DEFAULTS: dict[str, Any] = {
    "api_key": "",
    "model": "deepseek-chat",
    "base_url": "https://api.deepseek.com",
    "timeout": 120,
    "input_chars": 7500,
    "discovery_input_chars": 18000,
    "max_output_tokens": 8192,
    "max_passage_batches": 2,
    "max_discovery_batches": 5,
    "context_blocks": 10,
    "context_block_chars": 2200,
    "supplement_context_blocks": 6,
    "concurrency": 3,
    "request_retries": 3,
    "document_retries": 2,
}

STRING_FIELDS = [
    "toxin_name", "molecular_formula", "chemical_structure",
    "physicochemical_properties", "toxic_effects", "precursor_exact_mz",
    "scan_parameters", "full_scan_features", "extracted_ion_information",
    "fragment_ions", "fragmentation_sites", "collision_energy",
    "ms2_spectrum_present", "ms2_spectrum_location", "metabolic_pathway",
    "reaction_type", "reaction_conditions", "catalyst", "reaction_steps",
    "conversion_conditions", "intermediates", "metabolic_diagram_present",
    "metabolic_diagram_location",
]

FIELD_LABELS = {
    "toxin_name": "毒素名称", "molecular_formula": "分子式",
    "chemical_structure": "化学结构式", "physicochemical_properties": "理化相关属性",
    "toxic_effects": "毒性效应", "precursor_exact_mz": "一级质谱：母离子精确m/z",
    "scan_parameters": "一级质谱：扫描参数", "full_scan_features": "一级质谱：全扫描图谱特征",
    "extracted_ion_information": "一级质谱：提取离子信息",
    "fragment_ions": "二级质谱：特征碎片离子", "fragmentation_sites": "二级质谱：主要碎裂位点",
    "collision_energy": "二级质谱：碰撞能", "ms2_spectrum_present": "二级谱图证据",
    "ms2_spectrum_location": "二级谱图位置", "metabolic_pathway": "代谢路径",
    "reaction_type": "反应类型", "reaction_conditions": "反应条件",
    "catalyst": "催化物质", "reaction_steps": "反应步数",
    "conversion_conditions": "转化条件", "intermediates": "中间产物",
    "metabolic_diagram_present": "是否有代谢路径图",
    "metabolic_diagram_location": "代谢路径图位置",
}

DISCOVERY_PATTERN = re.compile(
    r"metabolite|biotransform|glucos|glycos|conjugat|adduct|thiol|cystein|"
    r"glutathione|acetyl|malonyl|hydrox|feruloyl|compound\s+[0-9]+|"
    r"identified|identification|annotat|putative|product ion|chemical\s*formula|"
    r"sum\s*formula|peak\s*no\.?|retention\s*time",
    re.I,
)

TABLE_DATA_PATTERN = re.compile(
    r"chemical\s*formula|sum\s*formula|putative\s*metabolite|peak\s*no\.?|"
    r"retention\s*time.{0,80}(?:m/z|ion\s*species)|(?:m/z|ion\s*species).{0,80}retention\s*time",
    re.I,
)

SECTION_NAMES = re.compile(
    r"^(abstract|introduction|background|materials? and methods?|experimental|results?(?: and discussion)?|discussion|conclusions?|acknowledg|references?|bibliography|supporting information)\b",
    re.I,
)
CAPTION_PATTERN = re.compile(r"^(fig(?:ure)?\.?|table|scheme)\s*[sS]?\d+", re.I)
REFERENCE_SECTION = re.compile(r"^(references?|bibliography)", re.I)
METABOLIC_DIAGRAM_PATTERN = re.compile(
    r"(?:metabolic|metabolism|biotransformation).{0,60}(?:pathways?|scheme)|"
    r"(?:reaction|transformation)\s+scheme|"
    r"scheme.{0,80}(?:metabol|biotransform|reaction|conversion)|"
    r"(?:pathways?|reaction).{0,80}(?:Figure|Fig\.|Scheme)",
    re.I,
)

SUPPLEMENT_MARKER = re.compile(
    r"(?:[-_\s(]*(?:supporting|supplementary)\s*"
    r"(?:information|materials?|data|files?)?(?:\s*\d+)?[)\s_-]*)$",
    re.I,
)


class ResponseTruncatedError(RuntimeError):
    """模型输出达到上限。"""


class InputTooLongError(RuntimeError):
    """服务端判定输入或上下文过长。"""


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    raw: dict[str, Any] = {}
    if CONFIG_FILE.exists():
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        cfg.update(raw)
    if "input_chars" not in raw and "chunk_chars" in raw:
        cfg["input_chars"] = raw["chunk_chars"]
    env_map = {
        "DEEPSEEK_API_KEY": "api_key", "DEEPSEEK_MODEL": "model",
        "DEEPSEEK_BASE_URL": "base_url", "DEEPSEEK_TIMEOUT": "timeout",
        "DEEPSEEK_INPUT_CHARS": "input_chars",
        "DEEPSEEK_DISCOVERY_INPUT_CHARS": "discovery_input_chars",
    }
    for env_name, key in env_map.items():
        if os.getenv(env_name):
            cfg[key] = os.getenv(env_name)
    for key in (
        "timeout", "input_chars", "discovery_input_chars", "max_output_tokens", "max_passage_batches",
        "max_discovery_batches", "context_blocks", "context_block_chars", "supplement_context_blocks", "concurrency",
        "request_retries", "document_retries",
    ):
        cfg[key] = int(cfg[key])
    cfg["base_url"] = str(cfg["base_url"]).rstrip("/")
    return cfg


def load_prompt() -> str:
    """读取 promote.txt 中“提示词：”后的完整内容。"""
    text = PROMPT_FILE.read_text(encoding="utf-8-sig")
    if "提示词：" in text:
        text = text.split("提示词：", 1)[1]
    prompt = text.strip()
    if not prompt:
        raise ValueError("promote.txt 中没有有效提示词内容")
    return prompt


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def clean_table_cell(value: Any) -> str:
    text = str(value or "").replace("\n", " ").replace("|", "\\|")
    return re.sub(r"\s+", " ", text).strip()


def table_rows_to_markdown(title: str, rows: list[list[Any]]) -> str:
    """把不规则表格统一为紧凑 Markdown，保留原始列关系。"""
    cleaned = [[clean_table_cell(cell) for cell in row] for row in rows]
    cleaned = [row for row in cleaned if any(row)]
    if not cleaned:
        return ""
    column_count = min(16, max(len(row) for row in cleaned))
    normalized = [(row + [""] * column_count)[:column_count] for row in cleaned]
    header = [f"Column {index}" for index in range(1, column_count + 1)]
    lines = [f"[TABLE] {title}", "| " + " | ".join(header) + " |", "| " + " | ".join(["---"] * column_count) + " |"]
    lines.extend("| " + " | ".join(row) + " |" for row in normalized)
    return "\n".join(lines)


def merge_formula_subscript_lines(lines: list[str]) -> list[str]:
    """合并 PDF 中被拆到下一行的化学式下标，例如 C H O + 22 32 8。"""
    merged: list[str] = []
    for line in lines:
        stripped = line.strip()
        numbers = re.fullmatch(r"\d+(?:\s+\d+){1,5}", stripped)
        if numbers and merged:
            skeletons = list(re.finditer(r"\b(?:[A-Z][a-z]?\s+){1,5}[A-Z][a-z]?\b", merged[-1]))
            if skeletons:
                skeleton = skeletons[-1]
                elements = re.findall(r"[A-Z][a-z]?", skeleton.group(0))
                subscripts = stripped.split()
                if len(elements) == len(subscripts):
                    formula = "".join(element + subscript for element, subscript in zip(elements, subscripts))
                    merged[-1] = merged[-1][:skeleton.start()] + formula + merged[-1][skeleton.end():]
                    continue
        merged.append(line)
    return merged


def layout_table_blocks(page: Any, page_number: int) -> list[dict[str, Any]]:
    """对无边框科学表格使用保留版式的文本通道。"""
    layout = page.extract_text(layout=True) or ""
    lines = layout.splitlines()
    starts = [index for index, line in enumerate(lines) if re.match(r"^\s*Table\s+[A-Za-z]?\d+\.", line, re.I)]
    blocks: list[dict[str, Any]] = []
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        raw = lines[start:end]
        title_parts: list[str] = []
        data_start = 1
        for index, line in enumerate(raw):
            if TABLE_DATA_PATTERN.search(line):
                data_start = index
                break
            if line.strip():
                title_parts.append(line.strip())
        data_lines: list[str] = []
        for line in raw[data_start:]:
            stripped = line.strip()
            if data_lines and (
                stripped.startswith("*")
                or re.match(r"^[a-z]Samples?\b", stripped)
                or re.match(r"^(RESULTS|DISCUSSION|CONCLUSION)\b", stripped, re.I)
            ):
                break
            if stripped:
                data_lines.append(line.rstrip())
        data_lines = merge_formula_subscript_lines(data_lines)
        rows = [re.split(r"\s{2,}", line.strip()) for line in data_lines]
        if len(rows) < 2:
            continue
        title = " ".join(title_parts)[:500] or f"Table（PDF第{page_number}页）"
        markdown = table_rows_to_markdown(title, rows)
        if markdown:
            label_match = re.search(r"\bTable\s+[A-Za-z]?\d+", title, re.I)
            blocks.append({
                "title": title,
                "label": label_match.group(0) if label_match else f"Table@page{page_number}",
                "markdown": markdown,
                "rows": rows,
            })
    return blocks


def extract_pdf_tables(pdf: Path) -> dict[int, list[dict[str, Any]]]:
    """表格专用通道：优先版式表格，常规有框表格使用网格抽取。"""
    by_page: dict[int, list[dict[str, Any]]] = {}
    with pdfplumber.open(str(pdf)) as source:
        for page_number, page in enumerate(source.pages, 1):
            blocks = layout_table_blocks(page, page_number)
            if not blocks:
                for table_index, rows in enumerate(page.extract_tables() or [], 1):
                    if len(rows) < 2 or max((len(row) for row in rows), default=0) < 2:
                        continue
                    title = f"Table {table_index}（PDF第{page_number}页）"
                    markdown = table_rows_to_markdown(title, rows)
                    if markdown:
                        blocks.append({
                            "title": title, "label": f"Table {table_index}",
                            "markdown": markdown, "rows": rows,
                        })
            if blocks:
                by_page[page_number] = blocks
    return by_page


def split_markdown_table(markdown: str, limit: int = 6000) -> list[str]:
    """按完整 Markdown 行拆分大型表格，并在每块重复表头。"""
    lines = markdown.splitlines()
    if len(markdown) <= limit or len(lines) <= 4:
        return [markdown]
    header = lines[:3]
    chunks: list[str] = []
    current = list(header)
    size = sum(len(line) + 1 for line in current)
    for row in lines[3:]:
        if len(current) > len(header) and size + len(row) + 1 > limit:
            chunks.append("\n".join(current))
            current = list(header)
            size = sum(len(line) + 1 for line in current)
        current.append(row)
        size += len(row) + 1
    if len(current) > len(header):
        chunks.append("\n".join(current))
    return chunks


def normalized_margin_line(line: str) -> str:
    line = re.sub(r"\d+", "#", line.strip().lower())
    return re.sub(r"\s+", " ", line)


def is_heading(line: str) -> bool:
    text = line.strip().strip("•")
    if not text or len(text) > 120:
        return False
    section_candidate = text.lstrip("■ ").rstrip(":").strip()
    if SECTION_NAMES.fullmatch(section_candidate):
        return True
    # 只接受“1. Title”或“1.2 Title”，避免把参考文献序号和行号识别为章节。
    if re.match(r"^(?:\d+\.|\d+(?:\.\d+)+)\s+[A-Z][^.!?]{1,100}$", text):
        return True
    letters = [char for char in text if char.isalpha()]
    return (
        len(letters) >= 6 and len(letters) / max(len(text), 1) >= 0.5
        and text.upper() == text and not re.search(r"[.!?;:]$", text)
    )


def split_page_into_paragraphs(lines: list[str], section: str) -> tuple[list[dict[str, str]], str]:
    """把页面行重建为标题、正文段落、表/图注；单段最长约 1400 字。"""
    result: list[dict[str, str]] = []
    buffer: list[str] = []

    def flush(kind: str = "paragraph") -> None:
        nonlocal buffer
        text = re.sub(r"\s+", " ", " ".join(buffer)).strip()
        if text:
            for start in range(0, len(text), 1400):
                result.append({"section": section, "type": kind, "text": text[start:start + 1400]})
        buffer = []

    for raw in lines:
        line = re.sub(r"[ \t]+", " ", raw).strip()
        if not line:
            flush()
            continue
        inline_abstract = re.match(r"^ABSTRACT\s*:\s*(.+)$", line, re.I)
        if inline_abstract:
            flush()
            section = "ABSTRACT"
            result.append({"section": section, "type": "heading", "text": section})
            buffer.append(inline_abstract.group(1))
            continue
        if is_heading(line):
            flush()
            section = line.lstrip("■ ").rstrip(":").strip()
            result.append({"section": section, "type": "heading", "text": line})
            continue
        if CAPTION_PATTERN.match(line):
            flush()
            result.append({"section": section, "type": "caption", "text": line})
            continue
        if buffer and buffer[-1].endswith("-") and re.match(r"^[a-z]", line):
            buffer[-1] = buffer[-1][:-1] + line
        else:
            buffer.append(line)
        joined_len = sum(len(value) for value in buffer)
        if joined_len >= 900 or (joined_len >= 180 and re.search(r"[.!?。！？][\]\)]?$", line)):
            flush()
    flush()
    return result, section


def parse_pdf_structured(pdf: Path) -> dict[str, Any]:
    """解析 PDF 为带页码、章节、段落编号的中间文档，并按文件哈希缓存。"""
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    cache_path = STRUCTURED_DIR / f"{sha}.json"
    if cache_path.exists():
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("parser_version") == PARSER_VERSION:
            print(f"  使用结构化文本缓存：{pdf.name}")
            return cached
    reader = PdfReader(str(pdf))
    raw_pages = [(page.extract_text() or "").replace("\u00ad", "").splitlines() for page in reader.pages]
    if not any(any(line.strip() for line in lines) for lines in raw_pages):
        raise ValueError(f"{pdf.name} 没有可提取文本，可能是扫描版 PDF")
    margin_counter: Counter[str] = Counter()
    for lines in raw_pages:
        nonempty = [line for line in lines if line.strip()]
        for line in nonempty[:2] + nonempty[-2:]:
            normalized = normalized_margin_line(line)
            if 3 <= len(normalized) <= 160:
                margin_counter[normalized] += 1
    threshold = max(3, int(len(raw_pages) * 0.35))
    repeated_margins = {line for line, count in margin_counter.items() if count >= threshold}
    table_blocks = extract_pdf_tables(pdf)
    paragraphs: list[dict[str, Any]] = []
    section = "Document"
    paragraph_id = 1
    for page_number, lines in enumerate(raw_pages, 1):
        cleaned = [line for line in lines if normalized_margin_line(line) not in repeated_margins]
        page_parts, section = split_page_into_paragraphs(cleaned, section)
        for part in page_parts:
            part.update({"paragraph_id": paragraph_id, "page": page_number})
            paragraphs.append(part)
            paragraph_id += 1
        for table in table_blocks.get(page_number, []):
            for chunk_index, markdown in enumerate(split_markdown_table(table["markdown"]), 1):
                label = table["label"]
                location = label if chunk_index == 1 else f"{label}（续{chunk_index}）"
                paragraphs.append({
                    "text": markdown,
                    "section": section,
                    "type": "table",
                    "location": location,
                    "table_rows": table.get("rows", []) if chunk_index == 1 else [],
                    "paragraph_id": paragraph_id,
                    "page": page_number,
                })
                paragraph_id += 1
    for paragraph in paragraphs:
        prefix = "table" if paragraph["type"] == "table" else "caption" if paragraph["type"] == "caption" else "chunk"
        paragraph["chunk_id"] = f"{prefix}_{paragraph['paragraph_id']}"
    first_text = next((p["text"] for p in paragraphs if p["type"] == "paragraph"), pdf.stem)
    document = {
        "parser_version": PARSER_VERSION, "source_pdf": pdf.name,
        "source_sha256": sha, "page_count": len(raw_pages),
        "title_hint": first_text[:300], "paragraphs": paragraphs,
        "table_count": sum(len(value) for value in table_blocks.values()),
    }
    atomic_write_json(cache_path, document)
    print(
        f"  已结构化解析：{len(raw_pages)} 页，{len(paragraphs)} 个正文/图表块，"
        f"其中表格 {document['table_count']} 个"
    )
    return document


def supplementary_base(stem: str) -> tuple[str, bool]:
    """返回去除补充材料标识后的文件名；只识别通用 SI/Supporting 标识。"""
    cleaned = SUPPLEMENT_MARKER.sub("", stem).strip(" -_()")
    return cleaned, cleaned != stem.strip(" -_()")


def normalized_filename_prefix(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKC", value).casefold())


def common_prefix_length(left: str, right: str) -> int:
    length = 0
    for a, b in zip(left, right):
        if a != b:
            break
        length += 1
    return length


def group_related_pdfs(pdfs: list[Path]) -> list[list[Path]]:
    """把正文与同前缀补充材料组成运行时处理组，不修改或合并原 PDF。"""
    ordered = sorted({pdf.resolve() for pdf in pdfs}, key=lambda path: path.name.casefold())
    mains: list[Path] = []
    supplements: list[tuple[Path, str]] = []
    for pdf in ordered:
        base, is_supplement = supplementary_base(pdf.stem)
        normalized = normalized_filename_prefix(base)
        if is_supplement:
            supplements.append((pdf, normalized))
        else:
            mains.append(pdf)

    groups: dict[Path, list[Path]] = {main: [main] for main in mains}
    standalone: list[list[Path]] = []
    for supplement, supplement_prefix in supplements:
        candidates: list[tuple[float, int, Path]] = []
        for main in mains:
            main_prefix = normalized_filename_prefix(main.stem)
            shared = common_prefix_length(supplement_prefix, main_prefix)
            shorter = max(1, min(len(supplement_prefix), len(main_prefix)))
            coverage = shared / shorter
            # 长前缀且基本一致才归组，避免标题仅开头几个词相同的文献误合并。
            if shared >= 20 and coverage >= 0.9:
                candidates.append((coverage, shared, main))
        if candidates:
            _, _, owner = max(candidates, key=lambda item: (item[0], item[1], -len(item[2].name)))
            groups[owner].append(supplement)
        else:
            standalone.append([supplement])

    result = [
        [group[0], *sorted(group[1:], key=lambda path: path.name.casefold())]
        for group in groups.values()
    ]
    result.extend(standalone)
    return sorted(result, key=lambda group: group[0].name.casefold())


def parse_pdf_group(pdfs: list[Path]) -> dict[str, Any]:
    """分别解析组内 PDF，再在内存中建立联合检索文档；不生成合并 PDF。"""
    if not pdfs:
        raise ValueError("文献组不能为空")
    parsed = [parse_pdf_structured(pdf) for pdf in pdfs]
    primary = parsed[0]
    paragraphs: list[dict[str, Any]] = []
    global_id = 1
    for source_index, source_document in enumerate(parsed, 1):
        source_pdf = str(source_document["source_pdf"])
        for original in source_document["paragraphs"]:
            block = deepcopy(original)
            local_id = str(block.get("paragraph_id", "无"))
            local_chunk = str(block.get("chunk_id", f"chunk_{local_id}"))
            block.update({
                "source_pdf": source_pdf,
                "source_document_index": source_index,
                "source_paragraph_id": local_id,
                "paragraph_id": global_id,
                "chunk_id": f"doc{source_index}_{local_chunk}",
            })
            paragraphs.append(block)
            global_id += 1

    group_signature = "\n".join(
        f"{document['source_pdf']}:{document['source_sha256']}" for document in parsed
    )
    source_sha256 = (
        str(primary["source_sha256"]) if len(parsed) == 1
        else hashlib.sha256(group_signature.encode("utf-8")).hexdigest()
    )
    return {
        "parser_version": PARSER_VERSION,
        "source_pdf": str(primary["source_pdf"]),
        "source_pdfs": [str(document["source_pdf"]) for document in parsed],
        "source_sha256": source_sha256,
        "page_count": sum(int(document.get("page_count", 0)) for document in parsed),
        "page_counts": {
            str(document["source_pdf"]): int(document.get("page_count", 0)) for document in parsed
        },
        "title_hint": str(primary.get("title_hint", "无")),
        "paragraphs": paragraphs,
        "table_count": sum(int(document.get("table_count", 0)) for document in parsed),
    }


def compact_passage(paragraph: dict[str, Any]) -> str:
    section = str(paragraph.get("section", "无"))[:80]
    location = str(paragraph.get("location", "无"))[:80]
    return (
        f"[ID={paragraph.get('chunk_id', 'chunk_' + str(paragraph['paragraph_id']))}|"
        f"DOC={paragraph.get('source_pdf', '无')}|P={paragraph['paragraph_id']}|"
        f"PAGE={paragraph['page']}|SEC={section}|"
        f"TYPE={paragraph['type']}|LOC={location}]\n{paragraph['text']}"
    )


def pack_passages(paragraphs: list[dict[str, Any]], limit: int) -> list[list[dict[str, Any]]]:
    """按完整段落装箱；任何输入批次均不超过字符硬限制。"""
    batches: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    current_size = 0
    for original in paragraphs:
        paragraph = original
        block_size = len(compact_passage(paragraph)) + 2
        if current and current_size + block_size > limit:
            batches.append(current)
            current, current_size = [], 0
        if block_size > limit:
            clipped = dict(paragraph)
            overhead = len(compact_passage({**clipped, "text": ""})) + 2
            clipped["text"] = str(clipped["text"])[:max(200, limit - overhead)]
            paragraph, block_size = clipped, len(compact_passage(clipped)) + 2
        current.append(paragraph)
        current_size += block_size
    if current:
        batches.append(current)
    return batches


def extract_json_object(content: str) -> dict[str, Any]:
    content = re.sub(r"^```(?:json)?\s*", "", content.strip())
    content = re.sub(r"\s*```$", "", content)
    try:
        value = json.loads(content)
    except json.JSONDecodeError:
        start, end = content.find("{"), content.rfind("}")
        if start < 0 or end <= start:
            raise
        value = json.loads(content[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("模型响应不是 JSON 对象")
    return value


def deepseek_request(system_prompt: str, user_text: str, api_key: str, config: dict[str, Any]) -> dict[str, Any]:
    """调用 DeepSeek；相同请求命中本地缓存，不重复计费。"""
    payload = {
        "model": config["model"],
        "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_text}],
        "response_format": {"type": "json_object"}, "temperature": 0, "stream": False,
        "max_tokens": config["max_output_tokens"],
    }
    cache_key = hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    cache_path = REQUEST_CACHE_DIR / f"{cache_key}.json"
    if cache_path.exists():
        return json.loads(cache_path.read_text(encoding="utf-8"))
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        f"{config['base_url']}/chat/completions", data=data, method="POST",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
    )
    last_error: Exception | None = None
    retries = max(1, int(config.get("request_retries", 6)))
    for attempt in range(retries):
        content = ""
        try:
            with urllib.request.urlopen(request, timeout=config["timeout"]) as response:
                body = json.loads(response.read().decode("utf-8"))
            choice = body["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ResponseTruncatedError("finish_reason=length")
            content = choice["message"]["content"]
            result = extract_json_object(content)
            atomic_write_json(cache_path, result)
            return result
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            lowered = detail.lower()
            if exc.code == 413 or (exc.code == 400 and any(word in lowered for word in ("context", "maximum", "too long", "token"))):
                raise InputTooLongError(detail[:500]) from exc
            last_error = RuntimeError(f"DeepSeek API HTTP {exc.code}: {detail[:800]}")
            if exc.code not in {408, 429, 500, 502, 503, 504}:
                break
        except (ResponseTruncatedError, InputTooLongError):
            raise
        except json.JSONDecodeError as exc:
            # 某些兼容接口可能未返回 finish_reason=length，但不完整 JSON 可据此识别。
            if content and not content.rstrip().endswith("}"):
                raise ResponseTruncatedError("响应 JSON 不完整，按输出截断处理") from exc
            last_error = exc
        except (
            urllib.error.URLError, TimeoutError, socket.timeout, ssl.SSLError,
            ConnectionError, ConnectionResetError, ConnectionAbortedError,
            http.client.RemoteDisconnected, http.client.IncompleteRead,
            http.client.HTTPException, OSError, KeyError, ValueError,
        ) as exc:
            last_error = exc
        if attempt < retries - 1:
            delay = min(8.0, (2 ** attempt) + random.uniform(0.2, 1.0))
            print(f"    网络/API请求失败，第 {attempt + 1}/{retries} 次；{delay:.1f} 秒后重试：{last_error}")
            time.sleep(delay)
    raise RuntimeError(f"DeepSeek API 调用失败：{last_error}")


def discovery_contract() -> str:
    return (
        '仅输出紧凑JSON：{"title":"标题或无","compounds":['
        '{"name":"原文名称","aliases":["同一物质的其他原文名称"],"pages":[1],'
        '"molecular_formula":"直接给出的分子式或无","precursor_exact_mz":"直接给出的母离子或无",'
        '"evidence_refs":["chunk_id"]}]}。'
        "这是文档级物质目录扫描，只收集正文、表格或图注明确研究、鉴定、制备或生成的"
        "隐蔽型真菌毒素、结合物、加合物和相关代谢物；排除试剂、仅作背景的母体毒素和参考文献名称。"
        "原文出现的不同名称、缩写、编号化合物、多峰产物和异构体必须分别输出独立对象，"
        "即使它们可能指向同一规范物质也不要在目录阶段合并；aliases仅用于建立后续复用关系。"
        "分子式和母离子只填写当前证据块直接给出的内容，不推断。不要解释，不提取其他详细字段。"
    )


def discover_batch_resilient(pdf_name: str, passages: list[dict[str, Any]], system_prompt: str, api_key: str, config: dict[str, Any], label: str) -> list[dict[str, Any]]:
    """发现任务遇到长度错误时二分；最小任务失败只警告，不终止文献。"""
    text = "\n\n".join(compact_passage(p) for p in passages)
    group_note = (
        "\n这是同一研究的主文献与补充材料文献组；请联合使用全部证据。"
        "每个块的DOC和PAGE分别表示实际来源文件及该文件内页码。"
        if " + " in pdf_name else ""
    )
    user_text = f"[TASK=DOCUMENT_CATALOG]\n文件：{pdf_name}{group_note}\n{discovery_contract()}\n\n原文：\n{text}"
    try:
        return [deepseek_request(system_prompt, user_text, api_key, config)]
    except (ResponseTruncatedError, InputTooLongError) as exc:
        if len(passages) <= 1:
            print(f"  警告：发现任务 {label} 长度降级后仍失败，已跳过：{exc}")
            return []
        midpoint = len(passages) // 2
        print(f"  发现任务 {label} 发生长度限制，自动拆成两个更小任务")
        return (
            discover_batch_resilient(pdf_name, passages[:midpoint], system_prompt, api_key, config, label + ".1")
            + discover_batch_resilient(pdf_name, passages[midpoint:], system_prompt, api_key, config, label + ".2")
        )
    except RuntimeError as exc:
        print(f"  警告：发现任务 {label} API异常，将保留进度并重试：{exc}")
        raise


def normalize_identity(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def canonicalize_compound_name(value: str) -> str:
    """仅用于内部结果复用；不同原始名称仍分别输出。"""
    text = unicodedata.normalize("NFKC", value).casefold()
    tokens = re.findall(r"[a-z]+|\d+", text)
    replacements = {"glc": "glucoside", "glucosyl": "glucoside"}
    tokens = [replacements.get(token, token) for token in tokens]
    return "".join(tokens)


def canonical_key_for(item: dict[str, Any]) -> str:
    names = [str(item.get("toxin_name", "")), *[str(v) for v in item.get("aliases", [])]]
    candidates = [canonicalize_compound_name(name) for name in names if name]
    # 保留 isomer 编号，避免不同异构体共享物质特异结果。
    return max(candidates, key=len, default=normalize_identity(str(item.get("toxin_name", ""))))


TABLE_NAME_HEADER_PATTERN = re.compile(
    r"compound|metabolite|analyte|product|identity|assignment|substance|name|名称|化合物|代谢物",
    re.I,
)
TABLE_MEASUREMENT_PATTERN = re.compile(
    r"\[M[^\]]*\]|\bm/z\b|\bRT\b|retention|ppm|accurate|exact|formula|composition|"
    r"\bC\s*\d+\s*H\s*\d+|\d+\.\d{2,}",
    re.I,
)
TRANSFORMATION_NAME_PATTERN = re.compile(
    r"metabolite|derivative|conjugate|adduct|glucos|glycos|acetyl|malonyl|hydrox|"
    r"sulfat|thiol|cystein|glutathione|feruloyl|isomer|triol|tetraol",
    re.I,
)


def plausible_table_compound_name(value: str) -> bool:
    """通用判断：只接受像名称的单元格，拒绝测量串和整行拼接文本。"""
    text = clean_table_cell(value).strip(" *;,.-")
    if not 2 <= len(text) <= 140 or not re.search(r"[A-Za-z\u4e00-\u9fff]", text):
        return False
    if TABLE_NAME_HEADER_PATTERN.fullmatch(text):
        return False
    measurement_hits = len(TABLE_MEASUREMENT_PATTERN.findall(text))
    decimal_hits = len(re.findall(r"\d+\.\d+", text))
    if measurement_hits >= 2 or decimal_hits >= 2:
        return False
    if re.fullmatch(r"(?:\[M[^\]]*\]|[A-Z][a-z]?\d*)+", text):
        return False
    return True


def infer_table_name_column(rows: list[list[Any]]) -> int | None:
    """依据表头语义确定名称列；表头不清楚时不做强行解析。"""
    for raw_row in rows[:4]:
        if not isinstance(raw_row, list):
            continue
        for index, cell in enumerate(raw_row):
            text = clean_table_cell(cell)
            if TABLE_NAME_HEADER_PATTERN.search(text) and not TABLE_MEASUREMENT_PATTERN.search(text):
                return index
        if len(raw_row) == 1:
            text = clean_table_cell(raw_row[0])
            matches = list(TABLE_NAME_HEADER_PATTERN.finditer(text))
            if matches and matches[-1].end() >= len(text) - 24:
                return -1
    return None


def table_row_compound_name(row: list[str], name_column: int | None) -> str:
    nonempty = [clean_table_cell(cell) for cell in row if clean_table_cell(cell)]
    if not nonempty:
        return ""
    candidates: list[str] = []
    if name_column is not None and name_column >= 0 and name_column < len(row):
        candidates.append(clean_table_cell(row[name_column]))
    elif name_column == -1 and len(nonempty) >= 3:
        candidates.append(nonempty[-1])
    # 无可靠表头时，只从独立单元格中选择；整行被压进一个单元格时交给目录模型处理。
    if name_column is None and len(nonempty) >= 3:
        candidates.extend([*nonempty[:2], *nonempty[-2:]])
    scored: list[tuple[int, str]] = []
    for raw in dict.fromkeys(candidates):
        name = re.sub(r"(?:\*+|[,;]\s*[a-z])+$", "", raw.strip(), flags=re.I).strip()
        if not plausible_table_compound_name(name):
            continue
        score = 30
        if TRANSFORMATION_NAME_PATTERN.search(name):
            score += 40
        score += min(20, len(re.findall(r"[A-Za-z]{2,}", name)) * 3)
        score -= len(TABLE_MEASUREMENT_PATTERN.findall(name)) * 15
        scored.append((score, name))
    return max(scored, default=(0, ""))[1]


def discover_compounds_from_tables(document: dict[str, Any]) -> list[dict[str, Any]]:
    """根据表头语义从清晰表格中发现候选；复杂表格留给全文目录模型。"""
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for block in document["paragraphs"]:
        if block.get("type") != "table":
            continue
        rows = block.get("table_rows", [])
        if not isinstance(rows, list):
            continue
        name_column = infer_table_name_column(rows)
        for raw_row in rows:
            if not isinstance(raw_row, list):
                continue
            row = [clean_table_cell(cell) for cell in raw_row]
            nonempty = [cell for cell in row if cell]
            if len(nonempty) < 2:
                continue
            row_text = " ".join(nonempty)
            if not re.search(r"C\s*\d+\s*H\s*\d+|\[M[^\]]*\].*?\d{2,4}\.\d{3,}", row_text, re.I):
                continue
            name = table_row_compound_name(row, name_column)
            # 确定性表格发现只接收带转化特征的名称；其余名称由全文目录模型判断是否为目标物质。
            if not name or not TRANSFORMATION_NAME_PATTERN.search(name):
                continue
            identity = normalize_identity(name)
            if identity in seen:
                continue
            seen.add(identity)
            found.append({
                "toxin_name": name, "aliases": [], "pages": [int(block["page"])],
                "discovery_sources": [str(block.get("location", "table"))],
                "evidence_refs": [str(block.get("chunk_id", ""))],
            })
    return found


def merge_discoveries(
    results: list[dict[str, Any]], table_discoveries: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    title = "无"
    merged: list[dict[str, Any]] = []
    combined_results = list(results)
    if table_discoveries:
        combined_results.insert(0, {"title": "无", "compounds": [
            {
                "name": item["toxin_name"], "aliases": item.get("aliases", []),
                "pages": item.get("pages", []), "evidence_refs": item.get("evidence_refs", []),
            }
            for item in table_discoveries
        ]})
    by_display_name: dict[str, dict[str, Any]] = {}
    for result in combined_results:
        candidate_title = str(result.get("title", "无") or "无").strip()
        if title == "无" and candidate_title != "无":
            title = candidate_title
        compounds = result.get("compounds", [])
        if not isinstance(compounds, list):
            continue
        for raw in compounds:
            if not isinstance(raw, dict):
                continue
            primary_name = str(raw.get("name", "")).strip()
            if not primary_name or primary_name == "无":
                continue
            aliases = [str(v).strip() for v in raw.get("aliases", []) if str(v).strip()]
            pages = [int(v) for v in raw.get("pages", []) if str(v).isdigit()]
            evidence_refs = [str(v) for v in raw.get("evidence_refs", []) if str(v)]
            basic_facts = {
                "molecular_formula": str(raw.get("molecular_formula", "无") or "无").strip(),
                "precursor_exact_mz": str(raw.get("precursor_exact_mz", "无") or "无").strip(),
                "evidence_refs": evidence_refs,
            }
            display_names = list(dict.fromkeys([primary_name, *aliases]))
            for name in display_names:
                display_key = normalize_identity(name)
                if not display_key:
                    continue
                related_names = [value for value in display_names if normalize_identity(value) != display_key]
                target = by_display_name.get(display_key)
                if target is None:
                    target = {
                        "toxin_name": name, "aliases": related_names, "pages": pages,
                        "discovery_facts": [basic_facts],
                    }
                    merged.append(target)
                    by_display_name[display_key] = target
                else:
                    target["aliases"] = list(dict.fromkeys(target["aliases"] + related_names))
                    target["pages"] = sorted(set(target["pages"] + pages))
                    if basic_facts not in target.setdefault("discovery_facts", []):
                        target["discovery_facts"].append(basic_facts)
    for item in merged:
        item["canonical_key"] = canonical_key_for(item)
    return title, merged


def select_discovery_passages(document: dict[str, Any], config: dict[str, Any]) -> list[dict[str, Any]]:
    """生成覆盖全部非参考文献内容的紧凑目录视图，控制文档级调用上限。"""
    paragraphs = [
        dict(paragraph) for paragraph in document["paragraphs"]
        if not REFERENCE_SECTION.match(str(paragraph.get("section", "")))
    ]
    if not paragraphs:
        return []
    total_budget = int(config["discovery_input_chars"]) * int(config["max_discovery_batches"])
    # 首轮仅做物质目录，长正文保留首尾，表格和图注获得更高文本预算。
    limits = {"table": 5000, "caption": 1800, "paragraph": 1400}
    compacted: list[dict[str, Any]] = []
    for paragraph in paragraphs:
        text = str(paragraph.get("text", ""))
        limit = limits.get(str(paragraph.get("type", "paragraph")), 1400)
        if len(text) > limit:
            head = max(160, int(limit * 0.72))
            tail = max(80, limit - head - 12)
            paragraph["text"] = text[:head] + " …[目录扫描压缩]… " + text[-tail:]
        compacted.append(paragraph)
    # 极长文献按相同比例再次压缩，确保全文各页均有代表而不无限增加调用。
    estimated = sum(len(compact_passage(paragraph)) + 2 for paragraph in compacted)
    if estimated > total_budget:
        ratio = max(0.22, total_budget / estimated * 0.94)
        for paragraph in compacted:
            text = str(paragraph.get("text", ""))
            minimum = 480 if paragraph.get("type") == "table" else 220
            target = max(minimum, int(len(text) * ratio))
            if len(text) > target:
                paragraph["text"] = text[:target] + " …[目录扫描压缩]"
    for _ in range(3):
        batches = pack_passages(compacted, int(config["discovery_input_chars"]))
        if len(batches) <= int(config["max_discovery_batches"]):
            break
        ratio = int(config["max_discovery_batches"]) / len(batches) * 0.88
        for paragraph in compacted:
            text = str(paragraph.get("text", ""))
            minimum = 360 if paragraph.get("type") == "table" else 180
            target = max(minimum, int(len(text) * ratio))
            if len(text) > target:
                paragraph["text"] = text[:target] + " …[目录扫描压缩]"
    return compacted


FIELD_SEARCH_PATTERNS: dict[str, str] = {
    "molecular_formula": r"formula|sum formula|C\s*\d+\s*H\s*\d+",
    "chemical_structure": r"structure|SMILES|structural|Figure|Scheme",
    "physicochemical_properties": r"solub|stability|logP|pKa|physicochemical|hydroly|thermal",
    "toxic_effects": r"toxic|cytotoxic|risk|inhibit|carcin|mutagen|adverse",
    "precursor_exact_mz": r"m/z|exact mass|precursor|parent ion|adduct",
    "scan_parameters": r"scan|ESI|resolution|column|flow rate|mobile phase|voltage|temperature",
    "full_scan_features": r"full scan|accurate mass|isotop|feature|EIC|chromatogra|peak",
    "extracted_ion_information": r"EIC|extracted ion|retention time|peak area|chromatogra",
    "fragment_ions": r"fragment|product ion|MS/MS|MS2|MS\^2",
    "fragmentation_sites": r"fragment|cleavage|loss of|neutral loss|MS/MS",
    "collision_energy": r"collision|CID|HCD|\beV\b",
    "ms2_spectrum_present": r"MS/MS|MS2|spectrum|spectra|Figure|Fig\.",
    "ms2_spectrum_location": r"MS/MS|MS2|spectrum|spectra|Figure|Fig\.",
    "metabolic_pathway": r"metabol|biotransform|pathway|converted|formed|precursor",
    "reaction_type": r"glucos|glycos|conjugat|acetyl|malonyl|hydrox|hydroly|thiol",
    "reaction_conditions": r"incubat|treat|exposure|temperature|time|condition",
    "catalyst": r"enzyme|transferase|hydrolase|esterase|microb|yeast|catal",
    "reaction_steps": r"pathway|converted|formed|intermediate|→|->",
    "conversion_conditions": r"conversion|incubat|treat|exposure|time|condition",
    "intermediates": r"intermediate|metabolite|converted|formed|pathway",
    "metabolic_diagram_present": r"Figure|Fig\.|Scheme|pathway",
    "metabolic_diagram_location": r"Figure|Fig\.|Scheme|pathway",
}


def search_tokens(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return re.findall(r"[a-z][a-z0-9+-]*|\d+(?:\.\d+)?|[\u4e00-\u9fff]{2,}", normalized)


def bm25_scores(blocks: list[dict[str, Any]], query: str) -> dict[str, float]:
    """轻量BM25，不引入数据库依赖；用于多路召回中的语义排序。"""
    query_terms = set(search_tokens(query))
    if not query_terms or not blocks:
        return {}
    tokenized = [search_tokens(str(block.get("text", ""))) for block in blocks]
    average_length = sum(len(tokens) for tokens in tokenized) / max(1, len(tokenized))
    document_frequency = Counter()
    for tokens in tokenized:
        document_frequency.update(set(tokens) & query_terms)
    scores: dict[str, float] = {}
    for block, tokens in zip(blocks, tokenized):
        frequencies = Counter(tokens)
        score = 0.0
        for term in query_terms:
            frequency = frequencies.get(term, 0)
            if not frequency:
                continue
            df = document_frequency.get(term, 0)
            inverse = math.log(1 + (len(blocks) - df + 0.5) / (df + 0.5))
            denominator = frequency + 1.5 * (1 - 0.75 + 0.75 * len(tokens) / max(1.0, average_length))
            score += inverse * frequency * 2.5 / denominator
        scores[str(block.get("chunk_id", block["paragraph_id"]))] = score
    return scores


def relation_terms_for(compound: dict[str, Any]) -> list[str]:
    names = [str(compound.get("toxin_name", "")), *[str(v) for v in compound.get("aliases", [])]]
    terms: set[str] = set()
    modifiers = re.compile(
        r"(?:di)?glucoside|glc|malonyl|hydroxy|hydroxylated|acetyl|deacetyl|triol|"
        r"tetraol|sulfate|conjugate|adduct|isomer|feruloyl|isoferuloyl",
        re.I,
    )
    for name in names:
        parent = re.sub(modifiers, " ", name)
        parent = re.sub(r"\s+", " ", parent).strip(" -_/()")
        if len(normalize_identity(parent)) >= 2:
            terms.add(parent)
        for token in re.findall(r"\b(?:HT-?2|T-?2|DON|deoxynivalenol|ZEN|zearalenone)\b", name, re.I):
            terms.add(token)
    for relation in compound.get("relationships", []):
        target = str(relation.get("target", ""))
        if len(normalize_identity(target)) >= 2:
            terms.add(target)
    return sorted(terms, key=len, reverse=True)


def rank_context_blocks(document: dict[str, Any], compound: dict[str, Any]) -> list[dict[str, Any]]:
    """精确名、同义词、BM25、表格、图注、上下文和关系词多路召回。"""
    blocks = [
        block for block in document["paragraphs"]
        if not REFERENCE_SECTION.match(str(block.get("section", "")))
    ]
    names = [str(compound.get("toxin_name", "")), *[str(v) for v in compound.get("aliases", [])]]
    names = [name for name in names if len(normalize_identity(name)) >= 2]
    relation_terms = relation_terms_for(compound)
    exact_ids: set[int] = set()
    for block in blocks:
        normalized_text = normalize_identity(str(block.get("text", "")))
        if any(normalize_identity(name) in normalized_text for name in names):
            exact_ids.add(int(block["paragraph_id"]))
    query = " ".join([*names, *relation_terms, "metabolite formula m/z MS/MS pathway toxicity"])
    bm25 = bm25_scores(blocks, query)
    max_bm25 = max(bm25.values(), default=1.0)
    hinted_pages = set(int(page) for page in compound.get("pages", []) if str(page).isdigit())
    ranked: list[tuple[float, dict[str, Any]]] = []
    for block in blocks:
        text = str(block.get("text", ""))
        normalized_text = normalize_identity(text)
        routes: list[str] = []
        score = 0.0
        exact_name = normalize_identity(str(compound.get("toxin_name", "")))
        if exact_name and exact_name in normalized_text:
            score += 180
            routes.append("exact_name")
        if any(normalize_identity(alias) in normalized_text for alias in compound.get("aliases", []) if len(normalize_identity(alias)) >= 2):
            score += 150
            routes.append("synonym")
        nearest = min((abs(int(block["paragraph_id"]) - value) for value in exact_ids), default=999)
        if nearest == 1:
            score += 85
            routes.append("neighbor_1")
        elif nearest == 2:
            score += 45
            routes.append("neighbor_2")
        if block.get("type") == "table" and (exact_name in normalized_text or any(normalize_identity(name) in normalized_text for name in names)):
            score += 220
            routes.append("table_row")
        if block.get("type") == "caption" and any(normalize_identity(term) in normalized_text for term in [*names, *relation_terms]):
            score += 100
            routes.append("caption")
        if any(normalize_identity(term) in normalized_text for term in relation_terms if len(normalize_identity(term)) >= 2):
            score += 35
            routes.append("relation")
        if int(block["page"]) in hinted_pages:
            score += 35
            routes.append("hinted_page")
        bm25_value = bm25.get(str(block.get("chunk_id", block["paragraph_id"])), 0.0)
        if bm25_value > 0:
            score += 70 * bm25_value / max_bm25
            routes.append("bm25")
        if score <= 0:
            continue
        candidate = dict(block)
        candidate["retrieval_routes"] = list(dict.fromkeys(routes))
        candidate["retrieval_score"] = round(score, 3)
        ranked.append((score, candidate))
    ranked.sort(key=lambda item: (-item[0], int(item[1]["paragraph_id"])))
    return [block for _, block in ranked]


def document_shared_context_blocks(document: dict[str, Any]) -> list[dict[str, Any]]:
    """召回方法、毒性和转化条件等文献级公共证据，不绑定具体化合物名称。"""
    route_patterns = {
        "shared_ms_method": re.compile(FIELD_SEARCH_PATTERNS["scan_parameters"], re.I),
        "shared_reaction_condition": re.compile(
            FIELD_SEARCH_PATTERNS["reaction_conditions"] + "|" + FIELD_SEARCH_PATTERNS["conversion_conditions"],
            re.I,
        ),
        "shared_toxicity": re.compile(FIELD_SEARCH_PATTERNS["toxic_effects"], re.I),
    }
    candidates: list[tuple[float, dict[str, Any]]] = []
    for block in document["paragraphs"]:
        if REFERENCE_SECTION.match(str(block.get("section", ""))):
            continue
        text = str(block.get("text", ""))
        section = str(block.get("section", ""))
        for route, pattern in route_patterns.items():
            hits = len(pattern.findall(text))
            if not hits:
                continue
            score = min(80, hits * 12)
            if re.search(r"method|experimental|instrument|analysis", section, re.I) and route == "shared_ms_method":
                score += 90
            if re.search(r"results?|discussion|conclusion|abstract", section, re.I):
                score += 30
            candidate = dict(block)
            candidate["retrieval_routes"] = list(dict.fromkeys([
                *candidate.get("retrieval_routes", []), route,
            ]))
            candidate["retrieval_score"] = round(float(candidate.get("retrieval_score", 0)) + score, 3)
            candidates.append((score, candidate))
    candidates.sort(key=lambda item: (-item[0], int(item[1]["paragraph_id"])))
    selected: list[dict[str, Any]] = []
    used_routes: set[str] = set()
    used_ids: set[str] = set()
    for _, block in candidates:
        block_id = str(block.get("chunk_id"))
        route = next((r for r in block.get("retrieval_routes", []) if r.startswith("shared_")), "")
        if not route or route in used_routes or block_id in used_ids:
            continue
        selected.append(block)
        used_routes.add(route)
        used_ids.add(block_id)
    return selected


def trim_context_block(
    block: dict[str, Any], compound: dict[str, Any], config: dict[str, Any],
) -> dict[str, Any]:
    """限制单块占用；优先保留表头、名称命中行及相邻行，不改动完整解析缓存。"""
    candidate = dict(block)
    base_limit = max(600, int(config.get("context_block_chars", 2200)))
    block_type = str(block.get("type", "paragraph"))
    limit = min(base_limit, 1400 if block_type == "caption" else 1800 if block_type == "paragraph" else base_limit)
    text = str(block.get("text", ""))
    if len(text) <= limit:
        return candidate
    names = [str(compound.get("toxin_name", "")), *[str(v) for v in compound.get("aliases", [])]]
    normalized_names = [normalize_identity(name) for name in names if len(normalize_identity(name)) >= 2]
    lines = text.splitlines()
    chosen_indices: set[int] = set(range(min(3, len(lines))))
    for index, line in enumerate(lines):
        normalized_line = normalize_identity(line)
        if any(name in normalized_line for name in normalized_names):
            chosen_indices.update(range(max(0, index - 1), min(len(lines), index + 2)))
    selected_text = "\n".join(lines[index] for index in sorted(chosen_indices))
    if len(selected_text) < min(400, limit // 2):
        head = int(limit * 0.72)
        tail = max(80, limit - head - 18)
        selected_text = text[:head] + "\n…[上下文块压缩]…\n" + text[-tail:]
    elif len(selected_text) > limit:
        selected_text = selected_text[:limit] + "\n…[上下文块压缩]"
    candidate["text"] = selected_text
    candidate["context_trimmed"] = True
    return candidate


def build_context_pack(
    document: dict[str, Any], compound: dict[str, Any], config: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ranked = rank_context_blocks(document, compound)
    primary: list[dict[str, Any]] = []
    primary_ids: set[str] = set()
    used_chars = 0
    max_blocks = max(1, int(config.get("context_blocks", 10)))
    shared_blocks = document_shared_context_blocks(document)

    def add_block(block: dict[str, Any] | None) -> None:
        nonlocal used_chars
        if block is None or len(primary) >= max_blocks:
            return
        block_id = str(block.get("chunk_id"))
        if block_id in primary_ids:
            return
        context_block = trim_context_block(block, compound, config)
        block_size = len(compact_passage(context_block)) + 2
        if primary and used_chars + block_size > config["input_chars"]:
            return
        primary.append(context_block)
        primary_ids.add(block_id)
        used_chars += block_size

    # 先保证证据类型多样性，再按综合相关度填满；不增加 API 次数。
    add_block(ranked[0] if ranked else None)
    add_block(next((block for block in ranked if block.get("type") == "table"), None))
    add_block(next((block for block in ranked if block.get("type") == "caption"), None))
    metabolic_matcher = re.compile(
        FIELD_SEARCH_PATTERNS["metabolic_pathway"] + "|" + FIELD_SEARCH_PATTERNS["reaction_type"], re.I,
    )
    add_block(next((block for block in ranked if metabolic_matcher.search(str(block.get("text", "")))), None))
    # 文献组内每个文件至少保留一个与该物质相关的高分块，不增加请求次数。
    for source_pdf in document.get("source_pdfs", []):
        add_block(next((
            block for block in ranked if str(block.get("source_pdf", "")) == str(source_pdf)
        ), None))
    for block in shared_blocks:
        add_block(block)
    for block in ranked:
        add_block(block)

    overflow_by_id: dict[str, dict[str, Any]] = {}
    for block in [*ranked, *shared_blocks]:
        block_id = str(block.get("chunk_id"))
        if block_id not in primary_ids:
            overflow_by_id.setdefault(block_id, block)
    overflow = list(overflow_by_id.values())
    return primary, overflow


def select_supplement_blocks(
    overflow: list[dict[str, Any]], missing_fields: list[str], config: dict[str, Any],
) -> list[dict[str, Any]]:
    patterns = [FIELD_SEARCH_PATTERNS[field] for field in missing_fields if field in FIELD_SEARCH_PATTERNS]
    if not patterns:
        return []
    matcher = re.compile("|".join(f"(?:{pattern})" for pattern in patterns), re.I)
    selected: list[dict[str, Any]] = []
    used_chars = 0
    for block in overflow:
        if not matcher.search(str(block.get("text", ""))):
            continue
        candidate = dict(block)
        text = str(candidate.get("text", ""))
        block_limit = max(600, int(config.get("context_block_chars", 2200)))
        if len(text) > block_limit:
            candidate["text"] = text[:block_limit] + " …[补查上下文压缩]"
        size = len(compact_passage(candidate)) + 2
        if selected and used_chars + size > config["input_chars"]:
            break
        selected.append(candidate)
        used_chars += size
        if len(selected) >= int(config.get("supplement_context_blocks", 6)):
            break
    return selected


FIELD_STATUSES = {
    "explicit", "summarized", "inferred", "group_derived",
    "not_reported", "insufficient_context",
}

STATUS_SOURCE_TYPES = {
    "explicit": "原文直接",
    "summarized": "上下文归纳",
    "inferred": "路径推断",
    "group_derived": "关系继承",
    "not_reported": "文献未报告",
    "insufficient_context": "上下文不足",
}

STATUS_EVIDENCE_LEVEL = {
    "explicit": 1, "summarized": 2, "inferred": 3, "group_derived": 3,
    "not_reported": 0, "insufficient_context": 0,
}


def compound_extraction_contract(compound_name: str, fields: list[str]) -> str:
    return (
        f"目标物质：{compound_name}。一次性整理字段：{','.join(fields)}。"
        '仅输出紧凑JSON：{"compound":"名称","fields":{"字段":{'
        '"value":"适中长度结果或无","status":"explicit|summarized|inferred|group_derived|not_reported|insufficient_context",'
        '"confidence":0.0,"evidence_refs":["chunk_id"],"evidence_text":"最短必要原文"}}}。'
        "每个请求字段输出一个对象。explicit用于原文直接信息；summarized用于同一文献内容归纳；"
        "inferred用于代谢关系或反应步数推断；group_derived用于父物质或化合物组描述；"
        "not_reported表示文献确实未报告且不需要继续检索；insufficient_context仅表示当前上下文不足。"
        "只有insufficient_context可能触发补查。confidence使用0到1数值。"
        "证据引用必须使用输入块中的ID。数值或枚举字段只写准确结果；"
        "scan_parameters、full_scan_features、toxic_effects、metabolic_pathway、reaction_conditions、"
        "reaction_steps和conversion_conditions等描述字段，在证据允许时写成1至3句、约40至160字的"
        "信息完整描述，包含对象、条件、主要现象或前体到产物关系，不能只写一个笼统短语。"
        "evidence_text只保留支持结论的最短必要原文，通常不超过160字。不要解释任务。"
    )


def extract_compound_payload_resilient(
    pdf_name: str, compound_name: str, fields: list[str], blocks: list[dict[str, Any]],
    system_prompt: str, api_key: str, config: dict[str, Any], label: str,
) -> list[dict[str, Any]]:
    """正常情况一次返回；仅长度异常时才拆字段或上下文。"""
    text = "\n\n".join(compact_passage(block) for block in blocks)
    group_note = (
        "\n这是同一研究的主文献与补充材料文献组；请联合使用全部证据。"
        "DOC和PAGE用于区分实际来源文件及其文件内页码。"
        if " + " in pdf_name else ""
    )
    user_text = (
        f"[TASK=COMPOUND_EXTRACTION]\n文件：{pdf_name}{group_note}\n"
        f"{compound_extraction_contract(compound_name, fields)}"
        f"\n\n物质中心Context Pack：\n{text}"
    )
    try:
        return [deepseek_request(system_prompt, user_text, api_key, config)]
    except ResponseTruncatedError:
        if len(fields) > 1:
            midpoint = len(fields) // 2
            print(f"    {label} 输出过长，仅在降级模式下拆分字段")
            return (
                extract_compound_payload_resilient(
                    pdf_name, compound_name, fields[:midpoint], blocks,
                    system_prompt, api_key, config, label + ".F1",
                )
                + extract_compound_payload_resilient(
                    pdf_name, compound_name, fields[midpoint:], blocks,
                    system_prompt, api_key, config, label + ".F2",
                )
            )
        return []
    except InputTooLongError:
        if len(blocks) > 1:
            midpoint = len(blocks) // 2
            print(f"    {label} 输入过长，仅在降级模式下拆分Context Pack")
            return (
                extract_compound_payload_resilient(
                    pdf_name, compound_name, fields, blocks[:midpoint],
                    system_prompt, api_key, config, label + ".C1",
                )
                + extract_compound_payload_resilient(
                    pdf_name, compound_name, fields, blocks[midpoint:],
                    system_prompt, api_key, config, label + ".C2",
                )
            )
        return []


def normalize_confidence(value: Any, status: str) -> float:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        confidence = {
            "explicit": 0.9, "summarized": 0.78, "inferred": 0.68,
            "group_derived": 0.62, "not_reported": 0.8,
            "insufficient_context": 0.3,
        }.get(status, 0.5)
    return round(min(1.0, max(0.0, confidence)), 2)


def merge_compound_payloads(
    compound: dict[str, Any], payloads: list[dict[str, Any]],
    allowed_fields: set[str], document: dict[str, Any],
) -> None:
    block_map = {str(block.get("chunk_id")): block for block in document["paragraphs"]}
    for payload in payloads:
        raw_fields = payload.get("fields", {})
        if not isinstance(raw_fields, dict):
            continue
        for field, raw in raw_fields.items():
            if field not in allowed_fields or not isinstance(raw, dict):
                continue
            value = str(raw.get("value", "无") or "无").strip()[:6000] or "无"
            status = str(raw.get("status", "explicit")).strip()
            if status not in FIELD_STATUSES:
                status = "explicit" if value != "无" else "insufficient_context"
            confidence = normalize_confidence(raw.get("confidence"), status)
            if field in {"ms2_spectrum_present", "metabolic_diagram_present"}:
                normalized_boolean = value.casefold().strip()
                if status == "not_reported" or re.match(r"^(?:no|无|否|none|未)", normalized_boolean):
                    value = "No"
                elif re.match(r"^(?:yes|是|有|存在)", normalized_boolean):
                    value = "Yes"
            refs = [str(ref) for ref in raw.get("evidence_refs", []) if str(ref) in block_map]
            evidence_text = str(raw.get("evidence_text", "")).strip()[:600]
            existing_meta = compound.setdefault("field_metadata", {}).get(field)
            if existing_meta and existing_meta.get("status") not in {"insufficient_context", "not_reported"}:
                if value not in {"无", str(compound.get(field, "无"))}:
                    existing_meta["conflict"] = True
                    existing_meta["review_required"] = True
                    existing_meta.setdefault("alternative_values", []).append(value)
                continue
            compound["field_metadata"][field] = {
                "status": status, "confidence": confidence,
                "evidence_level": STATUS_EVIDENCE_LEVEL[status],
                "evidence_refs": refs, "conflict": False,
                "review_required": confidence < 0.7 or status == "insufficient_context",
            }
            if value != "无":
                compound[field] = value
            elif compound.get(field, "无") == "无":
                compound[field] = "无"
            if not refs and evidence_text:
                compound["evidence"].append({
                    "field": field, "value": value, "quote": evidence_text,
                    "source_pdf": document.get("source_pdf", "无"),
                    "page": "无", "section": "无", "paragraph_id": "无", "location": "无",
                    "source_type": STATUS_SOURCE_TYPES[status], "confidence": confidence,
                    "status": status, "evidence_ref": "无",
                })
            for ref in refs:
                block = block_map[ref]
                quote = evidence_text or str(block.get("text", ""))[:600]
                compound["evidence"].append({
                    "field": field, "value": value, "quote": quote,
                    "source_pdf": str(block.get("source_pdf", document.get("source_pdf", "无"))),
                    "page": str(block.get("page", "无")),
                    "section": str(block.get("section", "无")),
                    "paragraph_id": str(block.get("paragraph_id", "无")),
                    "location": str(block.get("location", "无")),
                    "source_type": STATUS_SOURCE_TYPES[status], "confidence": confidence,
                    "status": status, "evidence_ref": ref,
                })


def extract_canonical_compound(
    pdf_name: str, compound_index: int, discovered_item: dict[str, Any],
    document: dict[str, Any], system_prompt: str, api_key: str, config: dict[str, Any],
) -> dict[str, Any]:
    name = str(discovered_item["toxin_name"])
    compound = empty_compound(discovered_item)
    prefilled = apply_table_facts(compound, document)
    prefilled.update(apply_discovery_facts(compound, discovered_item, document))
    apply_document_diagram_facts(compound, document)
    prefilled.update({
        field for field in ("metabolic_diagram_present", "metabolic_diagram_location")
        if compound.get(field, "无") != "无"
    })
    requested_fields = [
        field for field in STRING_FIELDS if field != "toxin_name" and field not in prefilled
    ]
    primary, overflow = build_context_pack(document, discovered_item, config)
    print(
        f"  [{compound_index}] {name}：Context Pack {len(primary)}块，"
        f"一次抽取{len(requested_fields)}个剩余字段"
    )
    if primary and requested_fields:
        payloads = extract_compound_payload_resilient(
            pdf_name, name, requested_fields, primary, system_prompt, api_key,
            config, f"{compound_index}-main",
        )
        merge_compound_payloads(compound, payloads, set(requested_fields), document)
    for field in requested_fields:
        compound.setdefault("field_metadata", {}).setdefault(field, {
            "status": "insufficient_context", "confidence": 0.25,
            "evidence_level": 0, "evidence_refs": [], "conflict": False,
            "review_required": True,
        })
    insufficient = [
        field for field, metadata in compound.get("field_metadata", {}).items()
        if metadata.get("status") == "insufficient_context" and field in requested_fields
    ]
    supplement = select_supplement_blocks(overflow, insufficient, config)
    if insufficient and supplement:
        print(f"    仅补查 insufficient_context 字段 {len(insufficient)} 个，新增上下文 {len(supplement)} 块")
        payloads = extract_compound_payload_resilient(
            pdf_name, name, insufficient, supplement, system_prompt, api_key,
            config, f"{compound_index}-supplement",
        )
        merge_compound_payloads(compound, payloads, set(insufficient), document)
    derive_descriptive_fields(compound)
    validate_evidence(compound, document)
    return compound


def row_matches_compound(row: list[str], compound: dict[str, Any]) -> bool:
    row_text = normalize_identity(" ".join(cell for cell in row if cell.strip()))
    if not row_text:
        return False
    names = [compound.get("toxin_name", ""), *compound.get("aliases", [])]
    for raw_name in names:
        name = normalize_identity(str(raw_name))
        if len(name) >= 5 and name in row_text:
            return True
    return False


def extract_table_facts(document: dict[str, Any], compound: dict[str, Any]) -> list[dict[str, str]]:
    """从已结构化表格直接读取确定字段，让 LLM 只处理语义型内容。"""
    facts: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for block in document["paragraphs"]:
        if block.get("type") != "table":
            continue
        rows = block.get("table_rows", [])
        if not isinstance(rows, list):
            continue
        table_text = str(block.get("text", ""))
        for raw_row in rows:
            if not isinstance(raw_row, list):
                continue
            row = [clean_table_cell(cell) for cell in raw_row]
            row_text = " | ".join(cell for cell in row if cell)
            if not row_text or not row_matches_compound(row, compound):
                continue
            candidates: list[tuple[str, str]] = []
            compact_cells = [re.sub(r"\s+", "", cell) for cell in row]
            formula = next((
                match.group(0)
                for cell in compact_cells
                if (match := re.search(r"\bC\d+H\d+(?:[A-Z][a-z]?\d*)+\b", cell))
            ), "")
            if formula:
                candidates.append(("molecular_formula", formula))
            ion_match = next((
                match
                for cell in row
                if (match := re.search(r"(\[M[^\]]*\]\s*[+\-−]?)\s*(\d{2,4}\.\d{3,})", cell, re.I))
            ), None)
            if ion_match:
                candidates.append(("precursor_exact_mz", f"m/z {ion_match.group(2)}，{ion_match.group(1)}"))
            if re.search(r"\bRT\b|retention\s*time", table_text, re.I) and len(row) >= 2:
                retention = row[1].strip()
                if re.fullmatch(r"\d+(?:\.\d+)?(?:\s*,\s*\d+(?:\.\d+)?)*", retention):
                    candidates.append(("extracted_ion_information", f"保留时间（RT）：{retention} min"))
            collision = next((
                match.group(0)
                for cell in row
                if (match := re.search(r"\b\d+(?:\.\d+)?\s*eV\b", cell, re.I))
            ), "")
            if collision:
                candidates.append(("collision_energy", collision))
            for field, value in candidates:
                key = (field, value, str(block["paragraph_id"]))
                if key in seen:
                    continue
                seen.add(key)
                facts.append({
                    "field": field, "value": value, "quote": row_text[:600],
                    "source_pdf": str(block.get("source_pdf", document.get("source_pdf", "无"))),
                    "page": str(block["page"]), "section": str(block.get("section", "无")),
                    "paragraph_id": str(block["paragraph_id"]),
                    "location": str(block.get("location", "无")),
                    "source_type": "表格提取", "confidence": "高",
                    "status": "explicit", "evidence_ref": str(block.get("chunk_id", "无")),
                })
    return facts


def apply_table_facts(compound: dict[str, Any], document: dict[str, Any]) -> set[str]:
    """把表格确定值直接合并到物质记录，返回无需再交给 LLM 的字段。"""
    filled: set[str] = set()
    for fact in extract_table_facts(document, compound):
        field, value = fact["field"], fact["value"]
        old = str(compound.get(field, "无"))
        if old == "无":
            compound[field] = value
        elif value not in old.split(" | "):
            compound[field] = f"{old} | {value}"
        compound["evidence"].append(fact)
        metadata = compound.setdefault("field_metadata", {}).setdefault(field, {
            "status": "explicit", "confidence": 0.98,
            "evidence_level": 1, "evidence_refs": [], "conflict": False,
            "review_required": False,
        })
        ref = str(fact.get("evidence_ref", "无"))
        if ref != "无" and ref not in metadata["evidence_refs"]:
            metadata["evidence_refs"].append(ref)
        filled.add(field)
    if filled:
        marker = "；表格中的确定字段由脚本直接提取"
        if marker not in compound["review_notes"]:
            compound["review_notes"] += marker
    return filled


def apply_discovery_facts(
    compound: dict[str, Any], discovered: dict[str, Any], document: dict[str, Any],
) -> set[str]:
    """复用全文目录扫描得到的直接基础事实，避免在物质抽取阶段重复识别。"""
    block_map = {str(block.get("chunk_id")): block for block in document["paragraphs"]}
    filled: set[str] = set()
    for fact in discovered.get("discovery_facts", []):
        if not isinstance(fact, dict):
            continue
        refs = [str(ref) for ref in fact.get("evidence_refs", []) if str(ref) in block_map]
        if not refs:
            continue
        values = {
            "molecular_formula": str(fact.get("molecular_formula", "无") or "无").strip(),
            "precursor_exact_mz": str(fact.get("precursor_exact_mz", "无") or "无").strip(),
        }
        if values["molecular_formula"] != "无" and not re.search(
            r"\bC\d+H\d+(?:[A-Z][a-z]?\d*)+\b", values["molecular_formula"]
        ):
            values["molecular_formula"] = "无"
        if values["precursor_exact_mz"] != "无" and not re.search(
            r"\b\d{2,4}\.\d{3,}\b", values["precursor_exact_mz"]
        ):
            values["precursor_exact_mz"] = "无"
        for field, value in values.items():
            if value == "无" or compound.get(field, "无") != "无":
                continue
            compound[field] = value
            compound.setdefault("field_metadata", {})[field] = {
                "status": "explicit", "confidence": 0.9, "evidence_level": 1,
                "evidence_refs": refs, "conflict": False, "review_required": False,
            }
            for ref in refs:
                block = block_map[ref]
                compound["evidence"].append({
                    "field": field, "value": value,
                    "quote": str(block.get("text", ""))[:600],
                    "source_pdf": str(block.get("source_pdf", document.get("source_pdf", "无"))),
                    "page": str(block.get("page", "无")),
                    "section": str(block.get("section", "无")),
                    "paragraph_id": str(block.get("paragraph_id", "无")),
                    "location": str(block.get("location", "无")),
                    "source_type": "原文直接（全文目录扫描）", "confidence": 0.9,
                    "status": "explicit", "evidence_ref": ref,
                })
            filled.add(field)
    return filled


def empty_compound(discovered: dict[str, Any]) -> dict[str, Any]:
    result = {field: "无" for field in STRING_FIELDS}
    result["toxin_name"] = discovered["toxin_name"]
    result["aliases"] = discovered.get("aliases", [])
    result["canonical_key"] = discovered.get("canonical_key", canonical_key_for(discovered))
    result["field_metadata"] = {}
    result["evidence"] = []
    result["review_status"] = "待人工审核"
    result["review_notes"] = "自动提取结果已保留，建议人工终审关键字段。"
    return result


def normalize_match(text: str) -> str:
    """消除 PDF 常见连字、标点前空格和不同横线造成的伪差异。"""
    text = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    text = re.sub(r"[‐‑‒–—−]", "-", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:!?])", r"\1", text)
    return text.casefold()


def loose_evidence_match(quote: str, sources: list[str]) -> str:
    """宽松校验：逐字、去符号或关键词覆盖任一满足即可初步通过。"""
    if not quote:
        return "待人工复核（模型未返回证据摘录）"
    usable_sources = [source for source in sources if source]
    if any(quote in source for source in usable_sources):
        return "通过（逐字匹配）"
    compact_quote = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", quote)
    if len(compact_quote) >= 6:
        for source in usable_sources:
            compact_source = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", source)
            if compact_quote in compact_source:
                return "通过（宽松文本匹配）"
    tokens = re.findall(r"[a-z]+\d*[a-z0-9+-]*|\d+(?:\.\d+)?|[\u4e00-\u9fff]{2,}", quote)
    informative = {token for token in tokens if len(token) >= 2}
    if informative:
        for source in usable_sources:
            coverage = sum(token in source for token in informative) / len(informative)
            if coverage >= 0.55:
                return "通过（关键词覆盖匹配）"
    if usable_sources:
        return "初步通过（页码/段落位置有效，待人工复核）"
    return "待人工复核（证据位置未定位）"


def find_metabolic_diagrams(document: dict[str, Any]) -> list[dict[str, Any]]:
    """从图注/方案标题中确定性识别代谢路径图，不读取图片内容。"""
    facts: list[dict[str, Any]] = []
    for paragraph in document["paragraphs"]:
        text = str(paragraph.get("text", ""))
        locator = re.search(r"\b(?:Figure|Fig\.?|Scheme)\s*[A-Za-z]?\d+[A-Za-z]?", text, re.I)
        if not METABOLIC_DIAGRAM_PATTERN.search(text):
            continue
        if paragraph.get("type") != "caption" and locator is None:
            continue
        figure = locator.group(0) if locator else "代谢路径图"
        facts.append({
            "quote": text, "page": str(paragraph["page"]),
            "source_pdf": str(paragraph.get("source_pdf", document.get("source_pdf", "无"))),
            "section": str(paragraph.get("section", "无")),
            "paragraph_id": str(paragraph["paragraph_id"]),
            "chunk_id": str(paragraph.get("chunk_id", f"caption_{paragraph['paragraph_id']}")),
            "location": (
                f"{figure}（{paragraph.get('source_pdf', document.get('source_pdf', 'PDF'))}，"
                f"第{paragraph['page']}页）"
            ),
        })
    return facts


def apply_document_diagram_facts(compound: dict[str, Any], document: dict[str, Any]) -> None:
    """按名称、关系词和路径语义选择与当前物质相关的图，而非套用文献第一张图。"""
    facts = find_metabolic_diagrams(document)
    if not facts:
        return
    terms = [
        str(compound.get("toxin_name", "")), *[str(v) for v in compound.get("aliases", [])],
        *relation_terms_for(compound),
    ]
    normalized_terms = [normalize_identity(term) for term in terms if len(normalize_identity(term)) >= 3]
    ranked: list[tuple[int, dict[str, Any]]] = []
    for fact in facts:
        text = str(fact.get("quote", ""))
        normalized_text = normalize_identity(text)
        score = 0
        exact_name = normalize_identity(str(compound.get("toxin_name", "")))
        if exact_name and exact_name in normalized_text:
            score += 130
        if any(term in normalized_text for term in normalized_terms):
            score += 45
        if re.search(r"metabolic|metabolism|biotransformation|pathway", text, re.I):
            score += 55
        if re.search(r"proposed|scheme", text, re.I):
            score += 20
        if score:
            ranked.append((score, fact))
    if not ranked:
        return
    ranked.sort(key=lambda item: (-item[0], int(item[1]["page"])))
    top_score = ranked[0][0]
    selected: list[dict[str, Any]] = []
    seen_figures: set[str] = set()
    for score, fact in ranked:
        if score < top_score - 20 or len(selected) >= 3:
            break
        figure_key = re.sub(r"（.*$", "", str(fact["location"])).casefold()
        if figure_key in seen_figures:
            continue
        seen_figures.add(figure_key)
        selected.append(fact)
    locations = "；".join(fact["location"] for fact in selected)
    compound["metabolic_diagram_present"] = "Yes"
    compound["metabolic_diagram_location"] = locations
    compound["evidence"] = [
        evidence for evidence in compound.get("evidence", [])
        if evidence.get("field") not in {"metabolic_diagram_present", "metabolic_diagram_location"}
    ]
    for field, value in (
        ("metabolic_diagram_present", "Yes"),
        ("metabolic_diagram_location", locations),
    ):
        for fact in selected:
            compound["evidence"].append({
                "field": field, "value": value, "quote": fact["quote"],
                "source_pdf": fact.get("source_pdf", document.get("source_pdf", "无")),
                "page": fact["page"], "section": fact["section"],
                "paragraph_id": fact["paragraph_id"], "location": fact["location"],
                "source_type": "原文直接", "confidence": "高",
                "status": "explicit", "evidence_ref": str(fact.get("chunk_id", fact["paragraph_id"])),
            })
        compound.setdefault("field_metadata", {})[field] = {
            "status": "explicit", "confidence": 0.98,
            "evidence_level": 1,
            "evidence_refs": [str(fact.get("chunk_id", fact["paragraph_id"])) for fact in selected],
            "conflict": False, "review_required": False,
        }
    notes = str(compound.get("review_notes", ""))
    notes = notes.replace("；是否有代谢路径图缺少可校验逐字证据，已置为无", "")
    notes = notes.replace("；代谢路径图位置缺少可校验逐字证据，已置为无", "")
    marker = "；代谢路径图由物质名称、关系词和图注语义联合定位，建议人工确认图中归属"
    if marker not in notes:
        notes += marker
    compound["review_notes"] = notes


def add_derived_field(
    compound: dict[str, Any], field: str, value: str,
    source_type: str, confidence: str, basis_fields: set[str],
) -> None:
    """增加可审核的描述性归纳/推断字段，不覆盖直接或表格结果。"""
    if compound.get(field, "无") != "无":
        return
    compound[field] = value
    compound.setdefault("field_metadata", {})[field] = {
        "status": "summarized" if source_type == "上下文归纳" else "inferred" if source_type == "路径推断" else "group_derived",
        "confidence": {"高": 0.9, "中": 0.75, "低": 0.55}.get(confidence, 0.65),
        "evidence_level": 2 if source_type == "上下文归纳" else 3,
        "evidence_refs": [], "conflict": False,
        "review_required": confidence == "低",
    }
    basis = next((
        item for item in compound.get("evidence", [])
        if item.get("field") in basis_fields and item.get("quote")
    ), None)
    compound["evidence"].append({
        "field": field, "value": value,
        "quote": str((basis or {}).get("quote", ""))[:600],
        "source_pdf": str((basis or {}).get("source_pdf", "无")),
        "page": str((basis or {}).get("page", "无")),
        "section": str((basis or {}).get("section", "无")),
        "paragraph_id": str((basis or {}).get("paragraph_id", "无")),
        "location": str((basis or {}).get("location", "无")),
        "source_type": source_type, "confidence": confidence,
        "status": compound["field_metadata"][field]["status"],
        "evidence_ref": str((basis or {}).get("evidence_ref", "无")),
    })
    basis_ref = str((basis or {}).get("evidence_ref", "无"))
    if basis_ref != "无":
        compound["field_metadata"][field]["evidence_refs"].append(basis_ref)


def infer_catalyst_description(compound: dict[str, Any]) -> tuple[str, str]:
    context = " ".join(str(compound.get(field, "")) for field in (
        "toxin_name", "metabolic_pathway", "reaction_type", "intermediates",
    )).lower()
    rules = [
        (r"glucos|glycos", "植物内源性糖基转移酶类", "中"),
        (r"glutathione|gsh|thiol|cystein", "谷胱甘肽S-转移酶类或相关硫醇结合酶系统", "中"),
        (r"deacetyl|hydroly", "水解酶或酯酶类", "中"),
        (r"acetyl", "乙酰转移酶类", "中"),
        (r"malonyl", "丙二酰基转移酶类", "中"),
        (r"hydrox|oxid", "植物内源性氧化酶系统", "低"),
    ]
    for pattern, catalyst, confidence in rules:
        if re.search(pattern, context, re.I):
            return (
                f"根据文献所述代谢关系推测，可能由{catalyst}参与催化；"
                "文献未明确具体酶名称。",
                confidence,
            )
    return (
        "根据该物质的代谢产物关系推测，可能由实验生物体系中的内源性酶系统参与；"
        "文献未明确具体酶类别或名称。",
        "低",
    )


def derive_descriptive_fields(compound: dict[str, Any]) -> None:
    """根据同一文献的确定事实补充描述字段，并显式标记推断性质。"""
    if compound.get("full_scan_features", "无") == "无":
        features = []
        if compound.get("precursor_exact_mz", "无") != "无":
            features.append(f"主要检测离子为{compound['precursor_exact_mz']}")
        if compound.get("extracted_ion_information", "无") != "无":
            features.append(str(compound["extracted_ion_information"]))
        if compound.get("scan_parameters", "无") != "无":
            features.append("检测条件采用文献所述全扫描/质谱分析参数")
        description = "；".join(features) if features else "文献采用全扫描质谱流程对相关代谢物进行检测，但未给出该物质独立的完整谱峰描述"
        add_derived_field(
            compound, "full_scan_features",
            f"根据文献质谱与色谱信息归纳：{description}。",
            "上下文归纳", "中" if features else "低",
            {"precursor_exact_mz", "extracted_ion_information", "scan_parameters"},
        )

    catalyst, catalyst_confidence = infer_catalyst_description(compound)
    add_derived_field(
        compound, "catalyst", catalyst, "路径推断", catalyst_confidence,
        {"metabolic_pathway", "reaction_type", "intermediates"},
    )

    if compound.get("reaction_steps", "无") == "无":
        pathway = str(compound.get("metabolic_pathway", ""))
        arrow_count = len(re.findall(r"(?:→|->|⇒|⟶)", pathway))
        if arrow_count:
            step_text = f"根据文献所列前体—产物关系推断约为{arrow_count}步；{pathway}"
            confidence = "中"
        elif compound.get("reaction_type", "无") != "无":
            step_text = (
                f"根据文献所述反应类型推断至少包含1步生物转化（{compound['reaction_type']}）；"
                "完整连续步骤未明确。"
            )
            confidence = "低"
        else:
            step_text = "根据其作为相关代谢产物的关系推断，可能涉及1步或多步生物转化；文献未明确完整步骤。"
            confidence = "低"
        add_derived_field(
            compound, "reaction_steps", step_text, "路径推断", confidence,
            {"metabolic_pathway", "reaction_type", "intermediates"},
        )

    add_derived_field(
        compound, "toxic_effects",
        "文献未给出该物质独立毒性试验数据。根据其与母体毒素或相关代谢物的关系归纳，"
        "其毒性意义可能与母体毒素作用及潜在释放有关，具体毒性程度尚不明确。",
        "关系继承", "低", {"metabolic_pathway", "reaction_type", "toxin_name"},
    )


def apply_shared_document_facts(result: dict[str, Any]) -> None:
    """继承同一实验的公共条件；物质特异的分子式、m/z和保留时间绝不继承。"""
    compounds = result.get("compounds", [])
    for field, minimum_support in (
        ("scan_parameters", 1),
        ("reaction_conditions", 2),
        ("conversion_conditions", 2),
    ):
        candidates = [
            compound for compound in compounds
            if compound.get(field, "无") not in {"无", ""}
        ]
        if len(candidates) < minimum_support:
            continue
        if minimum_support > 1:
            counts = Counter(normalize_match(str(item[field])) for item in candidates)
            common_normalized, support = counts.most_common(1)[0]
            if support < minimum_support:
                continue
            source = next(item for item in candidates if normalize_match(str(item[field])) == common_normalized)
        else:
            source = max(candidates, key=lambda item: len(str(item.get(field, ""))))
        source_evidence = next((
            item for item in source.get("evidence", []) if item.get("field") == field
        ), {})
        for compound in compounds:
            if compound.get(field, "无") != "无":
                continue
            value = str(source[field])
            compound[field] = value
            source_ref = str(source_evidence.get("evidence_ref", "无"))
            compound.setdefault("field_metadata", {})[field] = {
                "status": "group_derived", "confidence": 0.72,
                "evidence_level": 3,
                "evidence_refs": [] if source_ref == "无" else [source_ref],
                "conflict": False, "review_required": False,
            }
            compound["evidence"].append({
                "field": field, "value": value,
                "quote": str(source_evidence.get("quote", ""))[:600],
                "source_pdf": str(source_evidence.get("source_pdf", "无")),
                "page": str(source_evidence.get("page", "无")),
                "section": str(source_evidence.get("section", "无")),
                "paragraph_id": str(source_evidence.get("paragraph_id", "无")),
                "location": str(source_evidence.get("location", "无")),
                "source_type": "关系继承", "confidence": 0.72,
                "status": "group_derived", "evidence_ref": source_ref,
            })


def validate_evidence(compound: dict[str, Any], document: dict[str, Any]) -> None:
    paragraph_text = {str(p["paragraph_id"]): normalize_match(p["text"]) for p in document["paragraphs"]}
    page_text: dict[tuple[str, str], str] = {}
    for paragraph in document["paragraphs"]:
        page = str(paragraph["page"])
        source_pdf = str(paragraph.get("source_pdf", document.get("source_pdf", "无")))
        page_key = (source_pdf, page)
        page_text[page_key] = page_text.get(page_key, "") + " " + normalize_match(paragraph["text"])
    seen: set[tuple[str, str, str, str]] = set()
    clean_evidence = []
    located_count = 0
    unlocated_count = 0
    for evidence in compound["evidence"]:
        evidence.setdefault("source_type", "原文直接")
        evidence.setdefault("source_pdf", document.get("source_pdf", "无"))
        confidence = evidence.get("confidence")
        if isinstance(confidence, (int, float)):
            evidence["confidence"] = round(min(1.0, max(0.0, float(confidence))), 2)
        elif confidence in {"高", "中", "低"}:
            evidence["confidence"] = {"高": 0.95, "中": 0.75, "低": 0.55}[confidence]
        else:
            evidence["confidence"] = 0.75 if evidence["source_type"] != "原文直接" else 0.95
        key = (
            evidence["field"], evidence["quote"], evidence["paragraph_id"],
            str(evidence.get("source_pdf", "无")),
        )
        if key in seen:
            continue
        seen.add(key)
        quote = normalize_match(evidence["quote"])
        pid = re.sub(r"\D", "", evidence["paragraph_id"])
        page = re.sub(r"\D", "", evidence["page"])
        source_pdf = str(evidence.get("source_pdf", document.get("source_pdf", "无")))
        sources = [paragraph_text.get(pid, ""), page_text.get((source_pdf, page), "")]
        evidence["validation"] = loose_evidence_match(quote, sources)
        if evidence["validation"].startswith(("通过", "初步通过")):
            located_count += 1
        else:
            unlocated_count += 1
        clean_evidence.append(evidence)
    compound["evidence"] = clean_evidence
    for field in {"ms2_spectrum_present", "metabolic_diagram_present"}:
        value = str(compound.get(field, "无")).strip()
        if re.match(r"^(?:yes|是|有|存在)", value, re.I):
            compound[field] = "Yes"
        elif value in {"No", "无"} or re.match(r"^(?:no|否|未|none)", value, re.I):
            compound[field] = "No"
    metadata_map = compound.get("field_metadata", {})
    formula = str(compound.get("molecular_formula", "无"))
    if formula != "无" and not re.search(r"\bC\d+H\d+(?:[A-Z][a-z]?\d*)+\b", formula):
        metadata = metadata_map.setdefault("molecular_formula", {})
        metadata["conflict"] = True
        metadata["review_required"] = True
        metadata["rule_warning"] = "分子式格式未通过规则校验"
    mz_value = str(compound.get("precursor_exact_mz", "无"))
    if mz_value != "无" and not re.search(r"\b\d{2,4}\.\d{3,}\b", mz_value):
        metadata = metadata_map.setdefault("precursor_exact_mz", {})
        metadata["conflict"] = True
        metadata["review_required"] = True
        metadata["rule_warning"] = "m/z格式未通过规则校验"
    for metadata in metadata_map.values():
        confidence_value = float(metadata.get("confidence", 0.5))
        metadata["review_required"] = bool(
            metadata.get("review_required") or metadata.get("conflict")
            or metadata.get("status") == "insufficient_context"
            or confidence_value < 0.7
        )
    review_count = sum(bool(metadata.get("review_required")) for metadata in metadata_map.values())
    notes = re.sub(
        r"；[^；]*证据(?:未通过自动校验|缺少可校验逐字证据)[^；]*",
        "",
        str(compound.get("review_notes", "")),
    )
    notes = notes.replace(
        "请逐字段核对原文证据、页码及物质归属。",
        "自动提取结果已保留，建议人工终审关键字段。",
    )
    notes = re.sub(r"；有\d+个低置信度、上下文不足或冲突字段建议人工复核", "", notes)
    notes = re.sub(r"；有\d+条证据未自动定位，已保留供人工复核", "", notes)
    if unlocated_count:
        notes += f"；有{unlocated_count}条证据未自动定位，已保留供人工复核"
    if review_count:
        notes += f"；有{review_count}个低置信度、上下文不足或冲突字段建议人工复核"
    if located_count and review_count == 0:
        compound["review_status"] = "自动初审通过（待人工终审）"
    elif located_count:
        compound["review_status"] = "初步整理完成（待人工终审）"
    else:
        compound["review_status"] = "已保留模型结果（待人工终审）"
    compound["review_notes"] = notes.strip("；") or "自动审核已采用宽松规则，请人工终审。"


def repair_document_result(result: dict[str, Any], document: dict[str, Any]) -> None:
    """把新校验规则应用到已完成缓存，无需重新调用模型。"""
    for compound in result.get("compounds", []):
        apply_table_facts(compound, document)
        apply_document_diagram_facts(compound, document)
    apply_shared_document_facts(result)
    for compound in result.get("compounds", []):
        derive_descriptive_fields(compound)
        validate_evidence(compound, document)


def progress_key(document: dict[str, Any], prompt: str, config: dict[str, Any]) -> str:
    signature = {
        "sha": document["source_sha256"], "parser": PARSER_VERSION,
        "pipeline": PIPELINE_VERSION,
        "prompt": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
        "model": config["model"], "input_chars": config["input_chars"],
        "discovery_input_chars": config["discovery_input_chars"],
        "max_output_tokens": config["max_output_tokens"],
        "max_discovery_batches": config["max_discovery_batches"],
        "context_blocks": config["context_blocks"],
        "context_block_chars": config["context_block_chars"],
        "supplement_context_blocks": config["supplement_context_blocks"],
        "concurrency": config["concurrency"],
    }
    return hashlib.sha256(json.dumps(signature, sort_keys=True).encode("utf-8")).hexdigest()


def build_canonical_groups(discovered: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for item in discovered:
        groups.setdefault(str(item["canonical_key"]), []).append(item)
    representatives: dict[str, dict[str, Any]] = {}
    for key, items in groups.items():
        representative_source = max(items, key=lambda item: len(str(item["toxin_name"])))
        all_names = [str(item["toxin_name"]) for item in items]
        all_aliases = [str(alias) for item in items for alias in item.get("aliases", [])]
        representative = dict(representative_source)
        representative["aliases"] = list(dict.fromkeys([
            *[name for name in all_names if name != representative["toxin_name"]],
            *all_aliases,
        ]))
        representative["pages"] = sorted({
            int(page) for item in items for page in item.get("pages", []) if str(page).isdigit()
        })
        representative["discovery_facts"] = []
        for item in items:
            for fact in item.get("discovery_facts", []):
                if fact not in representative["discovery_facts"]:
                    representative["discovery_facts"].append(fact)
        representative["canonical_key"] = key
        representative["display_items"] = items
        representatives[key] = representative
    return representatives


def build_relation_graph(discovered: list[dict[str, Any]]) -> list[dict[str, str]]:
    """建立轻量物质关系图，供上下文召回和可审核推断使用。"""
    edges: list[dict[str, str]] = []
    by_key: dict[str, list[str]] = {}
    for item in discovered:
        by_key.setdefault(str(item["canonical_key"]), []).append(str(item["toxin_name"]))
    for key, names in by_key.items():
        for alias_name in names[1:]:
            edges.append({
                "source": alias_name, "target": names[0], "relation": "alias_of",
                "source_key": key, "target_key": key,
            })
    relation_rules = [
        (r"(?:di)?glucoside|\bglc\b", "glucoside_of"),
        (r"hydroxy", "hydroxylated_from"),
        (r"deacetyl", "deacetylated_from"),
        (r"acetyl", "acetylated_from"),
        (r"malonyl", "malonylated_from"),
        (r"thiol|cystein|glutathione|gsh", "thiol_adduct_of"),
        (r"isomer\s*\d+", "isomer_of"),
    ]
    for item in discovered:
        name = str(item["toxin_name"])
        for pattern, relation in relation_rules:
            if not re.search(pattern, name, re.I):
                continue
            parent = re.sub(pattern, " ", name, flags=re.I)
            parent = re.sub(r"^[\d\s\-_/()]+", "", parent)
            parent = re.sub(r"\s+", " ", parent).strip(" -_/()")
            if not parent:
                parent = next(iter(relation_terms_for(item)), "相关母体毒素")
            edges.append({
                "source": name, "target": parent, "relation": relation,
                "source_key": str(item["canonical_key"]),
                "target_key": canonicalize_compound_name(parent),
            })
            break
    unique: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for edge in edges:
        key = (edge["source"], edge["target"], edge["relation"])
        if key not in seen:
            seen.add(key)
            unique.append(edge)
    return unique


def expand_canonical_results(
    discovered: list[dict[str, Any]], canonical_results: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """共享内部抽取结果，但为每个原始名称保留独立输出记录。"""
    expanded: list[dict[str, Any]] = []
    for item in discovered:
        key = str(item["canonical_key"])
        if key not in canonical_results:
            continue
        record = deepcopy(canonical_results[key])
        extracted_name = str(record.get("toxin_name", ""))
        record["toxin_name"] = str(item["toxin_name"])
        record["aliases"] = list(item.get("aliases", []))
        record["canonical_key"] = key
        record["original_pages"] = list(item.get("pages", []))
        record["relationships"] = list(item.get("relationships", []))
        record["result_reused"] = extracted_name != record["toxin_name"]
        record["reused_from"] = extracted_name if record["result_reused"] else "无"
        if record["result_reused"]:
            note = f"；与规范物质 {extracted_name} 共享一次抽取结果，原始名称仍单独保留"
            if note not in record.get("review_notes", ""):
                record["review_notes"] = str(record.get("review_notes", "")) + note
        expanded.append(record)
    return expanded


def process_pdf_group(
    pdfs: list[Path], system_prompt: str, api_key: str, config: dict[str, Any],
    force: bool = False,
) -> dict[str, Any]:
    """联合处理相关文献；组内 PDF 始终分别读取，不创建物理合并文件。

    force=True 时忽略文献级进度缓存（complete 也重新抽取；请求级缓存仍生效）。
    """
    document = parse_pdf_group(pdfs)
    primary_pdf = pdfs[0]
    source_pdfs = list(document.get("source_pdfs", [primary_pdf.name]))
    document_label = " + ".join(source_pdfs)
    progress_path = PROGRESS_DIR / f"{progress_key(document, system_prompt, config)}.json"
    if not force and progress_path.exists():
        progress = json.loads(progress_path.read_text(encoding="utf-8"))
        if progress.get("complete"):
            result = progress["document_result"]
            repair_document_result(result, document)
            result["source_pdfs"] = source_pdfs
            progress["document_result"] = result
            atomic_write_json(progress_path, progress)
            print(f"  使用并修复已完成提取缓存：{document_label}")
            return result
    else:
        progress = {"complete": False, "canonical_results": {}, "warnings": []}
    all_body_paragraphs = [
        p for p in document["paragraphs"]
        if not REFERENCE_SECTION.match(str(p.get("section", "")))
    ]
    discovery_paragraphs = select_discovery_passages(document, config)
    discovery_batches = pack_passages(discovery_paragraphs, config["discovery_input_chars"])
    discovery_results: list[dict[str, Any]] = []
    print(
        f"  文档级全文目录扫描：覆盖 {len(discovery_paragraphs)}/{len(all_body_paragraphs)} 个非参考文献块，"
        f"共 {len(discovery_batches)} 个紧凑批次"
    )
    discovery_slots: dict[int, list[dict[str, Any]]] = {}
    with ThreadPoolExecutor(max_workers=min(config["concurrency"], max(1, len(discovery_batches)))) as executor:
        futures = {}
        for index, batch in enumerate(discovery_batches, 1):
            print(f"    发现批次 {index}/{len(discovery_batches)}")
            future = executor.submit(
                discover_batch_resilient, document_label, batch, system_prompt, api_key,
                config, f"{index}/{len(discovery_batches)}",
            )
            futures[future] = index
        for future in as_completed(futures):
            discovery_slots[futures[future]] = future.result()
    for index in sorted(discovery_slots):
        discovery_results.extend(discovery_slots[index])
    table_discoveries = discover_compounds_from_tables(document)
    title, discovered = merge_discoveries(discovery_results, table_discoveries)
    if title == "无":
        title = document["title_hint"]
    relation_graph = build_relation_graph(discovered)
    for item in discovered:
        item["relationships"] = [
            edge for edge in relation_graph
            if edge["source"] == item["toxin_name"] or edge["source_key"] == item["canonical_key"]
        ]
    groups = build_canonical_groups(discovered)
    canonical_results = dict(progress.get("canonical_results", {}))
    warnings = list(progress.get("warnings", []))
    pending = [(index, key, item) for index, (key, item) in enumerate(groups.items(), 1) if key not in canonical_results]
    print(
        f"  共保留 {len(discovered)} 个原始名称记录，对应 {len(groups)} 个规范物质；"
        f"每个规范物质执行一次主抽取，并发数 {config['concurrency']}"
    )
    failed_keys: list[str] = []
    if pending:
        with ThreadPoolExecutor(max_workers=min(config["concurrency"], len(pending))) as executor:
            futures = {
                executor.submit(
                    extract_canonical_compound, document_label, index, item,
                    document, system_prompt, api_key, config,
                ): (key, item)
                for index, key, item in pending
            }
            for future in as_completed(futures):
                key, item = futures[future]
                try:
                    canonical_results[key] = future.result()
                    print(f"    已缓存规范物质结果：{item['toxin_name']}")
                except Exception as exc:
                    warning = f"规范物质 {item['toxin_name']} 抽取失败：{exc}"
                    warnings.append(warning)
                    failed_keys.append(key)
                    print(f"    警告：{warning}", file=sys.stderr)
                progress.update({
                    "canonical_results": canonical_results, "warnings": warnings,
                    "discovered": discovered, "failed_canonical_keys": failed_keys,
                })
                atomic_write_json(progress_path, progress)
    if failed_keys:
        partial_result = {
            "source_pdf": primary_pdf.name, "source_pdfs": source_pdfs,
            "source_sha256": document["source_sha256"],
            "model": config["model"], "prompt_source": "promote.txt 完整提示词",
            "document_title": title, "page_count": document["page_count"],
            "page_counts": document.get("page_counts", {}),
            "paragraph_count": len(document["paragraphs"]),
            "table_count": document.get("table_count", 0),
            "processing_status": "部分完成（失败规范物质将在下次续跑）",
            "processing_warnings": warnings, "relation_graph": relation_graph,
            "compounds": expand_canonical_results(discovered, canonical_results),
        }
        repair_document_result(partial_result, document)
        progress["partial_document_result"] = partial_result
        atomic_write_json(progress_path, progress)
        raise RuntimeError(f"仍有 {len(failed_keys)} 个规范物质待续跑：{', '.join(failed_keys[:5])}")
    compounds = expand_canonical_results(discovered, canonical_results)
    result = {
        "source_pdf": primary_pdf.name, "source_pdfs": source_pdfs,
        "source_sha256": document["source_sha256"],
        "model": config["model"], "prompt_source": "promote.txt 完整提示词",
        "document_title": title, "page_count": document["page_count"],
        "page_counts": document.get("page_counts", {}),
        "paragraph_count": len(document["paragraphs"]), "table_count": document.get("table_count", 0),
        "processing_status": "完成" if not warnings else "完成（有待审核警告）",
        "processing_warnings": warnings, "relation_graph": relation_graph, "compounds": compounds,
    }
    repair_document_result(result, document)
    progress.update({
        "complete": True, "document_result": result, "warnings": warnings,
        "canonical_results": canonical_results, "failed_canonical_keys": [],
    })
    atomic_write_json(progress_path, progress)
    return result


def main() -> int:
    config = load_config()
    api_key = str(config["api_key"]).strip()
    if not api_key:
        atomic_write_json(CONFIG_FILE, DEFAULTS)
        print(f"已创建配置文件 {CONFIG_FILE}，请填写 api_key 后重新运行。", file=sys.stderr)
        return 2
    force = "--force" in sys.argv[1:]
    args = [arg for arg in sys.argv[1:] if not arg.startswith("-")]
    if args:
        target = Path(" ".join(args))
        # 兼容绝对路径、带 data/ 前缀的相对路径、或仅文件名
        pdf_path = next((candidate for candidate in (target, DATA_DIR / target) if candidate.exists()), None)
        if pdf_path is None or pdf_path.suffix.lower() != ".pdf":
            print(f"错误：找不到 PDF 文件：{target}", file=sys.stderr)
            return 3
        candidate_pdfs = sorted(pdf_path.parent.glob("*.pdf"))
        all_groups = group_related_pdfs(candidate_pdfs)
        resolved_target = pdf_path.resolve()
        pdf_groups = [
            group for group in all_groups
            if resolved_target in {member.resolve() for member in group}
        ]
    else:
        pdf_groups = group_related_pdfs(sorted(DATA_DIR.glob("*.pdf")))
    if not pdf_groups:
        print(f"错误：{DATA_DIR} 中没有 PDF。", file=sys.stderr)
        return 3
    system_prompt = load_prompt()
    documents: list[dict[str, Any]] = []
    failed_tasks: list[dict[str, Any]] = []
    for pdf_group in pdf_groups:
        primary_pdf = pdf_group[0]
        group_label = " + ".join(pdf.name for pdf in pdf_group)
        print(f"\n{'=' * 60}\n处理文献组：{group_label}\n{'=' * 60}")
        if len(pdf_group) > 1:
            print("  已识别正文与补充材料，将分别解析并在同一抽取流程中联合检索")
        final_error: Exception | None = None
        for attempt in range(max(1, config["document_retries"])):
            try:
                documents.append(process_pdf_group(pdf_group, system_prompt, api_key, config, force=force))
                final_error = None
                break
            except Exception as exc:
                final_error = exc
                if attempt < config["document_retries"] - 1:
                    delay = min(20, 3 * (attempt + 1))
                    print(
                        f"  文献处理第 {attempt + 1}/{config['document_retries']} 次失败，"
                        f"{delay} 秒后从缓存续跑：{exc}",
                        file=sys.stderr,
                    )
                    time.sleep(delay)
        if final_error is not None:
            print(f"  警告：{group_label} 多次重试后仍失败，流程继续：{final_error}", file=sys.stderr)
            failed_tasks.append({
                "source_pdf": primary_pdf.name,
                "source_pdfs": [pdf.name for pdf in pdf_group],
                "error": str(final_error),
                "retry_on_next_run": True,
                "recorded_at_unix": int(time.time()),
            })
            partial_result: dict[str, Any] | None = None
            try:
                document = parse_pdf_group(pdf_group)
                progress_path = PROGRESS_DIR / f"{progress_key(document, system_prompt, config)}.json"
                if progress_path.exists():
                    saved_progress = json.loads(progress_path.read_text(encoding="utf-8"))
                    partial_result = saved_progress.get("partial_document_result")
            except Exception:
                partial_result = None
            if partial_result:
                partial_result["source_pdfs"] = [pdf.name for pdf in pdf_group]
                partial_result["processing_status"] = "部分完成（下次运行将续跑失败物质）"
                partial_result["processing_warnings"] = list(dict.fromkeys([
                    *partial_result.get("processing_warnings", []), str(final_error),
                ]))
                documents.append(partial_result)
            else:
                fallback_signature = "\n".join(
                    f"{pdf.name}:{hashlib.sha256(pdf.read_bytes()).hexdigest()}" for pdf in pdf_group
                )
                documents.append({
                    "source_pdf": primary_pdf.name,
                    "source_pdfs": [pdf.name for pdf in pdf_group],
                    "source_sha256": hashlib.sha256(fallback_signature.encode("utf-8")).hexdigest(),
                    "model": config["model"], "prompt_source": "promote.txt 完整提示词",
                    "document_title": "无", "page_count": "无", "paragraph_count": "无",
                    "processing_status": "处理失败（下次运行将续跑）",
                    "processing_warnings": [str(final_error)], "compounds": [],
                })
        atomic_write_json(OUTPUT_JSON, {"documents": documents})
    if failed_tasks:
        atomic_write_json(FAILED_TASKS_FILE, {"failed_tasks": failed_tasks})
        print(f"失败任务已记录：{FAILED_TASKS_FILE}")
    else:
        FAILED_TASKS_FILE.unlink(missing_ok=True)
    print(f"\n已完成 {len(documents)} 个文献组；结构化结果已写入：{OUTPUT_JSON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
