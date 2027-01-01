<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/hero-light.svg">
  <img alt="PLE-Singularity-Apex: Autonomous engineering agent harness for Physical-Engineering's Last Exam" src="assets/hero-light.svg" width="100%">
</picture>

<br>

## What This Project Does

Physical-Engineering's Last Exam (PLEBench) tests whether an AI system can finish real engineering work inside an isolated computer, including simulations, CAD models, technical reports, and verification scripts, under a multi-hour limit per task.

A language model alone cannot open terminals, inspect errors, or check generated files. **PLE-Singularity-Apex (`v10`)** is the control layer between the model and the workspace. It runs commands inside the sandbox, inspects its own outputs with red-team and visual checks, fixes defects across up to three repair cycles, and manages compute budget per task.

---

## How It Works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/architecture-light.svg">
  <img alt="Runtime architecture connecting the isolated PLE task container, serve.py agent harness, and Gemini 4 Neon endpoint" src="assets/architecture-light.svg" width="100%">
</picture>

1. **Task Container:** Holds the engineering tools, input data, and grading workspace with no outbound internet access.
2. **Offline Harness (`serve.py`):** Installs all Python dependencies directly from `_wheels/` into `/opt/harness/site` with `--no-index`, then serves the WebSocket protocol.
3. **Verification & Resilience:** Runs red-team critique (`HARNESS_RED_TEAM=1`), visual output inspection (`HARNESS_VISUAL_AUDIT=1`), up to 3 repair passes (`HARNESS_FIX_CYCLES=3`), Pareto dynamic effort allocation, 45-second heartbeats, and 18 retries on transient 5xx API errors.
4. **Model Endpoint:** Targets `google-cloud/gemini-4-neon` during Stage 2 evaluation with a `$6.00` Stage B spend cap (`STAGE_B_MAX_USD=6.0`).

---

## At a Glance

| Item | Configuration |
| :--- | :--- |
| Submission Name | `ple-singularity-apex-v10` |
| Stage 2 Target Model | `google-cloud/gemini-4-neon` (defined in `submission.yaml`) |
| Local Dev Artifact Model | `gemini/gemini-3.5-flash-lite` (used to generate banked `artifacts/`) |
| Packaged Dev Coverage | 29 / 29 public dev tasks (`artifacts/manifest.json`) |
| Dependency Bootstrap | 100% offline from `_wheels/` (`--no-index`) |
| Verification Controls | Red-team audit, visual audit, 3 fix cycles, Pareto dynamic effort |

---

## Model & Artifact Transparency

To keep local development costs manageable while matching the required output format, the unpacked outputs in `artifacts/` were generated locally with `gemini/gemini-3.5-flash-lite`. For Stage 2 evaluation on the hidden test set, `submission.yaml` targets the official Google-sponsored model `google-cloud/gemini-4-neon`.

---

## Repository Structure

```text
ple-singularity-apex/
├── serve.py              # WebSocket agent server, tool loop, red-team and visual audit runtime
├── submission.yaml       # Offline wheel install script, serve entrypoint, and Stage 2 model_api
├── _wheels/              # Bundled Python wheels for air-gapped /opt/harness/site installation
├── artifacts/            # Unpacked dev-set deliverables across all 29 public tasks
├── assets/               # Minimal monochrome light/dark SVGs rendered in this README
├── harness/              # Core agent modules, prompts, and verification logic
├── scripts/            
├── tests/              
├── LICENSE               # Open-source competition license
├── README.md             # Project overview and verification guide
└── taskbridge.py       
```

---

## Verification

Run the official PLE Competition Kit checks against this repository:

```bash
uv run python -m kit check /path/to/ple-singularity-apex
uv run python -m kit artifacts /path/to/ple-singularity-apex
```

Both commands verify `submission.yaml`, the offline container install and `serve.py` contract, and the unpacked `artifacts/` directory.

---

## Citation

```bibtex
@misc{han2026ple,
  title  = {{PLE}: Physical-Engineering's Last Exam},
  author = {Rujun Han and Yufan Zhuang and Arijit Ray and Han Yu and Zhongying CuiZhu and George Lee and Yifei Ming and Binz Roy and Varun Sakalkar and Vishy Tirumalashetty and Burak Gokturk},
  year   = {2026}
}
```
