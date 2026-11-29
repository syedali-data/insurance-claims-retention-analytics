"""
Shared matplotlib style for every chart in the project, so the notebooks, README images and
any exported figure look like one system: thin marks, recessive grid, left-aligned titles,
a fixed categorical colour order (never cycled) and grey for context series.
"""
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, PercentFormatter

# categorical slots in fixed order (colour-blind-safe adjacent pairs)
PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600"]
CONTEXT = "#b8b8b8"          # grey for series that are context, not the story
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e8e8e8"
SHADE = "#f1f1f1"

FIG_DIR = Path(__file__).resolve().parents[1] / "reports" / "figures"


def apply_style():
    plt.rcParams.update({
        "figure.dpi": 110, "savefig.dpi": 160, "savefig.bbox": "tight",
        "font.size": 10, "axes.titlesize": 12, "axes.titleweight": "bold", "axes.titlelocation": "left",
        "axes.titlepad": 12, "axes.labelcolor": TEXT_2, "axes.edgecolor": GRID, "text.color": TEXT,
        "xtick.color": TEXT_2, "ytick.color": TEXT_2, "xtick.major.size": 0, "ytick.major.size": 0,
        "axes.spines.top": False, "axes.spines.right": False, "axes.spines.left": False,
        "axes.grid": True, "axes.grid.axis": "y", "grid.color": GRID, "grid.linewidth": 0.8,
        "lines.linewidth": 2, "legend.frameon": False, "axes.axisbelow": True,
        "axes.prop_cycle": plt.cycler(color=PALETTE),
    })


def pct_axis(ax, axis="y", decimals=0):
    fmt = PercentFormatter(1.0, decimals=decimals)
    (ax.yaxis if axis == "y" else ax.xaxis).set_major_formatter(fmt)


def thousands_axis(ax, axis="y"):
    fmt = FuncFormatter(lambda v, _: f"{v:,.0f}")
    (ax.yaxis if axis == "y" else ax.xaxis).set_major_formatter(fmt)


def hbar_style(ax):
    """Horizontal bar charts: grid on x, category labels on y."""
    ax.grid(axis="y", visible=False)
    ax.grid(axis="x", visible=True)
    ax.spines["bottom"].set_visible(False)


def label_hbars(ax, bars, fmt="{:.1%}"):
    for b in bars:
        ax.annotate(fmt.format(b.get_width()), (b.get_width(), b.get_y() + b.get_height() / 2),
                    xytext=(4, 0), textcoords="offset points", va="center", fontsize=9, color=TEXT)


def label_vbars(ax, bars, fmt="{:.1%}"):
    for b in bars:
        ax.annotate(fmt.format(b.get_height()), (b.get_x() + b.get_width() / 2, b.get_height()),
                    xytext=(0, 3), textcoords="offset points", ha="center", fontsize=9, color=TEXT)


def save(fig, name):
    FIG_DIR.mkdir(parents=True, exist_ok=True)
    fig.savefig(FIG_DIR / f"{name}.png", facecolor="white")
