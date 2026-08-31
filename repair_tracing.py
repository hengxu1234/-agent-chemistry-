# -*- coding: utf-8 -*-
"""临时修复脚本：从已有缓存中的 discovered 结果，仅补抽 Tracing 文献 4 个失败规范物质，
避免重复跑 discovery 阶段（历史上在该阶段卡死）。成功后把缓存标记为 complete=True 并重建 document_result。
"""
import json
import sys
import time
from pathlib import Path

import extract_masked_mycotoxins as m

ROOT = Path(__file__).resolve().parent
PDF_PATH = ROOT / "data" / "0827[wt]" / "Tracing the metabolism of HT-2 toxin and T-2 toxin in barley.pdf"
CACHE_PATH = ROOT / ".cache" / "progress" / "0bd981c63668ffdb35a22cb93e423a5eafa7ab2b73855ea955630e6d0dd47726.json"
FAILED_KEYS = ["hydroxyht2metabolite4", "hydroxyht2metabolite5", "t2a", "ht2"]
MAX_ATTEMPTS = 4


def main() -> int:
    config = m.load_config()
    api_key = str(config["api_key"]).strip()
    if not api_key:
        print("错误：config.json 未配置 api_key", file=sys.stderr)
        return 2
    system_prompt = m.load_prompt()

    print("解析 Tracing 文献...")
    document = m.parse_pdf_group([PDF_PATH])
    print(f"  title_hint: {document['title_hint']}")
    print(f"  page_count: {document['page_count']}  paragraphs: {len(document['paragraphs'])}")

    progress = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    discovered = progress["discovered"]
    canonical_results = dict(progress.get("canonical_results", {}))
    warnings = list(progress.get("warnings", []))
    print(f"  缓存：discovered={len(discovered)} canonical_results={len(canonical_results)} "
          f"failed={progress.get('failed_canonical_keys')}")

    relation_graph = m.build_relation_graph(discovered)
    for item in discovered:
        item["relationships"] = [
            edge for edge in relation_graph
            if edge["source"] == item["toxin_name"] or edge["source_key"] == item["canonical_key"]
        ]
    groups = m.build_canonical_groups(discovered)

    still_failed: list[str] = []
    for index, key in enumerate(FAILED_KEYS, 1):
        if key not in groups:
            print(f"  跳过 {key}：不在 discovered 分组中", file=sys.stderr)
            still_failed.append(key)
            continue
        item = groups[key]
        print(f"[{index}/{len(FAILED_KEYS)}] 补抽规范物质 {item['toxin_name']} ({key})")
        done = False
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                canonical_results[key] = m.extract_canonical_compound(
                    PDF_PATH.name, index, item, document, system_prompt, api_key, config,
                )
                print(f"    成功（第 {attempt} 次）")
                done = True
                break
            except Exception as exc:
                print(f"    失败（第 {attempt}/{MAX_ATTEMPTS} 次）：{exc}", file=sys.stderr)
                if attempt < MAX_ATTEMPTS:
                    time.sleep(5 * attempt)
        if not done:
            still_failed.append(key)
            warnings.append(f"规范物质 {item['toxin_name']} 抽取失败（修复脚本重试后）")

    if still_failed:
        print(f"仍有 {len(still_failed)} 个失败，不写 complete：{still_failed}", file=sys.stderr)
        progress.update({
            "canonical_results": canonical_results, "warnings": warnings,
            "failed_canonical_keys": still_failed,
        })
        m.atomic_write_json(CACHE_PATH, progress)
        return 1

    title = str(document["title_hint"])
    if title == "无":
        title = PDF_PATH.stem
    compounds = m.expand_canonical_results(discovered, canonical_results)
    result = {
        "source_pdf": PDF_PATH.name, "source_pdfs": [PDF_PATH.name],
        "source_sha256": document["source_sha256"],
        "model": config["model"], "prompt_source": "promote.txt 完整提示词",
        "document_title": title, "page_count": document["page_count"],
        "page_counts": document.get("page_counts", {}),
        "paragraph_count": len(document["paragraphs"]), "table_count": document.get("table_count", 0),
        "processing_status": "完成" if not warnings else "完成（有待审核警告）",
        "processing_warnings": warnings, "relation_graph": relation_graph, "compounds": compounds,
    }
    m.repair_document_result(result, document)
    progress.update({
        "complete": True, "document_result": result, "warnings": warnings,
        "canonical_results": canonical_results, "failed_canonical_keys": [],
        "discovered": discovered,
    })
    m.atomic_write_json(CACHE_PATH, progress)
    print(f"完成：Tracing 缓存已标记 complete=True，compounds={len(compounds)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
