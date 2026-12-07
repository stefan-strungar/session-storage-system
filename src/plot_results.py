"""Generate high-DPI matplotlib charts from benchmark JSON outputs.

Reads `results/nosql_benchmarks.json` (required) and automatically detects
`results/sql_benchmarks.json` (optional). When both files exist, generates
side-by-side SQL vs. Couchbase KV comparison charts in `results/charts/`.

Usage:
  uv run python -m src.plot_results
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np

RESULTS_DIR = Path("results")
CHARTS_DIR = RESULTS_DIR / "charts"
NOSQL_JSON = RESULTS_DIR / "nosql_benchmarks.json"
SQL_JSON = RESULTS_DIR / "sql_benchmarks.json"

DPI = 300

OPERATION_LABELS: dict[str, str] = {
    "point_read": "Point Read (get)",
    "session_refresh": "Session Refresh (TTL)",
    "single_logout": "Single Logout (remove)",
    "logout_all_devices": "Logout All Devices",
}

OP_COLORS: dict[str, str] = {
    "point_read": "#2563EB",
    "session_refresh": "#059669",
    "single_logout": "#D97706",
    "logout_all_devices": "#DC2626",
}

NOSQL_COLOR = "#2563EB"
SQL_PALETTE: tuple[tuple[str, str], ...] = (
    ("#E11D48", "s"),  # Rose — primary SQL run (e.g., Indexed)
    ("#D97706", "^"),  # Amber — secondary SQL run (e.g., Unindexed / PK-only)
    ("#7C3AED", "D"),  # Violet — additional SQL run (e.g., async durability)
    ("#0D9488", "v"),  # Teal — fallback
)


def _load_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _format_scale_label(n: int) -> str:
    if n >= 1_000_000:
        return f"{n // 1_000_000}M"
    if n >= 1_000:
        return f"{n // 1_000}k"
    return str(n)


def _apply_style() -> None:
    plt.rcParams.update(
        {
            "figure.facecolor": "white",
            "axes.facecolor": "#F8FAFC",
            "axes.edgecolor": "#CBD5E1",
            "axes.grid": True,
            "grid.color": "#E2E8F0",
            "grid.linestyle": "--",
            "grid.linewidth": 0.7,
            "font.size": 10,
            "axes.titlesize": 12,
            "axes.titleweight": "bold",
            "axes.labelsize": 10,
            "legend.frameon": True,
            "legend.facecolor": "white",
            "legend.edgecolor": "#CBD5E1",
        }
    )


def _fit_figure_width(
    fig: plt.Figure,
    artists: list[Any],
    *,
    pad_inches: float = 0.8,
) -> None:
    """Expand figure width to fit whichever is wider: the chart or its title/legend."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    cur_w, cur_h = fig.get_size_inches()
    max_artist_w_in = 0.0
    for artist in artists:
        if artist is None:
            continue
        bbox = artist.get_window_extent(renderer=renderer)
        max_artist_w_in = max(max_artist_w_in, bbox.width / fig.dpi)
    target_w = max(cur_w, max_artist_w_in + pad_inches)
    if target_w > cur_w:
        fig.set_size_inches(target_w, cur_h, forward=True)


def plot_nosql_latency_scaling(nosql: dict[str, Any]) -> Path:
    """Plot Couchbase KV mean & p95 latency scaling across dataset sizes."""
    scales = nosql["scales"]
    labels = [_format_scale_label(s["dataset_size"]) for s in scales]
    x = np.arange(len(scales))

    fig, axes = plt.subplots(1, 2, figsize=(13, 5.5), sharey=False)
    for ax, metric, title_suffix in (
        (axes[0], "mean_ms", "Mean Latency (ms)"),
        (axes[1], "p95_ms", "P95 Latency (ms)"),
    ):
        for op_key, op_label in OPERATION_LABELS.items():
            y = [s["operations"][op_key][metric] for s in scales]
            ax.plot(
                x,
                y,
                marker="o",
                linewidth=2.2,
                markersize=7,
                color=OP_COLORS[op_key],
                label=op_label,
            )
            y_offset = -14 if op_key == "point_read" else 8
            for xi, yi in zip(x, y):
                ax.annotate(
                    f"{yi:.2f}",
                    (xi, yi),
                    textcoords="offset points",
                    xytext=(0, y_offset),
                    ha="center",
                    fontsize=8.5,
                    color=OP_COLORS[op_key],
                    fontweight="bold",
                )

        ax.set_xticks(x)
        ax.set_xticklabels(labels)
        ax.set_xlabel("Dataset Size (Sessions)")
        ax.set_ylabel("Latency (ms)")
        ax.set_title(f"Couchbase KV — {title_suffix}")
        ax.set_ylim(bottom=0, top=max(ax.get_ylim()[1] * 1.18, 0.5))

    handles, legend_labels = axes[0].get_legend_handles_labels()
    suptitle = fig.suptitle(
        "Couchbase Key-Value Latency Scaling Across 1k / 10k / 100k Sessions (O(1) Lookup Profile)",
        fontsize=13,
        fontweight="bold",
        y=0.98,
    )
    legend = fig.legend(
        handles,
        legend_labels,
        loc="upper center",
        bbox_to_anchor=(0.5, 0.92),
        ncol=4,
        fontsize=9,
    )
    _fit_figure_width(fig, [suptitle, legend])
    fig.tight_layout(rect=[0, 0, 1, 0.85])
    out = CHARTS_DIR / "nosql_latency_scaling.png"
    fig.savefig(out, dpi=DPI, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)
    return out


def plot_nosql_percentiles(nosql: dict[str, Any]) -> Path:
    """Plot p50 / p95 / p99 latency breakdown per operation at the largest dataset scale."""
    largest = nosql["scales"][-1]
    size_label = f"{largest['dataset_size']:,}"
    ops = list(OPERATION_LABELS.keys())
    op_labels = [OPERATION_LABELS[k] for k in ops]

    p50 = [largest["operations"][k]["p50_ms"] for k in ops]
    p95 = [largest["operations"][k]["p95_ms"] for k in ops]
    p99 = [largest["operations"][k]["p99_ms"] for k in ops]

    x = np.arange(len(ops))
    width = 0.25

    fig, ax = plt.subplots(figsize=(10.5, 5.2))
    bars1 = ax.bar(x - width, p50, width, label="p50 (Median)", color="#2563EB")
    bars2 = ax.bar(x, p95, width, label="p95", color="#0EA5E9")
    bars3 = ax.bar(x + width, p99, width, label="p99", color="#1E3A8A")

    for bars in (bars1, bars2, bars3):
        for bar in bars:
            h = bar.get_height()
            ax.annotate(
                f"{h:.2f}",
                xy=(bar.get_x() + bar.get_width() / 2, h),
                xytext=(0, 3),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=8,
            )

    ax.set_xticks(x)
    ax.set_xticklabels(op_labels, rotation=10, ha="right")
    ax.set_ylabel("Latency (ms)")
    title = ax.set_title(f"Couchbase KV Latency Percentiles at {size_label} Active Sessions")
    ax.set_ylim(bottom=0, top=max(p99) * 1.22 if p99 else 1.0)
    ax.legend()

    _fit_figure_width(fig, [title], pad_inches=1.2)
    fig.tight_layout()
    out = CHARTS_DIR / "nosql_latency_percentiles.png"
    fig.savefig(out, dpi=DPI, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)
    return out


def plot_nosql_bulk_insert(nosql: dict[str, Any]) -> Path:
    """Plot Couchbase KV bulk insert throughput (sessions/sec) and total duration (s)."""
    scales = nosql["scales"]
    labels = [_format_scale_label(s["dataset_size"]) for s in scales]
    throughputs = [s["bulk_insert"]["throughput_ops_sec"] for s in scales]
    durations = [s["bulk_insert"]["total_seconds"] for s in scales]
    x = np.arange(len(scales))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.8))

    bars1 = ax1.bar(x, throughputs, width=0.52, color=NOSQL_COLOR)
    for bar, val in zip(bars1, throughputs):
        ax1.annotate(
            f"{val:,.0f}",
            xy=(bar.get_x() + bar.get_width() / 2, val),
            xytext=(0, 4),
            textcoords="offset points",
            ha="center",
            va="bottom",
            fontsize=9,
            fontweight="bold",
        )
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels)
    ax1.set_xlabel("Dataset Size (Sessions)")
    ax1.set_ylabel("Throughput (sessions / sec)")
    ax1.set_title("Bulk Insert Throughput (upsert_multi)")
    ax1.set_ylim(bottom=0, top=max(throughputs) * 1.2 if throughputs else 1.0)

    bars2 = ax2.bar(x, durations, width=0.52, color="#059669")
    for bar, val in zip(bars2, durations):
        ax2.annotate(
            f"{val:.2f}s",
            xy=(bar.get_x() + bar.get_width() / 2, val),
            xytext=(0, 4),
            textcoords="offset points",
            ha="center",
            va="bottom",
            fontsize=9,
            fontweight="bold",
        )
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels)
    ax2.set_xlabel("Dataset Size (Sessions)")
    ax2.set_ylabel("Total Time (seconds)")
    ax2.set_title("Bulk Insert Total Duration")
    ax2.set_ylim(bottom=0, top=max(durations) * 1.2 if durations else 1.0)

    suptitle = fig.suptitle(
        "Couchbase KV Bulk Population Performance (Sessions + Secondary User Index)",
        fontsize=13,
        fontweight="bold",
        y=0.99,
    )
    _fit_figure_width(fig, [suptitle])
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    out = CHARTS_DIR / "nosql_bulk_insert_throughput.png"
    fig.savefig(out, dpi=DPI, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)
    return out


def plot_sql_vs_nosql_comparisons(
    nosql: dict[str, Any],
    sql_runs: list[dict[str, Any]],
) -> list[Path]:
    """Generate side-by-side comparison charts for Couchbase KV vs. one or more SQL runs."""
    generated: list[Path] = []
    series: list[tuple[str, str, str, dict[int, dict[str, Any]]]] = [
        (
            nosql.get("system", "Couchbase KV"),
            NOSQL_COLOR,
            "o",
            {s["dataset_size"]: s for s in nosql["scales"]},
        )
    ]
    for idx, sql in enumerate(sql_runs):
        color, marker = SQL_PALETTE[idx % len(SQL_PALETTE)]
        series.append(
            (
                sql.get("system", f"SQL RDBMS #{idx + 1}"),
                color,
                marker,
                {s["dataset_size"]: s for s in sql["scales"]},
            )
        )

    common_sizes = sorted(set.intersection(*(set(by_size.keys()) for _, _, _, by_size in series)))
    if not common_sizes:
        print("WARNING: No matching dataset sizes across benchmark JSON files.")
        return generated

    size_labels = [_format_scale_label(sz) for sz in common_sizes]
    x = np.arange(len(common_sizes))
    comparison_title = " vs. ".join(name for name, _, _, _ in series)

    # 1. 2x2 Latency Scaling Comparison (Mean + P95)
    fig, axes = plt.subplots(2, 2, figsize=(13.5, 9.8))
    for ax, (op_key, op_label) in zip(axes.flat, OPERATION_LABELS.items()):
        for name, color, marker, by_size in series:
            mean_vals = [by_size[sz]["operations"][op_key]["mean_ms"] for sz in common_sizes]
            p95_vals = [by_size[sz]["operations"][op_key]["p95_ms"] for sz in common_sizes]
            ax.plot(x, mean_vals, marker=marker, linewidth=2.2, color=color, label=f"{name} (mean)")
            ax.plot(x, p95_vals, marker=marker, linewidth=1.3, linestyle="--", color=color, alpha=0.6, label=f"{name} (p95)")

        ax.set_xticks(x)
        ax.set_xticklabels(size_labels)
        ax.set_xlabel("Dataset Size (Sessions)")
        ax.set_ylabel("Latency (ms)")
        ax.set_title(op_label)
        ax.set_ylim(bottom=0)

    handles, legend_labels = axes[0, 0].get_legend_handles_labels()
    suptitle = fig.suptitle(
        f"Latency Scaling Comparison: {comparison_title}",
        fontsize=13,
        fontweight="bold",
        y=0.985,
    )
    legend = fig.legend(
        handles,
        legend_labels,
        loc="upper center",
        bbox_to_anchor=(0.5, 0.955),
        ncol=min(4, len(series)),
        fontsize=8.5,
    )
    _fit_figure_width(fig, [suptitle, legend])
    fig.tight_layout(rect=[0, 0, 1, 0.89])
    out1 = CHARTS_DIR / "comparison_latency_scaling.png"
    fig.savefig(out1, dpi=DPI, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)
    generated.append(out1)

    # 2. Bulk Insert Throughput Comparison
    n_series = len(series)
    group_width = 0.78
    bar_width = group_width / n_series

    fig, ax = plt.subplots(figsize=(10.5, 5.6))
    max_tp = 0.0
    for idx, (name, color, _, by_size) in enumerate(series):
        tp_vals = [by_size[sz]["bulk_insert"]["throughput_ops_sec"] for sz in common_sizes]
        max_tp = max(max_tp, max(tp_vals, default=0.0))
        offset = (idx - (n_series - 1) / 2) * bar_width
        bars = ax.bar(x + offset, tp_vals, bar_width, label=name, color=color)
        for bar in bars:
            h = bar.get_height()
            ax.annotate(
                f"{h:,.0f}",
                xy=(bar.get_x() + bar.get_width() / 2, h),
                xytext=(0, 3),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=8.5,
            )

    ax.set_xticks(x)
    ax.set_xticklabels(size_labels)
    ax.set_xlabel("Dataset Size (Sessions)")
    ax.set_ylabel("Throughput (sessions / sec)")
    ax.set_ylim(bottom=0, top=max(max_tp * 1.18, 1.0))
    ax.legend()
    suptitle2 = fig.suptitle(
        f"Bulk Insert Throughput: {comparison_title}",
        fontsize=12.5,
        fontweight="bold",
        y=0.97,
    )
    _fit_figure_width(fig, [suptitle2])
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out2 = CHARTS_DIR / "comparison_bulk_throughput.png"
    fig.savefig(out2, dpi=DPI, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)
    generated.append(out2)

    # 3. Max-Scale Summary Bar Chart (Mean Latency per Operation)
    max_sz = common_sizes[-1]
    ops = list(OPERATION_LABELS.keys())
    op_labels = [OPERATION_LABELS[k] for k in ops]
    ox = np.arange(len(ops))

    fig, ax = plt.subplots(figsize=(11, 5.6))
    max_lat = 0.0
    for idx, (name, color, _, by_size) in enumerate(series):
        lat_vals = [by_size[max_sz]["operations"][k]["mean_ms"] for k in ops]
        max_lat = max(max_lat, max(lat_vals, default=0.0))
        offset = (idx - (n_series - 1) / 2) * bar_width
        bars = ax.bar(ox + offset, lat_vals, bar_width, label=name, color=color)
        for bar in bars:
            h = bar.get_height()
            ax.annotate(
                f"{h:.2f}",
                xy=(bar.get_x() + bar.get_width() / 2, h),
                xytext=(0, 3),
                textcoords="offset points",
                ha="center",
                va="bottom",
                fontsize=8.5,
            )

    ax.set_xticks(ox)
    ax.set_xticklabels(op_labels, rotation=10, ha="right")
    ax.set_ylabel("Mean Latency (ms)")
    ax.set_ylim(bottom=0, top=max(max_lat * 1.2, 0.5))
    ax.legend()
    suptitle3 = fig.suptitle(
        f"Mean Operation Latency at {max_sz:,} Sessions: {comparison_title}",
        fontsize=12.5,
        fontweight="bold",
        y=0.97,
    )
    _fit_figure_width(fig, [suptitle3])
    fig.tight_layout(rect=[0, 0, 1, 0.93])
    out3 = CHARTS_DIR / "comparison_max_scale_summary.png"
    fig.savefig(out3, dpi=DPI, bbox_inches="tight", pad_inches=0.2)
    plt.close(fig)
    generated.append(out3)

    return generated


def main() -> None:
    if not NOSQL_JSON.exists():
        raise FileNotFoundError(
            f"Missing {NOSQL_JSON}. Run `uv run python -m src.benchmark` first."
        )

    _apply_style()
    CHARTS_DIR.mkdir(parents=True, exist_ok=True)

    nosql = _load_json(NOSQL_JSON)
    created: list[Path] = [
        plot_nosql_latency_scaling(nosql),
        plot_nosql_percentiles(nosql),
        plot_nosql_bulk_insert(nosql),
    ]

    sql_files = sorted(RESULTS_DIR.glob("sql_benchmarks*.json"))
    if sql_files:
        print(f"Found {len(sql_files)} SQL benchmark file(s) — generating comparison charts:")
        for p in sql_files:
            print(f"  * {p}")
        sql_runs = [_load_json(p) for p in sql_files]
        created.extend(plot_sql_vs_nosql_comparisons(nosql, sql_runs))
    else:
        print(
            f"Note: No files matching {RESULTS_DIR / 'sql_benchmarks*.json'} found yet. "
            "Generated NoSQL-only charts.\n"
            "Run `uv run python -m src.benchmark --engine sql --sql-mode indexed` "
            "(or `--sql-mode all`) and re-run to auto-generate comparison charts."
        )

    print("Generated charts:")
    for path in created:
        print(f"  - {path}")


if __name__ == "__main__":
    main()
