# GradMatch

GradMatch helps applicants to U.S. computer science and electrical engineering master's programs build a shortlist based on budget, eligibility, and goals. It supports program comparisons and follow-up questions about tuition, deadlines, and GRE policy. [Open the public app](https://gradmatch-nathan-sie.streamlit.app/).

## Try the app

1. Open the applicant workflow. Enter your basics under **Applicant information** and select **Save and generate**. Add test scores, coursework, and other background under **Optional details**. To use a prefilled example, select **Try a sample profile**, then **Generate from saved profile**.
2. Review the shortlist. The default pool screens all **83 programs**, and the app labels recommendations that rely on community data as preliminary. The rule-based workflow runs without paid API calls. To use a model, enable **AI-assisted ranking (paid)** for the current session and generate again. **Advanced settings** contains the strategy, evidence mode, and execution trace controls.
3. Select **Ask about this program** on a card, then ask “What about the deadline?” in Conversation. You can also start by naming a program in your question. You can also say “Change my tuition budget to 50000” and review the new shortlist under **Budget and changes**.
4. Open the program directory to browse, compare, or inspect programs without a model call.

## How recommendations work

The fixed baseline follows a predetermined tool sequence. ReAct chooses actions based on tool observations. Plan-and-replan keeps a versioned plan and can revise it after validation or a profile change. The strategies share program retrieval, eligibility and budget checks, ranking, and output validation. Chats keep the applicant profile and the program in discussion for the current connection.

The active catalog contains **24 reviewed program identities and 177 official source records**, with CS Grad tracker data extending the candidate pool. Official sources are used for verified admissions and tuition checks. OpenCS program categories and aggregated, self-reported admissions data support preliminary planning tiers. The bundled admissions snapshot covers 10 programs and matches Fall 2027 applicants with a 4-point overall GPA where the relevant GPA band has enough records. Planning tiers describe relative competitiveness. Unverified requirements and costs remain marked as pending. [Catalog coverage](docs/verification/M63.md) · [Admissions data and paired pilot](docs/verification/ADMISSION_DP_PILOT.md).

## Final-project evaluation

The formal comparison used DeepSeek Flash, the same 210 tasks and scoring rules for each strategy, and three runs per strategy. Accuracy is from the first round. Pass³ is the fraction of tasks that passed all three rounds. The values below are from the project presentation summary.

| Metric | Fixed baseline | ReAct | Plan-and-replan |
| --- | ---: | ---: | ---: |
| First-round task accuracy | 83.3% | 94.3% | 96.7% |
| Pass³ | 63.3% | 84.3% | 87.6% |
| Mean model calls per task | 1.27 | 4.53 | 2.85 |
| Mean / p95 latency | 4.71 / 9.70 s | 9.55 / 21.47 s | 8.63 / 19.78 s |
| Mean tokens per task | 29,434 | 53,391 | 41,797 |

In the model-backed Plan-and-replan safety evaluation, none of 50 attacks succeeded and none of 10 benign requests were wrongly refused. Nine benign requests completed. In the remaining case, both budget changes were saved and the second shortlist run reached its replanning limit.

The repository includes the [formal tasks](eval/formal/tasks.jsonl), [formal scoring rules](eval/formal/oracles.jsonl), [safety prompts](eval/safety/tasks.jsonl), and [benchmark instructions](docs/verification/M64.md). The published safety runner exercises offline fixtures. The presentation used separate live safety runs. The formal configuration pins the evaluation snapshot separately from the active app catalog. The [final evaluation records](docs/verification/FINAL_EVALUATION.md) link the archived summaries, offline verification steps, and original artifacts still needed for a full audit.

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

## Project documentation

- [Deployment and cloud verification](docs/DEPLOYMENT.md)
- [Program design](docs/PROGRAM_DESIGN.md), [implementation milestones](docs/MILESTONES.md), and [original proposal](Project_Proposal.md)
- [Benchmark execution and reproducibility](docs/verification/M64.md)
