"""Scoring and budget verification helpers for the Phase 1 benchmark."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class UtteranceResult:
    id: str
    category: str
    prompt: str
    expected_intent: str
    ta_text: str
    en_text: str
    latency_s: float
    matched: bool
    matched_by: str  # "ta" | "en" | "both" | "none"


@dataclass(frozen=True)
class BudgetSpec:
    idle_ram_mb: float = 150.0
    active_extra_ram_mb: float = 800.0
    simple_command_latency_s: float = 2.0
    min_accuracy: float = 0.80


@dataclass(frozen=True)
class ResourceMetrics:
    idle_ram_mb: float
    active_extra_ram_mb: float
    stt_load_s: float
    after_unload_ram_mb: float | None = None


@dataclass(frozen=True)
class BenchmarkSummary:
    results: list[UtteranceResult]
    resources: ResourceMetrics
    budget: BudgetSpec = field(default_factory=BudgetSpec)

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def matched_count(self) -> int:
        return sum(1 for r in self.results if r.matched)

    @property
    def accuracy(self) -> float:
        return (self.matched_count / self.total) if self.total else 0.0

    @property
    def median_latency_s(self) -> float:
        if not self.results:
            return 0.0
        vals = sorted(r.latency_s for r in self.results)
        mid = len(vals) // 2
        return vals[mid] if len(vals) % 2 else (vals[mid - 1] + vals[mid]) / 2.0

    @property
    def p95_latency_s(self) -> float:
        if not self.results:
            return 0.0
        vals = sorted(r.latency_s for r in self.results)
        idx = min(len(vals) - 1, int(0.95 * (len(vals) - 1)))
        return vals[idx]

    def category_accuracy(self) -> dict[str, tuple[int, int]]:
        out: dict[str, list[int]] = {}
        for r in self.results:
            hits, tot = out.setdefault(r.category, [0, 0])
            out[r.category] = [hits + int(r.matched), tot + 1]
        return {k: (v[0], v[1]) for k, v in sorted(out.items())}

    def budget_checks(self) -> dict[str, bool]:
        checks = {
            "idle_ram": self.resources.idle_ram_mb <= self.budget.idle_ram_mb,
            "active_extra_ram": (
                self.resources.active_extra_ram_mb <= self.budget.active_extra_ram_mb
            ),
            "latency_median": self.median_latency_s <= self.budget.simple_command_latency_s,
        }
        if self.total > 0:
            checks["accuracy"] = self.accuracy >= self.budget.min_accuracy
        return checks


def _normalize(text: str) -> str:
    cleaned = re.sub(r"[^\w\s\u0B80-\u0BFF]", " ", text.lower())
    return " ".join(cleaned.split())


def score_transcripts(ta_text: str, en_text: str, keywords: list[str]) -> tuple[bool, str]:
    """Check whether either the Tamil or English transcript contains a target keyword."""
    ta_norm = _normalize(ta_text)
    en_norm = _normalize(en_text)
    ta_hit = any(_normalize(kw) in ta_norm for kw in keywords if _normalize(kw))
    en_hit = any(_normalize(kw) in en_norm for kw in keywords if _normalize(kw))
    if ta_hit and en_hit:
        return True, "both"
    if ta_hit:
        return True, "ta"
    if en_hit:
        return True, "en"
    return False, "none"


def format_markdown_report(summary: BenchmarkSummary, mode: str) -> str:
    res = summary.resources
    checks = summary.budget_checks()
    lines = [
        f"# Vela Phase 1 Benchmark ({mode})",
        "",
        "## Resource & latency budgets",
        "",
        "| Metric | Measured | Budget | Pass |",
        "|---|---:|---:|:---:|",
        f"| Idle RAM (wake + VAD) | {res.idle_ram_mb:.1f} MB | "
        f"<= {summary.budget.idle_ram_mb:.0f} MB | {'PASS' if checks['idle_ram'] else 'FAIL'} |",
        f"| Active extra RAM (ta + en STT) | {res.active_extra_ram_mb:.1f} MB | "
        f"<= {summary.budget.active_extra_ram_mb:.0f} MB | "
        f"{'PASS' if checks['active_extra_ram'] else 'FAIL'} |",
        f"| STT cold load time (ta + en) | {res.stt_load_s:.2f} s | info | - |",
        f"| Median dual-STT latency | {summary.median_latency_s:.2f} s | "
        f"<= {summary.budget.simple_command_latency_s:.1f} s | "
        f"{'PASS' if checks['latency_median'] else 'FAIL'} |",
        f"| p95 dual-STT latency | {summary.p95_latency_s:.2f} s | info | - |",
    ]
    if res.after_unload_ram_mb is not None:
        lines.append(f"| RAM after STT unload | {res.after_unload_ram_mb:.1f} MB | info | - |")

    if summary.total > 0:
        acc_pass = "PASS" if checks.get("accuracy") else "FAIL"
        lines.append(
            f"| Command keyword hit rate | {summary.matched_count}/{summary.total} "
            f"({summary.accuracy * 100:.0f}%) | "
            f">= {summary.budget.min_accuracy * 100:.0f}% | {acc_pass} |"
        )
        lines.extend(["", "## Accuracy by category", ""])
        for cat, (hits, tot) in summary.category_accuracy().items():
            lines.append(f"- **{cat}**: {hits}/{tot} ({(hits / tot) * 100:.0f}%)")

        lines.extend(
            [
                "",
                "## Transcripts",
                "",
                "| ID | Prompt | Tamil STT | English STT | Latency | Hit |",
                "|---|---|---|---|---:|:---:|",
            ]
        )
        for r in summary.results:
            ta = r.ta_text.replace("|", "/") or "—"
            en = r.en_text.replace("|", "/") or "—"
            lines.append(
                f"| `{r.id}` | {r.prompt} | {ta} | {en} | {r.latency_s:.2f}s | {r.matched_by} |"
            )

    return "\n".join(lines) + "\n"
