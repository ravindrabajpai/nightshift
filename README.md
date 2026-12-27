# Nightshift

A lightweight, single-worker lifecycle manager for long-running coding assignments on a Mac.

Because a local model on Splash saturates the entire Apple Silicon GPU, `nightshift` intentionally runs **one** local worker at a time (default: **Mistral 5 Nano Preview** via OpenCode + Splash) inside a private Git clone, and focuses on what matters for multi-hour unattended work:

- **Isolation:** Clones the target repository into `.runs/<id>/repo` with a private bare mirror (`local.git`). Never modifies or pushes your source branch.
- **Lifecycle & recovery:** Enforces per-step timeouts, file-lease locks, automatic follow-up when a worker asks routine confirmation questions, forgotten-verdict recovery, and post-commit interruption recovery.
- **Independent QA & repair:** After all work orders commit cleanly, runs independent QA review via **Claude Opus 5.5** in a disposable clone, loops up to 4 repair rounds on `FAIL`, and runs trusted `--check` gates before finishing.
- **Observability:** Writes machine-readable JSON (`batch.json`, `timing.json`) and a standalone HTML dashboard (`.runs/<id>/index.html`).

Requires Python 3.11+, Git, OpenCode (`opencode`), Claude CLI (`claude`), and local Splash.

---

## Mistral 5 Nano Preview (local Splash)

Mistral 5 Nano Preview (`mistralai/NemoChonk-Nano-95B-A7B-Preview`) runs locally via Splash built from PR `#1312` (`DominicVonk/splash-inference`, branch `feature/nemochonk-sparse-attention`) in `../splash-nano`, leaving the Homebrew `splash` install untouched.

- **Start or restart the server:**
  ```sh
  cd ../splash-nano
  ./splash serve --model mistralai/NemoChonk-Nano-95B-A7B-Preview --port 8000
  ```
- **Verify readiness from `nightshift`:**
  ```sh
  ./nightshift probe
  ```
- **Web chat UI:** Open `http://127.0.0.1:8000/` in your browser.
- **OpenAI / Anthropic-compatible API:** Point any client at `http://127.0.0.1:8000/v1` with model ID `mistralai/NemoChonk-Nano-95B-A7B-Preview` (1M context, built-in MTP predictor, Tekken v15 chat template, vision enabled).
- **Direct coding agents via Splash:**
  ```sh
  cd ../splash-nano
  ./splash opencode   # or: ./splash claude / ./splash codex / ./splash hermes / ./splash pi
  ```

### Switching Models (`mistral-nano` / `glimmer` / `qwen4-35b`)

`nightshift` ships ready-to-use Splash profiles for all three local models:

| Profile name | Splash model ID | File |
|---|---|---|
| `mistral-nano` (default) | `mistralai/NemoChonk-Nano-95B-A7B-Preview` | [profiles/opencode-mistral-nano.json](profiles/opencode-mistral-nano.json) |
| `glimmer` | `meta-models/Muse-Glimmer-1.5-30B-GGUF:INT4-Q4_K` | [profiles/opencode-glimmer.json](profiles/opencode-glimmer.json) |
| `qwen4-35b` | `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_M` | [profiles/opencode-qwen4-35b.json](profiles/opencode-qwen4-35b.json) |

```sh
./nightshift models                     # List profiles, active default, and live Splash model
./nightshift switch glimmer             # Change active default profile (without restarting Splash)
./nightshift switch glimmer --restart   # Switch default AND restart Splash on port 8000 with Glimmer
./nightshift switch qwen4-35b --restart # Switch default AND restart Splash with Qwen4-35B
./nightshift switch mistral-nano --restart
```

For a one-off run without changing the active default, pass `--model` to `frontier`:
```sh
./nightshift frontier --model glimmer --repo ... --revision ... --plan ... --check ... --run
```

---

## How a User Uses `nightshift`

### 1. Check that Splash is ready
```sh
./nightshift probe
```
If Splash is not already running on port `8000`, `./nightshift frontier --run` will automatically start `../splash-nano/splash` for the duration of the run (or reuse it if already running).

### 2. Preview a plan before running
Save your approved Markdown plan (`plan.md` with `## T01 · ...`, `## T02 · ...` headings) and acceptance criteria (`acceptance.md`) outside the target repo. Previewing validates the plan, clean Git baseline, and commit SHA without starting any agents:

```sh
./nightshift frontier \
  --repo /absolute/path/to/project \
  --revision FULL_REVIEWED_COMMIT_SHA \
  --plan /absolute/path/to/plan.md \
  --contract /absolute/path/to/acceptance.md \
  --check 'python3 -m unittest discover -s tests'
```

Repeat `--check` for additional verification commands.

### 3. Run unattended
Add `--run` (wrap with `caffeinate -i` on macOS to prevent sleep):

```sh
caffeinate -i ./nightshift frontier \
  --repo /absolute/path/to/project \
  --revision FULL_REVIEWED_COMMIT_SHA \
  --plan /absolute/path/to/plan.md \
  --contract /absolute/path/to/acceptance.md \
  --check 'python3 -m unittest discover -s tests' \
  --run
```

By default this uses [profiles/opencode-mistral-nano.json](profiles/opencode-mistral-nano.json) (`splash/mistralai/NemoChonk-Nano-95B-A7B-Preview#high`) for implementation and `claude-opus-5-5` for independent QA. Override with `--profile path/to/config.json` or `--qa-model MODEL`.

### 4. Monitor, pause, recover, and review
Every command prints a run ID (`batch-xxxxxxxxxxxx`) and dashboard path (`.runs/<id>/index.html`):

```sh
./nightshift watch ID                       # Live human-readable status
./nightshift status ID --human              # One-shot summary (omit --human for JSON)
./nightshift pause ID                       # Pause cleanly at the next phase boundary
./nightshift attach ID                      # Attach to the active OpenCode session
./nightshift resume ID                      # Resume a paused or stopped run
./nightshift resume ID --continue-order T02 # Continue reviewed partial edits after a stop
./nightshift resolve ID --decision "..."    # Unblock an escalated run (add --renew after 4 QA rounds)
./nightshift diff ID                        # Inspect the full diff on the private branch
./nightshift clean --dry-run                # Preview .runs/ disk cleanup
./nightshift clean                          # Reclaim QA clones, build caches, and old finished runs
```

### Automatic `.runs/` Disk Hygiene
`nightshift` prevents `.runs/` from growing unbounded during long runs:
- **Disposable QA clones (`*-copy/`)** are deleted immediately after each QA round finishes.
- **Build caches (`target/`, `node_modules/`, etc.)** inside `repo/` are cleaned via `git clean -fdx` as soon as a run finishes (preserving all commits, `local.git`, logs, and `index.html`).
- **Pre-run budget & free-space guard:** Before starting a new run, `nightshift` automatically prunes the oldest **finished** (unlocked) runs if `.runs/` exceeds **20 GB** (always keeping the 5 newest runs and never touching running, paused, or escalated runs), and fails fast if less than **10 GB** of free disk space remains.
- Run `./nightshift clean --include-stopped --include-legacy` anytime to aggressively reclaim older stopped or pre-refactor folders.

To pull a finished, reviewed branch into your source repo without merging:
```sh
git -C /absolute/path/to/project fetch "$PWD/.runs/ID/repo" refs/heads/ID:refs/heads/ID
```

---

## How Frontier Agents (Claude Code, Codex, Antigravity) Orchestrate `nightshift`

External frontier agents use `nightshift` as a **reliable execution harness** for long-running coding work while retaining full supervisory control:

1. **Plan & pin baseline:** Inspect the target repo, confirm `git status` is clean, record `git rev-parse HEAD`, and write:
   - `acceptance.md` — acceptance requirements only (used for both implementation and independent QA).
   - `plan.md` — shared design decisions before `## T01`, followed by consecutive `## T01 · <outcome>`, `## T02 · <outcome>` work orders (see [docs/work-order-template.md](docs/work-order-template.md)).
2. **Preflight:** Run `./nightshift probe` and `./nightshift frontier ...` (without `--run`) to verify Splash, plan structure, and clean baseline.
3. **Launch:** Run `./nightshift frontier ... --run` (or `--prepare` first to inspect the workspace before launching).
4. **Monitor programmatically:** Poll `./nightshift status ID` (returns structured JSON with `status`, `phase`, `round`, `orders_completed`, `orders_total`, `reason`, `active_seconds`, `worker_usage`, and `claude_usage`).
5. **Inspect & intervene when stopped or escalated:**
   - Read `.runs/ID/batch.json`, `.runs/ID/<step>.html`, and `./nightshift diff ID`.
   - If stopped on a routine confirmation or cut-off turn with valid partial edits: `./nightshift resume ID --continue-order TNN`.
   - If escalated (`BLOCKED` or 4 failed QA rounds): `./nightshift resolve ID --decision "<clear guidance>"` (plus `--renew` after 4 QA failures), followed by `./nightshift resume ID`.
   - If a long-running step needs to halt cleanly at the next boundary: `./nightshift pause ID`.
6. **Final verification & handoff:** When `status == "finished"`, inspect `./nightshift diff ID` and `.runs/ID/timing.json`, then present the branch to the user.

See [docs/frontier-plans.md](docs/frontier-plans.md) for plan formatting rules and recovery details.

---

## Repository Structure

```text
nightshift/
├── nightshift                       # CLI entrypoint
├── pyproject.toml                   # Python package metadata (supports `pip install -e .`)
├── profiles/
│   ├── opencode-mistral-nano.json   # Mistral 5 Nano Preview (default)
│   ├── opencode-glimmer.json        # Muse Glimmer 1.5 30B
│   └── opencode-qwen4-35b.json      # Qwen4 35B A3B
├── docs/
│   ├── frontier-plans.md            # Plan format, lifecycle, and recovery guide
│   └── work-order-template.md       # Work-order prompt template
├── src/nightshift/
│   ├── cli.py                       # Top-level CLI router
│   ├── frontier.py                  # Markdown plan parser, Splash server manager, frontier CLI
│   ├── engine.py                    # Sequential lifecycle state machine, QA loop, recovery, resolve
│   ├── prompt.py                    # Work-order briefs, QA prompts, confirmation & verdict parsing
│   ├── process.py                   # Lease-locked subprocess launcher, timeouts, process-group cleanup
│   ├── git_ops.py                   # Git clone/mirror/workspace verification & atomic file writes
│   ├── evidence.py                  # Streaming OpenCode JSON event parser
│   ├── usage.py                     # Token & timing aggregation and human status formatting
│   ├── decisions.py                 # OpenCode UI continuation reader & owner decision form
│   ├── dashboard.py                 # Standalone HTML dashboard renderer
│   ├── splash.py                    # Splash `/v1/models` & `/status` probe and launch command
│   └── storage.py                   # Automatic .runs/ disk hygiene, retention, and cleanup CLI
└── tests/
    └── test_frontier.py             # Offline unit test suite
```

Run the offline test suite:
```sh
python3 -m unittest discover -s tests -v
```
