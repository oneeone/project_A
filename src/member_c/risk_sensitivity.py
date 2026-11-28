"""One-at-a-time sensitivity analysis for Question 4 risk weights."""

from __future__ import annotations

from copy import deepcopy
from typing import Any, Iterable

import pandas as pd

from src.member_c.risk_assessment import calculate_risk


WEIGHT_GROUPS = (
    "hazard_weights",
    "baseline_weights",
    "accessibility_weights",
)


def _top_quartile_ids(frame: pd.DataFrame) -> set[str]:
    threshold = float(frame["risk_score"].quantile(0.75))
    return set(frame.loc[frame["risk_score"] >= threshold, "grid_id"].astype(str))


def run_risk_weight_sensitivity(
    frame: pd.DataFrame,
    config: dict[str, Any],
    changes: Iterable[float],
) -> pd.DataFrame:
    """Perturb each configured weight, renormalize its group, and compare rankings."""

    baseline = calculate_risk(frame, config)
    baseline_scores = baseline.set_index(baseline["grid_id"].astype(str))["risk_score"]
    baseline_top = _top_quartile_ids(baseline)
    rows: list[dict[str, float | str]] = []

    risk_config = config.get("risk", {})
    for group in WEIGHT_GROUPS:
        weights = risk_config.get(group, {})
        if not isinstance(weights, dict) or not weights:
            continue
        for indicator, original_value in weights.items():
            original = float(original_value)
            for change in changes:
                delta = float(change)
                scenario = deepcopy(config)
                scenario["risk"][group][indicator] = max(original * (1.0 + delta), 0.0)
                result = calculate_risk(frame, scenario)
                scores = result.set_index(result["grid_id"].astype(str))["risk_score"]
                aligned = pd.concat(
                    [baseline_scores.rename("baseline"), scores.rename("perturbed")],
                    axis=1,
                    join="inner",
                )
                rank_correlation = float(
                    aligned["baseline"].rank(method="average").corr(
                        aligned["perturbed"].rank(method="average")
                    )
                )
                difference = (aligned["perturbed"] - aligned["baseline"]).abs()
                perturbed_top = _top_quartile_ids(result)
                union = baseline_top | perturbed_top
                top_overlap = len(baseline_top & perturbed_top) / max(len(union), 1)
                rows.append(
                    {
                        "weight_group": group,
                        "indicator": str(indicator),
                        "relative_change": delta,
                        "original_weight": original,
                        "perturbed_weight_before_normalization": max(
                            original * (1.0 + delta), 0.0
                        ),
                        "spearman_rank_correlation": rank_correlation,
                        "mean_absolute_risk_change": float(difference.mean()),
                        "max_absolute_risk_change": float(difference.max()),
                        "top_quartile_jaccard": float(top_overlap),
                    }
                )
    return pd.DataFrame(rows)
