<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/header-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/header-light.svg">
  <img alt="PLE-Singularity-Apex terminal header" src="assets/header-light.svg" width="100%">
</picture>

## What Is Actually Happening Here

**Physical-Engineering's Last Exam (PLEBench)** puts an AI inside an offline computer with real engineering software (CAD tools, physics simulators, spreadsheets, and compilers), gives it a multi-hour clock, and locks the Wi-Fi router outside.

A raw language model can write a convincing essay about structural stress, but it cannot open a terminal, notice a broken script, or check whether its own output PDF is blank. **PLE-Singularity-Apex (`v10`)** is the chaperone (`serve.py`) sitting between the model and the sandbox. It runs commands, inspects the results like a skeptical reviewer, patches defects up to three times, and stops the session before the budget burns down.

---

## Architecture & Runtime Telemetry

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/dashboard-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/dashboard-light.svg">
  <img alt="PLE-Singularity-Apex telemetry dashboard" src="assets/dashboard-light.svg" width="100%">
</picture>

### How the Harness Keeps Tasks Alive
1. **100% Offline Bootstrap (`_wheels/`):** `submission.yaml` installs every Python dependency directly from local wheels into `/opt/harness/site` with `--no-index`. Zero PyPI calls, zero surprises in air-gapped grading.
2. **Self-Audit Before Handoff:** Every run enables red-team critique (`HARNESS_RED_TEAM=1`), visual output checks (`HARNESS_VISUAL_AUDIT=1`), and up to three repair passes (`HARNESS_FIX_CYCLES=3`). The model does not get to declare victory on its first draft.
3. **Pareto Compute Routing:** Dynamic effort (`HARNESS_EFFORT_MODE=pareto`) spends deep reasoning on hard bottlenecks instead of burning tokens on routine file copies, with Stage B capped at `$6.00` per task (`STAGE_B_MAX_USD=6.0`).
4. **Network & Proxy Survival:** Streams tokens with 45-second heartbeats (`HEARTBEAT_SEC=45`), aborts hung calls at `180s`, and retries transient API 5xx errors up to 18 times (`MAX_5XX_RETRIES=18`).

---

## Model & Artifact Transparency

| Scope | Model | Why |
| :--- | :--- | :--- |
| **Stage 2 Evaluation (`submission.yaml`)** | `google-cloud/gemini-4-neon` | Official competition-eligible frontier model for the 56 hidden test tasks |
| **Banked Dev Outputs (`artifacts/`)** | `gemini/gemini-3.5-flash-lite` | Used locally to generate all 29/29 public dev deliverables without setting an API bill on fire |

`artifacts/` is excluded from `/opt/harness` during evaluation container builds.

---

## Repository Layout

```text
ple-singularity-apex/
├── serve.py            # WebSocket harness server, audit passes, 5xx retry handler
├── submission.yaml     # offline wheel bootstrap, serve entrypoint, Stage 2 model_api
├── _wheels/            # vendored Python wheels for air-gapped /opt/harness/site install
├── artifacts/          # unpacked dev-set deliverables for all 29 public tasks
├── assets/             # 3 monochrome terminal SVGs (light/dark pairs)
├── harness/            # agent core, prompts, tool execution, verification logic
├── scripts/            
├── tests/              
├── LICENSE             # competition open-source license
├── README.md           # this document
└── taskbridge.py       
```

---

## Verification

Run the official PLE Competition Kit checks against this directory:

```bash
uv run python -m kit check /path/to/ple-singularity-apex
uv run python -m kit artifacts /path/to/ple-singularity-apex
```

---

## Citation

```bibtex
@misc{han2026ple,
  title  = {{PLE}: Physical-Engineering's Last Exam},
  author = {Rujun Han and Yufan Zhuang and Arijit Ray and Han Yu and Zhongying CuiZhu and George Lee and Yifei Ming and Binz Roy and Varun Sakalkar and Vishy Tirumalashetty and Burak Gokturk},
  year   = {2026}
}
```

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/footer-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/footer-light.svg">
  <img alt="PLE-Singularity-Apex closing terminal console" src="assets/footer-light.svg" width="100%">
</picture>
