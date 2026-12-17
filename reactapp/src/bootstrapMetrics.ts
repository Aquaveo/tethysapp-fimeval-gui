// reactapp/src/bootstrapMetrics.ts
// The whole-domain EvaluationMetrics.csv and the bootstrap sampling CSVs name a
// few metrics differently (e.g. "Acc" vs "Accuracy"), so a naive lookup left the
// median column blank for those rows (FE53). Normalize names so the bootstrap
// median lines up with its whole-domain metric row.
import type { BootstrapStats } from './api';

const METRIC_ALIASES: Record<string, string> = {
  acc: 'accuracy',
  accuracy: 'accuracy',
  // Whole-domain "Prec" vs bootstrap "Precision".
  prec: 'precision',
  precision: 'precision',
  // TPR = POD = Recall = Sensitivity are the same metric under different names
  // across the whole-domain table and the bootstrap CSV — collapse them to one
  // canonical so the median lines up whichever name each file uses.
  sen: 'sensitivity',
  sensitivity: 'sensitivity',
  tpr: 'sensitivity',
  pod: 'sensitivity',
  recall: 'sensitivity',
};

export function normalizeMetric(name: string): string {
  const n = name.trim().toLowerCase();
  return METRIC_ALIASES[n] ?? n;
}

// Median of the bootstrap distribution for a whole-domain metric row + candidate,
// or null if that metric wasn't part of the bootstrap (no median to show).
export function bootstrapMedian(
  bootstrap: BootstrapStats | null,
  metric: string,
  candidate: string,
): number | null {
  const stats = bootstrap?.stats?.[candidate];
  if (!stats) return null;
  const target = normalizeMetric(metric);
  for (const [key, stat] of Object.entries(stats)) {
    if (normalizeMetric(key) === target) return stat.median ?? null;
  }
  return null;
}

// FE60: the raw contingency counts (TP/FP/FN/TN) are pixel counts, several
// orders of magnitude above the 0–1 scores, so plotting them flattens every
// score box to a line. They stay in the medians table (BE46) but not the plots.
const COUNT_CLASSES = new Set([
  'tp', 'fp', 'fn', 'tn',
  'true positive', 'false positive', 'false negative', 'true negative',
]);

export function isCountClass(name: string): boolean {
  return COUNT_CLASSES.has(name.trim().toLowerCase().replace(/[_-]+/g, ' '));
}

// The metrics worth box-plotting, in their original order.
export function plotMetrics(metrics: string[]): string[] {
  return metrics.filter((m) => !isCountClass(m));
}

// FE63: in the results table the raw counts come first (TP, FP, FN, TN), then
// CSI, then every other metric in the CSV's own order. fimeval writes CSI
// first and the counts as TN, FP, FN, TP, so the CSV order alone buries them.
const COUNT_RANK: Record<string, number> = {
  tp: 0, 'true positive': 0,
  fp: 1, 'false positive': 1,
  fn: 2, 'false negative': 2,
  tn: 3, 'true negative': 3,
  csi: 4, 'critical success index': 4,
};

function leadRank(name: string): number {
  return COUNT_RANK[name.trim().toLowerCase().replace(/[_-]+/g, ' ')] ?? Infinity;
}

/** Metric rows reordered for the results table; returns a new array, drops nothing. */
export function orderMetricRows<T extends { metric: string }>(rows: T[]): T[] {
  // Array.prototype.sort is stable, so unranked rows keep their CSV order.
  return [...rows].sort((a, b) => {
    const ra = leadRank(a.metric);
    const rb = leadRank(b.metric);
    return ra === rb ? 0 : ra < rb ? -1 : 1;
  });
}
