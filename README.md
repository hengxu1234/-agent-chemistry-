# 隐蔽型真菌毒素文献信息智能提取流水线

基于大语言模型（DeepSeek）的文献信息自动化提取工具，面向**隐蔽型/改性真菌毒素（masked/modified mycotoxins）**研究成果的结构化整理。从原始 PDF 中自动识别并抽取各物质的质谱、代谢路径、反应条件等信息，最终产出可追溯、可人工复核的 Excel 与 Word 报告。

## 功能特性

- **多文献联合处理**：自动识别正文与补充材料（SI）并按文献组联合检索
- **物质中心抽取**：先做全文目录扫描（discovery），再对每个规范物质执行一次上下文抽取，避免重复计费
- **高可追溯性**：每个字段附带 `evidence`、页码、段落 ID、置信度与复核建议，支持自动初审
- **离线缓存续跑**：API 请求与文献进度双重缓存，断网/中断后重启即可从缓存继续，不重复调用
- **一键输出**：自动生成毒素 Excel（分篇表 + 汇总表 + 总表）、代谢图提取、Word 报告

## 工作流

1. **提取** `extract_masked_mycotoxins.py` — 解析 PDF，调用 DeepSeek 提取结构化 JSON
2. **Excel** `build_toxin_excel.py` — 生成分篇 / 汇总 / 总表
3. **图片** `extract_pdf_images.py` — 提取 PDF 中的代谢路径图等关键图片
4. **Word** `build_toxin_word.py` — 生成最终 Word 报告

补充工具：
- `build_from_cache.py` — 离线重建模式：不调用模型，仅从缓存重建结果并重新生成输出
- `repair_tracing.py` — 针对部分失败文献，仅补抽失败物质并标记完成

## 快速开始

```bash
# 安装依赖
pip install pdfplumber pypdf openpyxl python-docx

# 配置 config.json（填入 DeepSeek api_key）
python extract_masked_mycotoxins.py
python build_toxin_excel.py
python extract_pdf_images.py
python build_toxin_word.py
```

## 环境变量

支持通过环境变量覆盖输入输出目录（便于批量处理不同数据集）：

| 变量 | 说明 |
|---|---|
| `LKY_DATA_DIR` | PDF 输入目录，默认 `data/` |
| `LKY_OUTPUT_JSON` | 提取结果 JSON 路径，默认 `llm_extraction.json` |
| `LKY_OUTPUT_DIR` | 输出目录，默认 `outputs/` |

## 技术栈

Python · pdfplumber · pypdf · DeepSeek API · openpyxl · python-docx

## 说明

每个提取结果都标记了 `review_status` / `review_notes`，供人工终审；
部分自动索引或低置信度字段会保留原文证据供复核，未经确认不宜直接作为结论使用。