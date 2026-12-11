#!/usr/bin/env python3
"""
Sensitivity of the tool effect to the reused first-round runs.

Round 1 of the no-tool and tool-augmented conditions comes from the first evaluation round
(results_revision/run1/original_run.json) for nine models. For Nemotron 3 Super 120B the
first-round tool run is replaced by a new run (results_revision/run1_nemotron_tool), because in
the first round the model answered most tool problems without calling any tool. This script

  1. compares the share of tool evaluations without any tool call, first round vs rounds 2-3;
  2. recomputes the tool effect (tool - no_tool, fixed score, 0-100) with the first-round
     Nemotron tool run in place of the new run, scored the same way (T3: the same three judges);
  3. compares, for the other eight models, the reused round-1 effect with rounds 2-3.

Usage (after the data package is unpacked at the repository root):
    python scripts/revision/nemotron_sensitivity.py
Reads results_revision/analysis/evaluations.pkl, building it with analyze_revision.py if missing.
"""
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts/revision"))

import analyze_revision as ar  # noqa: E402
from FlavorGraphTraverser.evaluation.utils.answer_parser import compute_question_score  # noqa: E402
from judge_scores import load_scores  # noqa: E402

NEM = ar.NEMOTRON


def evaluations():
    cache = ar.OUT / "evaluations.pkl"
    if not cache.exists():
        ar.OUT.mkdir(parents=True, exist_ok=True)
        ar.assemble().to_pickle(cache)
    df = pd.read_pickle(cache)
    return df[df.condition.isin(["no_tool", "tool"])]


def first_round_nemotron_tool():
    """The first-round Nemotron tool run, scored as analyze_revision.assemble scores first-round records."""
    judged = load_scores()
    rows = []
    for r in json.load(open(ROOT / "results_revision/run1/original_run.json"))["results"]:
        if r["model"] != NEM or r["condition"] != "tool":
            continue
        q = r["question_id"]
        task = q.split("_")[0]
        mt = r.get("metrics") or {}
        if task == "F":
            j = judged[("april", NEM, "tool", q)]
            assert j["complete"], q
            score = j["score"]
        else:
            score = compute_question_score(model_answer=r.get("model_answer"), correct_answer=r.get("correct_answer"),
                                           is_correct=r.get("is_correct"), status=r.get("status"))
        rows.append({"round": 1, "model": NEM, "condition": "tool", "question_id": q, "task": task, "score": score,
                     "calls": (mt.get("validation_calls") or 0) + (mt.get("reasoning_calls") or 0)})
    assert len(rows) == 275, len(rows)
    return pd.DataFrame(rows)


def deltas(df):
    """(model x round) tool effect, fixed score 0-100."""
    w = ar.macro(ar.task_means(df)).unstack("condition")
    return (w["tool"] - w["no_tool"]).unstack("round")


def summary(df, label):
    d = deltas(df)
    model_d = d.mean(axis=1)
    rank = model_d.rank(method="min")          # 1 = largest drop
    k = int((model_d < 0).sum())
    sign_p = stats.binomtest(k, len(model_d), 0.5).pvalue
    _, wil_p, _ = ar.wilcoxon_rb(model_d.values)
    print(f"\n{label}")
    print(f"  Nemotron tool effect {model_d[NEM]:.2f} (rounds {', '.join(f'{x:.2f}' for x in d.loc[NEM])}); "
          f"rank {int(rank[NEM])} of {len(model_d)} (1 = largest drop)")
    print(f"  models with a negative effect in every round: {int((d < 0).all(axis=1).sum())} of {len(d)}")
    print(f"  mean effect over models {model_d.mean():.2f}; negative {k} of {len(model_d)}; "
          f"sign test P = {sign_p:.4g}; Wilcoxon P = {wil_p:.4g}")
    return d


def per_task(df):
    tm = ar.task_means(df).unstack("condition")
    m = (tm["tool"] - tm["no_tool"]).groupby(["model", "task"]).mean().unstack("task")   # 0-1 scale
    p = [ar.wilcoxon_rb(m[t].values)[1] for t in ar.TASKS]
    return pd.DataFrame({"mean_delta": m[ar.TASKS].mean(), "p": p, "q_BH": ar.bh(p)}, index=ar.TASKS)


def main():
    df = evaluations()
    first = first_round_nemotron_tool()
    alt = pd.concat([df[~((df.model == NEM) & (df.condition == "tool") & (df["round"] == 1))], first], ignore_index=True)

    print("Share of tool evaluations without any tool call (%)")
    zero = df[df.condition == "tool"].groupby(["model", "round"]).calls.apply(lambda s: 100 * (s == 0).mean()).unstack()
    zero["first-round Nemotron run"] = np.nan
    zero.loc[NEM, "first-round Nemotron run"] = 100 * (first.calls == 0).mean()
    print(zero.round(1).to_string())
    others = [m for m in ar.APRIL_MODELS if m != NEM]
    gap = zero.loc[others, [2, 3]].sub(zero.loc[others, 1], axis=0).abs().max(axis=1)
    print(f"  largest difference from round 1 (rounds 2-3), April models except Nemotron: "
          f"{gap.max():.2f} points ({gap.idxmax()})")

    rep = summary(df, "As reported (new first-round Nemotron tool run)")
    summary(alt, "With the first-round Nemotron tool run")

    a, b = per_task(df), per_task(alt)
    print("\nTool effect by task type (0-1 scale; Wilcoxon over models, Benjamini-Hochberg over 9 tasks)")
    print(pd.concat({"as reported": a, "first-round Nemotron run": b}, axis=1).rename(index=ar.LABEL).round(4).to_string())
    print(f"  task types changing direction: {[ar.LABEL[t] for t in ar.TASKS if np.sign(a.mean_delta[t]) != np.sign(b.mean_delta[t])]}")
    print(f"  task types changing significance (q < 0.05): {[ar.LABEL[t] for t in ar.TASKS if (a.q_BH[t] < .05) != (b.q_BH[t] < .05)]}")

    r = rep.loc[others]
    diff = r[1] - r[[2, 3]].mean(axis=1)
    print("\nReused round 1 vs rounds 2-3, April models except Nemotron (tool effect, 0-100)")
    print(r.round(2).to_string())
    print(f"  round 1 minus mean of rounds 2-3: mean {diff.mean():+.2f}, range {diff.min():+.2f} to {diff.max():+.2f}")
    print(f"  largest |round 2 - round 3|: {(r[2] - r[3]).abs().max():.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
