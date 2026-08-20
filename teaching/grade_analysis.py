"""学情分析 — 成绩表程序化统计与可视化（教学事务工具箱，v2.18）。

程序化真值纪律：统计/图表全部 pandas/csv + matplotlib 计算，结论由规则模板生成，
不引入 LLM 编造数字。csv 经 server 上传管道校验后进入本模块。
"""

import csv
import io
import os
import time
import uuid
from typing import Any

_SCORE_HEADER_HINTS = ("分数", "成绩", "得分", "score", "grade", "mark", "分")
_CLASS_HEADER_HINTS = ("班级", "班", "class")
_PASS_LINE = 60
_BUCKETS = [(0, 60, "0-59"), (60, 70, "60-69"), (70, 80, "70-79"), (80, 90, "80-89"), (90, 101, "90-100")]

_FONT_CANDIDATES = ("Microsoft YaHei", "SimHei", "PingFang SC", "Noto Sans CJK SC", "sans-serif")


def _to_float(text: Any) -> float | None:
    try:
        v = float(str(text).strip())
        return v if 0 <= v <= 200 else None  # 分数越界视为非分数列
    except (TypeError, ValueError):
        return None


def parse_grade_table(csv_text: str) -> tuple[list[dict[str, str]], str, str | None]:
    """解析成绩 csv，启发式识别表头与分数/班级列。

    返回 (行列表, 分数列名, 班级列名或 None)。
    表头识别：首行全为数值 → 无表头（生成 col0..colN，分数列默认最后一列）；
    否则首行为表头（分数列按关键词匹配，失败则默认最后一列）。
    """
    reader = csv.reader(io.StringIO(csv_text))
    raw = [r for r in reader if r and any(c.strip() for c in r)]
    if not raw:
        return [], "", None
    n_cols = max(len(r) for r in raw)
    # 分数列 = 整表数值占比最高的列（对「姓名,分数」类无表头数据同样鲁棒）
    numeric_count = [0] * n_cols
    for r in raw:
        for i, cell in enumerate(r):
            if _to_float(cell) is not None:
                numeric_count[i] += 1
    score_idx = max(range(n_cols), key=lambda i: numeric_count[i])
    # 表头判定：分数列首行单元格是数值 → 无表头（首行即数据）；否则首行为表头
    first_cell_numeric = _to_float(raw[0][score_idx]) is not None if len(raw[0]) > score_idx else False
    if first_cell_numeric:
        header = [f"col{i}" for i in range(n_cols)]
        rows = raw
        score_col = header[score_idx]
        class_col = None
    else:
        header = [c.strip() or f"col{i}" for i, c in enumerate(raw[0])]
        while len(header) < n_cols:
            header.append(f"col{len(header)}")
        rows = raw[1:]
        # 重名列去重：同名列名按出现顺序加后缀
        seen: dict[str, int] = {}
        uniq: list[str] = []
        for h in header:
            if h in seen:
                seen[h] += 1
                uniq.append(f"{h}.{seen[h]}")
            else:
                seen[h] = 0
                uniq.append(h)
        header = uniq
        score_col = next((h for h in header if any(k in h.lower() for k in _SCORE_HEADER_HINTS)), header[score_idx])
        class_col = next((h for h in header if any(k in h.lower() for k in _CLASS_HEADER_HINTS)), None)

    out: list[dict[str, str]] = []
    for r in rows:
        d: dict[str, str] = {}
        for i, cell in enumerate(r):
            if i < len(header):
                d[header[i]] = cell.strip()
        out.append(d)
    return out, score_col or "", class_col


def compute_stats(rows: list[dict[str, str]], score_col: str, class_col: str | None = None) -> dict[str, Any]:
    """核心统计：人数/平均分/及格率/最高/最低/分数段/班级分组。全部程序化。"""
    scored: list[float] = []
    for r in rows:
        v = _to_float(r.get(score_col, ""))
        if v is not None:
            scored.append(v)
    if not scored:
        return {"error": "未检测到有效分数数据", "n": 0}
    n = len(scored)
    avg = round(sum(scored) / n, 1)
    passed = sum(1 for s in scored if s >= _PASS_LINE)
    buckets: dict[str, int] = {}
    for lo, hi, label in _BUCKETS:
        buckets[label] = sum(1 for s in scored if lo <= s < hi)
    classes: list[dict[str, Any]] = []
    if class_col:
        groups: dict[str, list[float]] = {}
        for r in rows:
            v = _to_float(r.get(score_col, ""))
            c = r.get(class_col, "").strip() or "（未填）"
            if v is not None:
                groups.setdefault(c, []).append(v)
        for c, vals in groups.items():
            if not vals:
                continue
            classes.append({
                "class": c,
                "n": len(vals),
                "avg": round(sum(vals) / len(vals), 1),
                "pass_rate": round(sum(1 for s in vals if s >= _PASS_LINE) / len(vals) * 100, 1),
            })
        classes.sort(key=lambda x: -x["avg"])
    return {
        "n": n,
        "avg": avg,
        "max": max(scored),
        "min": min(scored),
        "passed": passed,
        "pass_rate": round(passed / n * 100, 1),
        "buckets": buckets,
        "classes": classes,
    }


def render_grade_chart(stats: dict[str, Any], generated_dir: str) -> str:
    """分数段柱状图 + 及格率 → PNG 产物（进程内 Agg 渲染，自产代码无恶意面）。

    返回文件名；失败返回空串（不阻断统计结果）。
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    # matplotlib 按 font.sans-serif 列表顺序自动选取第一个可用字体（中文字体 fallback）
    plt.rcParams["font.sans-serif"] = list(_FONT_CANDIDATES)
    plt.rcParams["axes.unicode_minus"] = False
    try:
        labels = [b for _, _, b in _BUCKETS]
        counts = [stats["buckets"].get(b, 0) for b in labels]
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 4))
        bars = ax1.bar(labels, counts, color="#4f8ef7")
        ax1.set_title("分数段分布")
        ax1.set_xlabel("分数段")
        ax1.set_ylabel("人数")
        for bar, c in zip(bars, counts):
            ax1.text(bar.get_x() + bar.get_width() / 2, bar.get_height(), str(c),
                     ha="center", va="bottom", fontsize=9)
        ax2.pie([stats["pass_rate"], 100 - stats["pass_rate"]],
                labels=["及格", "未及格"], colors=["#52c41a", "#ff4d4f"],
                autopct="%1.1f%%", startangle=90)
        ax2.set_title("及格率")
        plt.tight_layout()
        os.makedirs(generated_dir, exist_ok=True)
        fname = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex}.png"
        out = os.path.join(generated_dir, fname)
        fig.savefig(out, dpi=110)
        plt.close(fig)
        return fname if os.path.isfile(out) else ""
    except Exception:  # noqa: BLE001 - 图表失败不阻断统计结果
        try:
            plt.close("all")
        except Exception:  # noqa: BLE001
            pass
        return ""


def conclude(stats: dict[str, Any]) -> str:
    """规则模板结论文案（不调用 LLM，数字不编造）。"""
    if stats.get("error"):
        return stats["error"]
    lines: list[str] = []
    top_label = max(stats["buckets"], key=stats["buckets"].get)
    top_n = stats["buckets"][top_label]
    lines.append(
        f"共 {stats['n']} 人，平均分 {stats['avg']}，"
        f"最高 {stats['max']}，最低 {stats['min']}，及格率 {stats['pass_rate']}%。"
    )
    if top_n > 0:
        lines.append(f"{top_label} 分段人数最多（{top_n} 人），是当前成绩的集中区间。")
    if stats["pass_rate"] >= 90:
        lines.append("整体掌握良好，可适当提高训练难度或进行拓展。")
    elif stats["pass_rate"] >= 60:
        lines.append("整体水平中等，建议针对低分段加强基础巩固。")
    else:
        lines.append("及格率偏低，建议先回归基础知识点，再逐步提高。")
    if stats["avg"] < 60:
        lines.append("平均分未达及格线，后续教学应放慢节奏、增加基础训练。")
    if stats["classes"]:
        best = stats["classes"][0]
        worst = stats["classes"][-1]
        lines.append(f"班级对比：{best['class']} 平均 {best['avg']} 最高；{worst['class']} 平均 {worst['avg']} 最低。")
    return "\n".join(lines)


def build_report(stats: dict[str, Any], chart_url: str, conclusion: str, source_name: str = "") -> str:
    """导出学情报告 markdown（统计表 + 图引用 + 结论）。"""
    if stats.get("error"):
        return f"# 学情分析报告\n\n{stats['error']}\n"
    lines = [
        "# 学情分析报告",
        "",
        f"来源：{source_name or '成绩表'}｜共 {stats['n']} 人｜生成时间 {time.strftime('%Y-%m-%d %H:%M')}",
        "",
        "## 核心指标",
        "",
        "| 指标 | 数值 |",
        "|------|------|",
        f"| 人数 | {stats['n']} |",
        f"| 平均分 | {stats['avg']} |",
        f"| 及格率 | {stats['pass_rate']}% |",
        f"| 最高分 | {stats['max']} |",
        f"| 最低分 | {stats['min']} |",
        "",
        "## 分数段分布",
        "",
        "| 分数段 | 人数 |",
        "|--------|------|",
    ]
    for b in [x for _, _, x in _BUCKETS]:
        lines.append(f"| {b} | {stats['buckets'].get(b, 0)} |")
    if stats["classes"]:
        lines += ["", "## 班级对比", "", "| 班级 | 人数 | 平均分 | 及格率 |", "|------|------|--------|--------|"]
        for c in stats["classes"]:
            lines.append(f"| {c['class']} | {c['n']} | {c['avg']} | {c['pass_rate']}% |")
    if chart_url:
        lines += ["", f"![分数段分布]({chart_url})", ""]
    lines += ["", "## 分析结论", "", conclusion, ""]
    return "\n".join(lines)
