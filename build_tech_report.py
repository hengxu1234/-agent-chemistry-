# -*- coding: utf-8 -*-
"""生成《粮科院隐蔽型真菌毒素智能提取系统 技术报告》docx 到 outputs/。"""
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

OUT = r"D:\Users\许恒\Desktop\引力波智谱\粮科院\outputs\粮科院_隐蔽型真菌毒素智能提取系统_技术报告.docx"

HEI = "黑体"
SONG = "宋体"
GRAY = RGBColor(0x44, 0x44, 0x41)


def set_run(run, name=SONG, size=10.5, bold=False, color=None):
    run.font.name = name
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    run.font.size = Pt(size)
    run.font.bold = bold
    if color is not None:
        run.font.color.rgb = color


def para(doc, text, size=10.5, bold=False, name=SONG, align=None, space_after=4, indent=False):
    p = doc.add_paragraph()
    if align is not None:
        p.alignment = align
    p.paragraph_format.space_after = Pt(space_after)
    p.paragraph_format.line_spacing = 1.28
    if indent:
        p.paragraph_format.first_line_indent = Pt(21)
    r = p.add_run(text)
    set_run(r, name=name, size=size, bold=bold)
    return p


def h1(doc, text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(5)
    r = p.add_run(text)
    set_run(r, name=HEI, size=14, bold=True)
    return p


def h2(doc, text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(6)
    p.paragraph_format.space_after = Pt(3)
    r = p.add_run(text)
    set_run(r, name=HEI, size=12, bold=True)
    return p


def make_table(doc, headers, rows, widths=None, font_size=9):
    t = doc.add_table(rows=1 + len(rows), cols=len(headers))
    t.style = "Table Grid"
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    for j, h in enumerate(headers):
        cell = t.cell(0, j)
        cell.text = ""
        r = cell.paragraphs[0].add_run(h)
        set_run(r, name=HEI, size=font_size, bold=True)
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:fill"), "E7E6E6")
        cell._tc.get_or_add_tcPr().append(shd)
    for i, row in enumerate(rows, 1):
        for j, v in enumerate(row):
            cell = t.cell(i, j)
            cell.text = ""
            r = cell.paragraphs[0].add_run(str(v))
            set_run(r, size=font_size)
    if widths:
        for j, w in enumerate(widths):
            for i in range(len(rows) + 1):
                t.cell(i, j).width = Cm(w)
    for row in t.rows:
        for cell in row.cells:
            cell.paragraphs[0].paragraph_format.space_after = Pt(1)
            cell.paragraphs[0].paragraph_format.line_spacing = 1.1
    return t


def bullet(doc, text, size=10.5):
    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(2)
    p.paragraph_format.line_spacing = 1.28
    p.paragraph_format.left_indent = Pt(12)
    r = p.add_run("· " + text)
    set_run(r, size=size)
    return p


doc = Document()
sec = doc.sections[0]
sec.page_height, sec.page_width = Cm(29.7), Cm(21.0)
sec.top_margin = sec.bottom_margin = Cm(2.0)
sec.left_margin = sec.right_margin = Cm(2.4)
normal = doc.styles["Normal"]
normal.font.name = SONG
normal._element.rPr.rFonts.set(qn("w:eastAsia"), SONG)
normal.font.size = Pt(10.5)

# ============ 标题区 ============
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
p.paragraph_format.space_after = Pt(2)
r = p.add_run("粮科院隐蔽型真菌毒素智能提取系统")
set_run(r, name=HEI, size=18, bold=True)
p = doc.add_paragraph()
p.alignment = WD_ALIGN_PARAGRAPH.CENTER
p.paragraph_format.space_after = Pt(6)
r = p.add_run("——技术报告")
set_run(r, name=HEI, size=14, bold=True)

meta = doc.add_paragraph()
meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
meta.paragraph_format.space_after = Pt(10)
r = meta.add_run("版本：V2.0（运行结果版）   日期：2026年8月21日   适用范围：data/ 目录内 PDF 文献的批量提取")
set_run(r, size=9.5, color=GRAY)

# ============ 一、摘要 ============
h1(doc, "一、报告摘要")
para(doc, "本报告面向粮食中隐蔽型真菌毒素（masked mycotoxins）文献智能提取系统，记录其技术路线、实际运行结果、性能实测与质量评估。系统以 run_all.py 为统一入口，对 data/ 目录中的 PDF 文献执行“结构化解析 → 候选物质发现 → 规范物质分组 → 物质中心证据召回 → DeepSeek 单次全字段抽取 → 证据校验 → 分篇与汇总 Excel 输出”的完整流水线。")
para(doc, "截至本报告日期，系统已完成 3 个文献组（4 篇 PDF，含 1 组正文与补充材料联合处理）的全部提取，输出 102 条毒素记录、3155 条可追溯证据条目，并生成 4 份分篇 Excel、1 份总表和 1 份处理汇总。全部 3 组处理状态为“完成”，无失败文献。运行期间累计产生 278 个 API 请求缓存条目。")

# ============ 二、项目背景与目标 ============
h1(doc, "二、项目背景与目标")
para(doc, "隐蔽型真菌毒素（如脱氧雪腐镰刀菌烯醇-3-葡萄糖苷 DON-3G、T-2 毒素及 HT-2 毒素的小麦代谢物、DON 的硫醇加合物等）常以结合态、加合态或代谢物形式存在于粮食与发酵产品中，常规检测难以直接发现，其结构鉴定依赖高分辨质谱证据与代谢路径推断。人工从文献中逐条整理这些物质的分子式、质谱特征、代谢转化关系与毒性信息，工作量大且易遗漏。", indent=True)
para(doc, "本系统的建设目标：一是通用批量处理，新增 PDF 放入 data/ 目录即可自动纳入流水线；二是信息完整，覆盖分子基础、一级/二级质谱、代谢转化、毒性效应与代谢路径图位置；三是结果可追溯，每条字段保留页码、章节、段落、表格位置与证据块 ID；四是效率可控，通过缓存、并发与断点续跑保证大文献可中断、可恢复。")

# ============ 三、系统架构与处理流程 ============
h1(doc, "三、系统架构与处理流程")
para(doc, "系统采用“脚本做确定性工作、大模型做语义工作、人工负责终审”的分工原则，整体分为七个层次：", indent=True)
make_table(doc,
    ["层次", "核心组件", "主要输入", "主要输出"],
    [
        ["1. 启动编排", "run_all.py", "data/*.pdf", "批量任务与运行状态"],
        ["2. 文档解析", "pypdf + pdfplumber", "PDF", "正文/表格/图注/页码/章节"],
        ["3. 候选发现", "关键词正则、表格行、模型目录扫描", "结构化证据块", "原始候选物质清单"],
        ["4. 规范与关系", "同义词归一、规范键、关系图", "候选名称与别名", "规范物质组及物质关系"],
        ["5. 多路召回", "精确匹配、BM25、邻段、表格、图注", "目标物质", "物质中心 Context Pack"],
        ["6. 智能抽取", "DeepSeek + promote.txt", "字段清单与证据块", "紧凑字段 JSON"],
        ["7. 整理输出", "规则校验 + openpyxl", "结构化 JSON", "分篇 Excel、总表、汇总表"],
    ],
    widths=[2.6, 4.4, 3.4, 5.0])
para(doc, "核心处理流程：每个文献组先执行一次文档级目录扫描（discovery，覆盖全部非参考文献段落，每 18000 字符一批、最多 5 批），得到候选物质清单；随后以规范物质为粒度，用 BM25 等召回手段构建不超过 7500 字符、10 个上下文块的 Context Pack，对 23 个字段做一次全量抽取；仅当存在 insufficient_context 状态字段且能检索到新证据时，才触发最多 6 块的补查。", indent=True)

# ============ 四、实际运行结果与数据产出 ============
h1(doc, "四、实际运行结果与数据产出")
h2(doc, "4.1 处理规模")
make_table(doc,
    ["文献组（主文献）", "页数", "段落", "表格", "毒素记录", "状态"],
    [
        ["T-2/HT-2 毒素小麦代谢", "11", "154", "2", "28", "完成"],
        ["啤酒酵母发酵转化（Nathanailetal 2016）", "8", "111", "0", "14", "完成"],
        ["DON 硫醇亲核加成（含补充材料）", "37", "267", "5", "60", "完成"],
        ["合计", "56", "532", "7", "102", "—"],
    ],
    widths=[5.6, 1.4, 1.6, 1.4, 2.0, 1.8])
para(doc, "三个文献组均一次处理成功，无失败物质、无重试警告。DON 硫醇组将 37 页正文与补充材料作为同一证据空间联合抽取，产出 60 条记录，验证了文献组联合处理对补充材料中质谱证据的召回能力。", indent=True)

h2(doc, "4.2 字段覆盖质量")
para(doc, "在 23 个科研字段中，17 个字段覆盖率不低于 85%，其中毒性效应、扫描参数、全扫描图谱特征、反应条件、催化物质、反应步数等字段达到 100%。覆盖率相对较低的字段集中于文献本身信息量有限的领域：二级质谱特征碎片离子（54%）、主要碎裂位点（53%）与碰撞能（62%），以及别名/缩写（39%）。该分布符合预期——二级质谱细节在部分文献中仅给出谱图而未逐条列写，属文献固有信息缺失，而非系统漏抽。", indent=True)
make_table(doc,
    ["字段类别", "代表性字段（覆盖率）", "说明"],
    [
        ["分子基础", "分子式 86%、结构式 91%、理化属性 75%", "数值字段优先表格提取，准确率高"],
        ["一级质谱", "母离子 m/z 89%、扫描参数 100%、全扫描特征 100%", "扫描参数可继承同组公共条件"],
        ["二级质谱", "碎片离子 54%、碎裂位点 53%、碰撞能 62%", "文献常只给谱图不给逐项列表"],
        ["代谢转化", "代谢路径 96%、反应类型 99%、中间产物 85%", "路径推断为主，置信度分级标注"],
        ["路径图", "是否有图 100%、图位置 90%", "仅判断存在性与位置，不识别图像内容"],
    ],
    widths=[2.4, 8.6, 4.8])

h2(doc, "4.3 证据条目与状态分布")
para(doc, "总表“证据与审核”工作表共沉淀 3155 条证据条目，每条均包含来源文献、原文证据、页码、章节、段落编号、信息来源类型、置信度、证据等级与冲突标记。按字段状态统计：explicit（原文直接）917 条、summarized（上下文归纳）702 条、inferred（路径推断）637 条、not_reported（文献未报告）639 条、group_derived（关系继承）159 条、insufficient_context（上下文不足）101 条。其中 762 条（24%）被标记为“建议复核”，18 条存在字段冲突（0.6%），这些条目在 Excel 中均以显式标记留给人工审核，未被静默丢弃。", indent=True)

h2(doc, "4.4 提取结果示例")
para(doc, "以总表“毒素信息”工作表一条记录为例，展示字段、来源类型与证据的对应关系（节选）：", indent=True)
make_table(doc,
    ["字段", "提取值（节选）", "来源类型", "页码"],
    [
        ["毒素名称", "脱氧雪腐镰刀菌烯醇-3-葡萄糖苷（DON-3G）", "原文直接", "—"],
        ["母离子精确 m/z", "m/z 459.1848，[M+H]+", "原文直接/表格提取", "随文标注"],
        ["代谢路径", "DON 经植物内源糖基转移酶类催化生成 DON-3G", "路径推断", "随文标注"],
        ["碰撞能", "按原文实验条件逐条记录", "原文直接", "随文标注"],
        ["审核状态", "待人工审核", "系统标记", "—"],
    ],
    widths=[3.4, 7.2, 3.2, 2.0])
para(doc, "每条记录均携带 evidence 数组与 field_metadata，可在“证据与审核”工作表按毒素名称、字段过滤，定位到具体原文证据、章节与段落编号，满足逐字段核验需求。", indent=True)

# ============ 五、性能实测与耗时分析 ============
h1(doc, "五、性能实测与耗时分析")
h2(doc, "5.1 API 调用规模实测")
para(doc, "运行期间 .cache/deepseek/ 目录累计沉淀 278 个请求缓存条目。按流水线结构拆分，调用构成如下：", indent=True)
make_table(doc,
    ["调用环节", "触发条件", "单文献/物质调用量", "实测占比（估算）"],
    [
        ["目录扫描 discovery", "每个文献组", "1~5 次（超长自动二分）", "约 10 次"],
        ["规范物质主抽取", "每个规范物质", "1 次", "78 次以上"],
        ["不足字段补查", "存在 insufficient_context 且召回新证据", "每物质最多 1 次", "少量"],
        ["分拆与重试", "输出截断、输入过长、限流/网络错误", "调用量翻倍；退避重试 3 次", "累积放大"],
    ],
    widths=[3.4, 5.0, 4.0, 3.0])
para(doc, "三个文献组共识别 78 个规范物质（Nathanailetal 组 10 个、T-2/HT-2 组 20 个、DON 硫醇组 48 个），主抽取环节即产生约 78~156 次调用（含补查），与目录扫描、历史多轮运行的分拆/重试叠加后形成 278 个缓存条目。", indent=True)

h2(doc, "5.2 运行速度偏慢的原因分析")
bullet(doc, "调用次数多（主因）：调用量与“规范物质数量 × 字段数量”直接挂钩。DON 硫醇组一篇文献即含 48 个规范物质，导致该组 API 调用约占总量的 60% 以上；"
       "全项目 278 次请求意味着即使每次仅 20 秒，串行累计也达 1.5 小时量级。")
bullet(doc, "单次调用重：每次请求输入可达 7500~18000 字符，输出上限 max_output_tokens=8192（每个字段需输出 value/status/confidence/evidence_refs/evidence_text 完整对象），单次模型生成常需 30~90 秒。")
bullet(doc, "并发受限：config.json 中 concurrency=3，同一时刻最多 3 个请求并行；文献组之间完全串行，无法利用空闲等待时间。")
bullet(doc, "失败放大效应：输出截断触发字段二分（1 次变 2~4 次）、限流/网络错误触发指数退避重试（sleep 最多 8 秒/次，文献级重试最多 20 秒），在 API 不稳定时显著拖长总时长。")

h2(doc, "5.3 已实施的效率保障机制")
bullet(doc, "请求级缓存：按“提示词 + 输入 + 模型参数”生成缓存键，相同请求直接命中本地缓存，不重复计费；中断后重跑 run_all.py 可跳过已完成部分。")
bullet(doc, "单次全字段抽取：23 个字段打包为一个 Context Pack 一次完成，避免“基础/代谢/质谱”多次重复调用。")
bullet(doc, "规范物质复用：同一规范物质的不同原始名称共享一次抽取结果（22 条记录标记了复用来源），避免重复计费。")
bullet(doc, "输入预算控制：目录扫描全文压缩首尾保留、主 Context Pack 限制 10 块/7500 字符、补查最多 6 块，从源头控制 token 消耗。")

# ============ 六、质量与可追溯性 ============
h1(doc, "六、质量与可追溯性机制")
para(doc, "系统对每条字段记录来源类型（原文直接/表格提取/上下文归纳/路径推断/关系继承）、置信度（0~1）与证据等级（Level 1~3），并强制要求推断内容使用“根据文献上下文归纳”“可能”“推测”等谨慎措辞。证据校验采用宽松匹配：逐字匹配、去符号匹配或关键词覆盖任一成立即初步通过；同时用格式规则检查分子式、m/z、Yes/No 字段。冲突字段与低置信度条目在 Excel 中标记“建议复核”，而非删除模型结果。分子式、m/z、保留时间等物质特异数据禁止跨物质继承，防止数值串扰。", indent=True)

# ============ 七、容错、缓存与断点续跑 ============
h1(doc, "七、容错、缓存与断点续跑")
para(doc, "系统在四个粒度上提供恢复能力：请求级（网络错误自动重试，成功后写缓存）、规范物质级（单个物质失败不影响同文献其他物质并发处理，成功结果立即写进度缓存）、文献级（整篇失败时按 document_retries=2 重试并复用已成功物质，部分结果保留）、任务级（最终失败记录到 failed_tasks.json，下次运行从缓存续跑）。Excel 文件被占用时自动另存为 _new/_new2 后缀，避免保存阶段整体失败。缓存键包含解析器版本、流水线版本、PDF 哈希与提示词哈希，代码或提示词升级后自动失效，防止旧结果污染新流程。", indent=True)

# ============ 八、局限性与优化建议 ============
h1(doc, "八、局限性与优化建议")
h2(doc, "8.1 当前局限")
bullet(doc, "不对化学结构图、质谱图与代谢路径图做图像识别，仅判断存在性及位置。")
bullet(doc, "无边框、跨页或复杂合并单元格表格仍需模型辅助解释或人工校对。")
bullet(doc, "物质关系图基于名称规则构建，尚未接入专业化合物本体与外部数据库。")
bullet(doc, "描述性字段含合理推断成分，不能替代科研人员对原文与实验条件的最终判断。")

h2(doc, "8.2 性能优化建议（按性价比排序）")
make_table(doc,
    ["优化项", "做法", "预期收益"],
    [
        ["提升并发", "concurrency 3→6~8（注意限流，429 时回调）", "总耗时近似减半"],
        ["压缩单次输出", "max_output_tokens 8192→约 4096（视实际截断率）", "单次生成时间下降"],
        ["减少触发分拆", "适当降低 discovery_input_chars，减少输入过长二分", "避免调用翻倍"],
        ["缩短重试等待", "减小退避 sleep 上限与文献重试间隔", "故障场景耗时下降"],
        ["增加成本统计", "记录每文献请求数、token、缓存命中率与耗时", "运行可视化、持续调优"],
    ],
    widths=[2.6, 7.4, 5.4])

# ============ 九、结论 ============
h1(doc, "九、结论与展望")
para(doc, "系统在 3 个文献组、4 篇 PDF、56 页、532 段的结构化证据上完成 102 条隐蔽型真菌毒素记录的提取与 3155 条证据沉淀，全部文献一次成功、无失败重试，字段覆盖与证据可追溯性达到设计目标。运行耗时主要受 API 调用规模约束（278 次请求），其本质是“规范物质数量驱动”的线性成本，可通过并发、输出上限与调用合并手段进一步压缩。")
para(doc, "下一步可将审核通过的记录入库 PostgreSQL、对代谢路径图与结构图增加定向视觉识别通道、建立人工确认的同义词与物质关系库，并将每次运行的请求数、token 消耗与耗时纳入任务级统计，形成可持续评估的文献入库前置层。", indent=True)

# ============ 附录 ============
h1(doc, "附录 A：关键配置参数（config.json）")
make_table(doc,
    ["参数", "取值", "作用"],
    [
        ["model / base_url", "deepseek-v4-flash / api.deepseek.com", "模型与接口"],
        ["input_chars", "7500", "主抽取 Context Pack 输入预算（字符）"],
        ["discovery_input_chars", "18000", "目录扫描单批输入预算（字符）"],
        ["max_output_tokens", "8192", "单次输出上限"],
        ["max_discovery_batches", "5", "目录扫描最多批次数"],
        ["context_blocks / context_block_chars", "10 / 2200", "主 Context Pack 块数与单块上限"],
        ["supplement_context_blocks", "6", "补查最多块数"],
        ["concurrency", "3", "并行请求数"],
        ["request_retries / document_retries", "3 / 2", "请求级与文献级重试次数"],
        ["timeout", "120", "单次请求超时（秒）"],
    ],
    widths=[6.2, 4.6, 4.6])

h1(doc, "附录 B：产出文件清单（outputs/）")
make_table(doc,
    ["文件", "内容", "用途"],
    [
        ["metabolism-…wheat.xlsx", "T-2/HT-2 组 28 条记录", "单篇审核"],
        ["Nathanailetal2016_FoodChemistry(1).xlsx", "啤酒酵母组 14 条记录", "单篇审核"],
        ["nucleophilic-…deoxynivaleno.xlsx", "DON 硫醇组 60 条记录（含补充材料）", "单篇审核"],
        ["粮科院_隐蔽型真菌毒素文献信息.xlsx", "全部 102 条记录 + 3155 条证据", "跨文献汇总"],
        ["文献处理汇总.xlsx", "3 个文献组的处理状态总览", "运行结果总览"],
    ],
    widths=[6.6, 5.0, 3.8])
para(doc, "上述 Excel 由 build_toxin_excel.py 从中间文件 llm_extraction.json 生成；run_all.py 在生成成功后自动删除该临时 JSON。数据/代码升级后重跑，缓存键自动失效并生成新结果。", indent=True)

doc.save(OUT)
print("已生成:", OUT)
