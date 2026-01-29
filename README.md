# World of Workflows (WoW)

Real-world enterprise systems are highly complex, with intertwined databases, constraints, and workflows that create an intractably large state space. While frontier large language models (LLMs) are increasingly deployed as autonomous agents, they struggle with long-horizon enterprise tasks due to a lack of internal system understanding.

**World of Workflows (WoW)** is a realistic, interactive environment built upon a ServiceNow-based mock enterprise system with over 6,000 interlinked tables and 93 workflows. WoW abstracts the massive enterprise system into a tractable, partially observable environment using table audits that represent database state changes.

We benchmark frontier LLMs on three evaluation tasks: **state prediction**, **action prediction**, and **constraint-based task completion**. Results show that existing LLMs can solve high-precision tasks using table audits as states, but fail to accurately predict these audits during rollouts.

---

# Installation

## Prerequisites

1. **ServiceNow Developer Instance**
   - Go to https://developer.servicenow.com/dev.do
   - Sign in or create a new ServiceNow ID
   - Request a developer instance (takes ~10 minutes)
   - Note your instance URL and admin credentials

2. **Configure Environment**
   ```bash
   cp .env.example .env
   ```

   Edit `.env` with your credentials:
   - `SNOW_INSTANCE_URL`: Your ServiceNow instance URL (e.g., https://dev123456.service-now.com)
   - `SNOW_INSTANCE_UNAME`: Username (should be "admin")
   - `SNOW_INSTANCE_PWD`: Your instance password
   - `OPENROUTER_API_KEY`: Get from [OpenRouter](https://openrouter.ai/)

3. **Browser Setup**: Log into your ServiceNow instance via browser using admin credentials. Close any popups.

## Option 1: Docker (Recommended)

### Build Docker Image

```bash
docker-compose build
```

This installs:
- Python 3.12 with all dependencies
- World of Workflows package
- ServiceNow MCP server (from submodule)

**Build time:** ~3-5 minutes (cached thereafter)

### Initialize ServiceNow (One-Time Setup)

Upload benchmark data to your instance:

```bash
docker-compose --profile setup run --rm wow-setup
```

**Note:** This is a one-time operation per ServiceNow instance.

### Run Benchmarks

```bash
docker-compose run --rm wow-benchmark --eval-existing
```

## Option 2: Local Installation

```bash
# Create virtual environment
uv venv .venv --python 3.12
source .venv/bin/activate

# Install packages
uv pip install -e .
uv pip install -e submodules/servicenow-mcp/

# One-time ServiceNow setup
wow-install
```

Run benchmarks:
```bash
python benchmark.py --eval-existing
```

---

# Benchmark Commands

Use OpenRouter model identifiers (e.g., `anthropic/claude-sonnet-4.5`, `openai/gpt-4o`, `google/gemini-pro-1.5`)

## Available Flags

| Flag | Description | Default |
|------|-------------|---------|
| `--model` | Model identifier from OpenRouter | Required (except --eval-existing) |
| `--state` | Run state prediction benchmark | - |
| `--action` | Run action prediction benchmark | - |
| `--constraint` | Run constraint violation benchmark | - |
| `--agentic` | Run agentic task completion benchmark | - |
| `--custom-schema` | Use custom schema generation | False |
| `--max-state-diffs N` | Max state diffs for action prediction | 20 |
| `--constraint-with-audits` | Include audit info in constraint tasks | True |
| `--agentic-with-audits` | Include audit info in agentic tasks | False |
| `--agentic-max-steps N` | Max steps for agentic tasks | 50 |
| `--output-dir PATH` | Output directory | benchmark_results |
| `--eval-existing` | Evaluate existing predictions | False |

## 1. State Prediction

**Basic:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --state
```

**With custom schema:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --state --custom-schema
```

**Custom output directory:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --state --output-dir results/claude_state
```

## 2. Action Prediction

**Basic:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --action
```

**With custom schema:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --action --custom-schema
```

**Limited state diffs (faster):**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --action --max-state-diffs 10
```

**More state diffs (better context):**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --action --max-state-diffs 50
```

## 3. Constraint Understanding

**Basic (with audits - default):**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --constraint
```

**Without audits (action_only mode):**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --constraint --no-constraint-with-audits
```

**With custom schema:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --constraint --custom-schema
```

**Without audits + custom schema:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --constraint --no-constraint-with-audits --custom-schema
```

## 4. Agentic Task Completion

**Basic:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --agentic
```

**With audit information:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --agentic --agentic-with-audits
```

**Custom max steps:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --agentic --agentic-max-steps 100
```

**With audits and custom steps:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --agentic --agentic-with-audits --agentic-max-steps 75
```

## 5. Combined Experiments

**All 4 tasks:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --state --action --constraint --agentic
```

**State + Action with custom schema:**
```bash
python benchmark.py --model anthropic/claude-sonnet-4.5 --state --action --custom-schema
```

**Full benchmark with all options:**
```bash
python benchmark.py \
  --model anthropic/claude-sonnet-4.5 \
  --state --action --constraint --agentic \
  --custom-schema \
  --max-state-diffs 30 \
  --agentic-with-audits \
  --agentic-max-steps 100 \
  --output-dir results/full_benchmark
```

## 6. Evaluate Existing Predictions

Pre-generated predictions for Gemini-3-pro, GPT-5.1, and Claude Sonnet-4.5 are included in `src/wow/data_files/`.

**Evaluate all existing predictions:**
```bash
python benchmark.py --eval-existing
```

**With custom output:**
```bash
python benchmark.py --eval-existing --output-dir evaluation_results
```

---

# Data Files

- **Trajectories** (67 total): `src/wow/data_files/trajectories/`
  - 37 manually created
  - 10 from constraint violation
  - 20 from dependency graph sampling
- **Constraint data**: `src/wow/data_files/constraint_violation_data/`
- **Task completion data**: `src/wow/data_files/task_completion_data/`
- **Action predictions** (Gemini-3-pro, GPT-5.1, Claude Sonnet-4.5): `src/wow/data_files/action_pred/`
- **State predictions** (Gemini-3-pro, GPT-5.1, Claude Sonnet-4.5): `src/wow/data_files/state_pred/`

---

# Manual Audit Capture

For interactive exploration and manual audit collection:

```bash
python capture_audits.py
```

- Opens Chromium browser and logs into ServiceNow instance
- Allows manual interaction
- Press **Ctrl+Shift+R** to capture table audits
- Waits 10 seconds to collect all audits
- Saves to `audits.json` in StateDiff format

---

# Results

Benchmark results are saved to `./benchmark_results/` (or custom directory if specified) with the following structure:

```
<output_dir>/
├── state_preds_regular/          # State predictions (regular schema)
├── state_preds_custom/           # State predictions (custom schema)
├── action_preds_regular/         # Action predictions (regular schema)
├── action_preds_custom/          # Action predictions (custom schema)
├── constraint_preds_regular/     # Constraint predictions
├── constraint_preds_custom/      # Constraint predictions (custom)
├── agentic_results/              # Agentic task results
├── state_predictions/            # State evaluation results
├── action_predictions/           # Action evaluation results
└── existing_predictions_evaluation.json  # (if --eval-existing used)
```
