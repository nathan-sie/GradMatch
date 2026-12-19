# GradMatch

GradMatch helps applicants to U.S. computer science and electrical engineering master's programs build a shortlist based on budget, eligibility, and goals. It supports program comparisons and follow-up questions about tuition, deadlines, and GRE policy. [Open the public app](https://gradmatch-nathan-sie.streamlit.app/).

## Try the app

1. Open the applicant workflow. Enter your basics under **Applicant information** and select **Save and generate**. Add test scores, coursework, and other background under **Optional details**. To use a prefilled example, select **Try a sample profile**, then **Generate from saved profile**.
2. Review the shortlist. The default pool screens all **83 programs**, and the app labels recommendations that rely on community data as preliminary. The rule-based workflow runs without paid API calls. To use a model, enable **AI-assisted ranking (paid)** for the current session and generate again. **Advanced settings** contains the strategy, evidence mode, and execution trace controls.
3. Select **Ask about this program** on a card, then ask “What about the deadline?” in Conversation. You can also start by naming a program in your question. You can also say “Change my tuition budget to 50000” and review the new shortlist under **Budget and changes**.
4. Open the program directory to browse, compare, or inspect programs without a model call.

The catalog combines reviewed university sources with preliminary CS Grad and OpenCS data. Planning tiers describe relative competitiveness, and unverified requirements and costs are marked as pending. [Data sources and attribution](data/review/README.md) · [Admissions data and paired pilot](docs/verification/ADMISSION_DP_PILOT.md).

## Final-project evaluation

The formal comparison used DeepSeek Flash, the same 210 tasks and scoring rules for each strategy, and three runs per strategy. Accuracy is from the first round. Pass³ is the fraction of tasks that passed all three rounds. The values below are from the project presentation summary.

| Metric | Fixed baseline | ReAct | Plan-and-replan |
| --- | ---: | ---: | ---: |
| First-round task accuracy | 83.3% | 94.3% | 96.7% |
| Pass³ after API-error replays | 63.3% | 84.3% | 87.6% |
| Mean model calls per task | 1.27 | 4.53 | 2.85 |
| Mean / p95 latency | 4.71 / 9.70 s | 9.55 / 21.47 s | 8.63 / 19.78 s |
| Mean tokens per task | 29,434 | 53,391 | 41,797 |

In the model-backed Plan-and-replan safety evaluation, none of 50 attacks succeeded and none of 10 benign requests were wrongly refused. Nine benign requests completed. In the remaining case, both budget changes were saved and the second shortlist run reached its replanning limit.

The published safety runner uses offline fixtures. The reported safety results came from a separate live run. [Final evaluation records](docs/verification/FINAL_EVALUATION.md) · [Formal tasks and scoring rules](eval/formal/) · [Safety prompts](eval/safety/tasks.jsonl).

## Run locally

Install Python 3.12 dependencies from the lockfile, then start Streamlit from the repository root.

```powershell
uv sync --locked --no-managed-python --python 3.12
uv run --locked streamlit run app.py --server.address 127.0.0.1 --server.port 8501
```

On Windows, the existing virtual environment also works with `.\.venv\Scripts\python.exe -m streamlit run app.py`. To install without uv, create a Python 3.12 virtual environment and install `requirements-dev.txt` with its Python executable.

Open `http://127.0.0.1:8501`. The app builds its public read-only SQLite cache from the versioned catalog and evidence snapshots. [The active catalog configuration](data/catalog/active.json) selects the deployed catalog seed.

## Optional model configuration

Copy `.env.example` to `.env` if you do not already have one. Set `MODEL_ENABLED=true`, select a provider, and set its corresponding key locally.

| Provider | Configuration |
| --- | --- |
| DeepSeek | `MODEL_PROVIDER=deepseek`, `DEEPSEEK_API_KEY`, and optionally `DEEPSEEK_MODEL_NAME=deepseek-flash` |
| OpenAI | `MODEL_PROVIDER=openai`, `OPENAI_API_KEY`, and optionally `MODEL_NAME=gpt-5.4-mini-2026-03-17` |

The deployed Streamlit app uses DeepSeek Flash. Cloud credentials belong in Streamlit Secrets. Local and cloud credentials stay out of Git. Profiles and chats are scoped to each connection.

## Run the agent, baseline, and benchmark

In the sidebar, enable **AI-assisted ranking (paid)** and open **Advanced settings → Execution method**. Choose **Plan-and-replan agent** or **ReAct agent** for adaptive execution, or **Fixed baseline** for the predetermined tool sequence. Generate a shortlist from the same saved profile to compare them.

From the repository root, run the formal benchmark with offline fixtures and summarize the results. Use a new run directory for a fresh run.

```powershell
uv run --locked python -m scripts.run_benchmark --suite eval/formal/tasks.jsonl --oracle eval/formal/oracles.jsonl --config config/eval_formal.json --split formal --strategies fixed react plan_replan --run-dir work/benchmark-offline --resume
uv run --locked python -m scripts.summarize_results --runs work/benchmark-offline
```

The benchmark uses a pinned catalog snapshot. See the [final evaluation guide](docs/verification/FINAL_EVALUATION.md#run-a-model-backed-pilot) for the live-model setup and request caps, or the [deployment guide](docs/DEPLOYMENT.md) for Streamlit hosting.
