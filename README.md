<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/header-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/header-light.svg">
  <img alt="PLE-Singularity-Apex terminal header" src="assets/header-light.svg" width="100%">
</picture>

## Overview

**PLE-Singularity-Apex (`v10`)** is an engineering agent harness built for **Physical-Engineering's Last Exam (PLEBench)**.

In plain terms: the competition places an AI inside an offline computer and asks it to complete real multi-hour engineering work (simulations, CAD, reports, and scripts). This repository is the control system (`serve.py`) that runs terminal commands, checks its own work for errors, repairs broken outputs, and enforces strict time and cost limits.

---

## Telemetry & Architecture

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/dashboard-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/dashboard-light.svg">
  <img alt="PLE-Singularity-Apex runtime architecture and telemetry dashboard" src="assets/dashboard-light.svg" width="100%">
</picture>

### Execution Contract
1. **Air-Gapped Install:** `submission.yaml` installs all Python dependencies from `_wheels/` into `/opt/harness/site` using `--no-index` (zero external downloads).
2. **Runtime Loop:** `serve.py` connects to the isolated task container over WebSocket, routes tool calls, and streams model responses with 45-second heartbeats.
3. **Self-Audit & Repair:** Every task runs red-team verification (`HARNESS_RED_TEAM=1`), visual output inspection (`HARNESS_VISUAL_AUDIT=1`), and up to three repair passes (`HARNESS_FIX_CYCLES=3`) under Pareto dynamic effort allocation.
4. **Fault Tolerance & Budget:** Transient API 5xx errors retry up to 18 times (`ABORT_LLM_SEC=180`), with Stage B spend capped at `$6.00` per task.

---

## Model & Artifact Disclosure

| Scope | Model | Notes |
| :--- | :--- | :--- |
| **Stage 2 Evaluation (`submission.yaml`)** | `google-cloud/gemini-4-neon` | Official competition-eligible model for hidden test grading |
| **Banked Dev Outputs (`artifacts/`)** | `gemini/gemini-3.5-flash-lite` | Used locally to generate unpacked outputs across all 29/29 public dev tasks |

`artifacts/` is excluded from `/opt/harness` during evaluation container builds.

---

## Repository Layout

```text
ple-singularity-apex/
├── serve.py            # WebSocket harness server, audit loops, retry handler
├── submission.yaml     # offline wheel bootstrap, serve command, Stage 2 model_api
├── _wheels/            # vendored Python wheels for air-gapped install
├── artifacts/          # unpacked dev-set outputs for all 29 public tasks
├── assets/             # monochrome terminal SVGs (light/dark)
├── harness/            # agent core, prompts, tool execution, verification
├── scripts/            
├── tests/              
├── LICENSE             # competition open-source license
├── README.md           # documentation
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
