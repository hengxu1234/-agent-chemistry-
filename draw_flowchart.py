# -*- coding: utf-8 -*-
"""绘制《隐蔽型真菌毒素智能提取系统 处理流程》流程图 PNG。"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, FancyArrowPatch

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

OUT = r"D:\Users\许恒\Desktop\引力波智谱\粮科院\outputs\系统处理流程图.png"

LOCAL = dict(fill="#E6F1FB", edge="#185FA5", text="#0C447C", sub="#185FA5")
API_DISC = dict(fill="#FAEEDA", edge="#BA7517", text="#633806", sub="#854F0B")
API_MAIN = dict(fill="#FCEBEB", edge="#A32D2D", text="#791F1F", sub="#A32D2D")

NODES = [
    ("1 启动编排 run_all.py", "本地 · 统一入口", LOCAL),
    ("2 文档解析 pdfplumber", "本地 · 正文 / 表格 / 图注", LOCAL),
    ("3 目录扫描 discovery", "API · 目录级发现", API_DISC),
    ("4 规范物质分组", "本地 · 名称归并去重", LOCAL),
    ("5 物质中心 Context Pack 召回", "本地 · BM25 + 多路证据", LOCAL),
    ("6 单物质主抽取 + 按需补查", "API · 单次全字段抽取", API_MAIN),
    ("7 证据校验 → Excel / Word 输出", "本地 · 分篇 / 总表 / 汇总", LOCAL),
    ("8 图片提取（按图注编号）", "本地 · 自动归档到 outputs/images/", LOCAL),
]

fig, ax = plt.subplots(figsize=(9, 14), dpi=150)
ax.set_xlim(0, 100)
ax.set_ylim(-18, 142)
ax.axis("off")

ax.text(50, 137, "粮科院隐蔽型真菌毒素智能提取系统 —— 处理流程",
        ha="center", va="center", fontsize=19, fontweight="bold", color="#0E3F8C")

legend_items = [
    ("本地确定性处理", "#E6F1FB", "#185FA5"),
    ("API · 目录发现", "#FAEEDA", "#BA7517"),
    ("API · 语义抽取", "#FCEBEB", "#A32D2D"),
]
item_w = 26
legend_y = 131.4
for i, (label, fill, edge) in enumerate(legend_items):
    x0 = 50 - (3 * item_w) / 2 + i * item_w
    ax.add_patch(FancyBboxPatch((x0, legend_y), 1.6, 1.6, boxstyle="round,pad=0.15",
                                linewidth=1.0, edgecolor=edge, facecolor=fill))
    ax.text(x0 + 2.1, legend_y + 0.8, label, ha="left", va="center", fontsize=10.5, color="#1A2230")

box_w, box_h = 64, 8.5
centers = [108, 91, 74, 57, 40, 23, 6, -11]
for (title, sub, c), cy in zip(NODES, centers):
    x0, y0 = 50 - box_w / 2, cy - box_h / 2
    patch = FancyBboxPatch((x0, y0), box_w, box_h,
                           boxstyle="round,pad=0.6,rounding_size=1.2",
                           linewidth=1.6, edgecolor=c["edge"], facecolor=c["fill"])
    ax.add_patch(patch)
    ax.text(50, cy + 1.6, title, ha="center", va="center",
            fontsize=13.5, fontweight="bold", color=c["text"])
    ax.text(50, cy - 3.0, sub, ha="center", va="center",
            fontsize=11, color=c["sub"])

for i in range(len(centers) - 1):
    y_top = centers[i] - box_h / 2 - 1.2
    y_bot = centers[i + 1] + box_h / 2 + 1.2
    ax.add_patch(FancyArrowPatch((50, y_top), (50, y_bot),
                                 arrowstyle="-|>", mutation_scale=18,
                                 linewidth=1.8, color="#888780"))

fig.savefig(OUT, bbox_inches="tight", facecolor="white")
print("已生成:", OUT)
