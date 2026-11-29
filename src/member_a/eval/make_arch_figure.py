"""Q2 模型结构示意图（论文用）。

按代码实际结构绘制两种融合方式：
    (a) early  5 通道输入层拼接 + 单编码器--解码器（Q1 结构，强基线）
    (b) dual   光学/SAR 双编码器 + 五级通道注意力融合 + 共享解码器

对应实现：src/member_a/train/train_fusion.py（build_model / DualBranchUnet / Fuse / SE）

产物：outputs/figures/q2_arch.png
用法：python -m src.member_a.eval.make_arch_figure
"""

from __future__ import annotations

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle

from src.member_a.common import ROOT

plt.rcParams["font.sans-serif"] = ["SimHei", "Microsoft YaHei"]
plt.rcParams["axes.unicode_minus"] = False

FIG = ROOT / "outputs" / "figures"

C = {
    "in": ("#e8eef7", "#3b6ea5"),
    "enc": ("#dfeae0", "#4f8a5b"),
    "fuse": ("#fbe8d3", "#e08a3c"),
    "dec": ("#e6e0f0", "#7a5fa8"),
    "head": ("#f0f0f0", "#6b6b6b"),
    "out": ("#fdf3d8", "#b58a2b"),
}


def box(ax, x, y, w, h, text, kind, fs=7.0, lw=0.9, rounded=True, weight="normal"):
    """画一个圆角框并居中写文字。"""
    fc, ec = C[kind]
    style = "round,pad=0.002,rounding_size=0.010" if rounded else "square,pad=0.002"
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle=style,
                                fc=fc, ec=ec, lw=lw, mutation_aspect=0.45))
    if text:
        ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
                fontsize=fs, weight=weight, linespacing=1.35)


def arrow(ax, x1, y1, x2, y2, lw=0.85, ls="-", color="#333333"):
    ax.annotate("", xy=(x2, y2), xytext=(x1, y1),
                arrowprops=dict(arrowstyle="-|>", lw=lw, color=color,
                                linestyle=ls, shrinkA=0, shrinkB=0,
                                mutation_scale=7))


def panel_early(ax) -> None:
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.text(0.0, 0.995, "(a) 早期拼接 early：5 通道只在输入层拼接一次（问题一结构，强基线）",
            fontsize=8.6, va="top", ha="left", fontweight="bold",
            fontfamily="Microsoft YaHei")

    # 输入
    box(ax, 0.005, 0.30, 0.145, 0.36,
        "灾后 SAR 1ch\n灾前光学 4ch\n$\\longrightarrow$\n5×512×512", "in", fs=6.8)
    arrow(ax, 0.152, 0.48, 0.198, 0.48)
    ax.text(0.175, 0.515, "5ch", fontsize=5.8, color="#555", ha="center")

    # 单编码器
    box(ax, 0.20, 0.20, 0.145, 0.56,
        "ResNet18\n编码器 E\n\n64\n64\n128\n256\n512", "enc", fs=6.4)
    # 解码器
    box(ax, 0.40, 0.20, 0.145, 0.56,
        "U-Net\n解码器 Dec\n\n256\n128\n64\n32\n16", "dec", fs=6.4)

    # 五级跳连
    for y in (0.695, 0.615, 0.535, 0.455, 0.375):
        arrow(ax, 0.347, y, 0.398, y, lw=0.6, color="#7a5fa8")
    ax.text(0.372, 0.790, "5 级跳连", fontsize=6.0, color="#7a5fa8", ha="center")

    arrow(ax, 0.547, 0.48, 0.593, 0.48)
    ax.text(0.570, 0.515, "16ch", fontsize=5.8, color="#555", ha="center")

    # 输出头
    box(ax, 0.595, 0.33, 0.125, 0.30, "1×1 Conv\n+\nSigmoid", "head", fs=6.6)
    arrow(ax, 0.722, 0.48, 0.758, 0.48)
    box(ax, 0.76, 0.33, 0.155, 0.30, "淹没概率 $p$\n1×512×512", "out", fs=6.8)

    ax.text(0.005, 0.115,
            "ResNet18 编码器 14.3 M；问题一结构（val $\\tau=0.46$，test IoU 0.8057）",
            fontsize=7.2, color="#333")


def panel_dual(ax) -> None:
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    ax.text(0.0, 0.995, "(b) 双分支 + 逐级通道注意力 dual：每一级分辨率各融合一次（本文提出）",
            fontsize=8.6, va="top", ha="left", fontweight="bold",
            fontfamily="Microsoft YaHei")

    rows = [0.845, 0.685, 0.525, 0.365, 0.205]   # 5 级中心
    fh = 0.095                                    # 融合框高

    # 输入
    box(ax, 0.005, 0.735, 0.105, 0.185, "灾前光学\n4×512×512", "in", fs=6.4)
    box(ax, 0.005, 0.185, 0.105, 0.185, "灾后 SAR\n1×512×512", "in", fs=6.4)

    # 双编码器
    box(ax, 0.135, 0.155, 0.070, 0.780, "", "enc")
    box(ax, 0.220, 0.155, 0.070, 0.780, "", "enc")
    ax.text(0.170, 0.545, "ResNet18 编码器（光学）", rotation=90,
            ha="center", va="center", fontsize=6.4)
    ax.text(0.255, 0.545, "ResNet18 编码器（SAR）", rotation=90,
            ha="center", va="center", fontsize=6.4)

    arrow(ax, 0.111, 0.827, 0.133, 0.827)
    arrow(ax, 0.111, 0.278, 0.133, 0.278)
    for y in rows:                       # 编码器 → 融合
        arrow(ax, 0.205, y, 0.258, y, lw=0.6)
        arrow(ax, 0.291, y, 0.336, y, lw=0.6)

    # 五级融合（通道数见页脚）
    for i, y in enumerate(rows):
        box(ax, 0.338, y - fh / 2, 0.075, fh, "$F_{%d}$" % (i + 1), "fuse", fs=7.6)
    # 共享解码器
    box(ax, 0.437, 0.155, 0.080, 0.780, "", "dec")
    ax.text(0.477, 0.545, "U-Net 解码器（共享）", rotation=90,
            ha="center", va="center", fontsize=6.4)
    for y in rows:
        arrow(ax, 0.414, y, 0.435, y, lw=0.6)

    arrow(ax, 0.518, 0.545, 0.556, 0.545)
    box(ax, 0.558, 0.415, 0.105, 0.260, "1×1 Conv\n+\nSigmoid", "head", fs=6.4)
    arrow(ax, 0.664, 0.545, 0.700, 0.545)
    box(ax, 0.702, 0.435, 0.130, 0.220, "淹没概率 $p$\n1×512×512", "out", fs=6.4)

    # F 算子放大说明
    ax.add_patch(Rectangle((0.845, 0.235), 0.150, 0.600, fc="#fffdf6",
                           ec="#e08a3c", lw=0.8, ls="--"))
    ax.text(0.920, 0.800, "融合算子 $F$", fontsize=7.2, ha="center",
            fontweight="bold", fontfamily="Microsoft YaHei")
    ax.text(0.920, 0.860, "五级各执行一次", fontsize=6.0, ha="center", color="#b06a20")
    ax.text(0.920, 0.725,
            "拼接 $[f^{o}_l;f^{s}_l]$\n$\\downarrow$\n1×1 Conv\n(2C → C)\n$\\downarrow$\nBN → ReLU\n$\\downarrow$\nSE (r = 8)\n$\\downarrow$\n重标定输出",
            fontsize=6.4, ha="center", va="top", linespacing=1.6)

    ax.text(0.005, 0.075,
            "五级各融合一次，512$^2$→32$^2$；26.3 M；test IoU 0.8031（与 early 差 0.0008）",
            fontsize=7.2, color="#333")


def main() -> int:
    FIG.mkdir(parents=True, exist_ok=True)
    fig = plt.figure(figsize=(6.9, 6.15))
    ax_a = fig.add_axes([0.025, 0.630, 0.950, 0.340])
    ax_b = fig.add_axes([0.025, 0.035, 0.950, 0.510])
    panel_early(ax_a)
    panel_dual(ax_b)
    fig.savefig(FIG / "q2_arch.png", dpi=200)
    plt.close(fig)
    print("图已生成：outputs/figures/q2_arch.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
