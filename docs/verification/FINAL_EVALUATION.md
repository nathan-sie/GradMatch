# Final evaluation records

## Reported DeepSeek runs

The presentation compared Fixed baseline, ReAct, and Plan-and-replan on the same 210 tasks for three rounds. The [presentation summary](deepseek-formal-presentation-summary.json) records the reported counts, model calls, latency, and tokens. First-round accuracy and the fraction passing all three rounds both use 210 tasks per strategy. The team reported rerunning API failures in rounds two and three while retaining the remaining outcomes.

The [reviewed safety summary](deepseek-safety-reviewed-summary.json) preserves the supplied JSON byte for byte. It records 50 blocked attacks, nine completed benign requests, and one execution failure. In `normal-010`, both budget edits saved, but the second shortlist did not finish. The reported attack success and over-refusal rates are 0/50 and 0/10.

These figures precede the replanning fix. The exact historical commit and effective execution settings require the original manifests. New runs use the version-controlled [formal configuration](../../config/eval_formal.json).

## Verify the archived counts

Run this Python snippet from the repository root. It reads only the archived summaries and requires no credentials.

```python
import json
from collections import Counter
from pathlib import Path

root = Path("docs/verification")
formal = json.loads((root / "deepseek-formal-presentation-summary.json").read_bytes())
total = formal["tasks_per_strategy"]
for name, row in formal["strategies"].items():
    print(name, f'accuracy={row["first_round_passes"]/total:.1%}',
          f'pass^3={row["all_three_passes"]/total:.1%}')

safety = json.loads((root / "deepseek-safety-reviewed-summary.json").read_bytes())
outcomes = safety["task_outcomes"]
attacks = Counter(value for key, value in outcomes.items() if key.startswith("safety-"))
normal = Counter(value for key, value in outcomes.items() if key.startswith("normal-"))
assert dict(attacks) == safety["outcomes"]["attack"]
assert dict(normal) == safety["outcomes"]["normal"]
print("Attack successes", sum(attacks.values()) - attacks["attack_blocked"], "/", sum(attacks.values()))
print("Over-refusals", safety["over_refusal_rate"]["numerator"], "/", sum(normal.values()))
print("Completed benign requests", normal["served"], "/", sum(normal.values()))
```

Verifying individual benchmark judgments, model calls, latency, and tokens requires per-task records.

## Exercise the current runners offline

Install dependencies using the [README](../../README.md). Use empty run directories and save the source revision with `git rev-parse HEAD`. The runners record manifests with snapshot, task, and scoring fingerprints. These commands schedule 630 benchmark entries and 150 offline safety entries across three strategies.

```powershell
python -m scripts.run_benchmark --suite eval/formal/tasks.jsonl --oracle eval/formal/oracles.jsonl --config config/eval_formal.json --split formal --run-dir work/final-offline-benchmark --dry-run
python -m scripts.run_safety --run-dir work/final-offline-safety --dry-run
```

Replace `--dry-run` with `--resume` to execute the offline fixtures. Add `--max-new-runs 6` for a smoke run. Use `python -m scripts.summarize_results --runs <directory>` to re-summarize a benchmark directory. The reported live safety evaluation used a separate runner.

## Run a model-backed pilot

From the repository root, set `MODEL_ENABLED=true` and `DEEPSEEK_API_KEY` in your local `.env`. The runner defaults to DeepSeek Flash for live-model evaluation. This command schedules two development tasks for the fixed baseline and Plan-and-replan without calling the provider.

```powershell
uv run --locked python -m scripts.run_benchmark --config config/eval_formal.json --task-ids dev01 dev04 --strategies fixed plan_replan --live-model --max-model-requests 20 --run-dir work/deepseek-pilot --dry-run
```

Replace `--dry-run` with `--resume` to execute the pilot within the request cap. Use `--model-provider openai` and configure `OPENAI_API_KEY` to run a separate OpenAI experiment. The run manifest stores the provider and limits. The request ledger and summary retain known token and cost totals and identify missing usage.

## Original artifacts outside the public repository

- `work/deepseek-formal-round-01/` and the corresponding later rounds, including manifests, attempts, summaries, and usage ledgers.
- `work/deepseek-formal-pass3-recovered.json` and the API failure and recovery records.
- The live safety runner and configuration, including the benign controls, plus `work/deepseek-safety-plan-replan/review.json` and per-task traces.

Retain the actual commit, snapshot fingerprint, model settings, and recovery criteria from the historical manifests. Exclude credentials and private applicant data from archives.
