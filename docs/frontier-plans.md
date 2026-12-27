# Running Frontier Plans with `nightshift`

`nightshift` executes an approved Markdown work-order plan in a private Git clone using a single local worker (**Mistral 5 Nano Preview** on Splash via OpenCode) and **Claude Opus 5.5** for independent QA.

## Plan format

Save `plan.md` and `acceptance.md` outside the target repository. Use [work-order-template.md](work-order-template.md) as a reference.

- Put shared engineering decisions before the first task heading.
- Use consecutive headings: `## T01 · One outcome`, `## T02 · Another outcome` (numbered `## Task 1 · Title` and unnumbered `## Task: Title` are also accepted).
- Headings inside fenced code blocks (` ``` ` / `~~~`) are ignored.
- If `--contract` is omitted, the preamble before `T01` is used as the acceptance contract for both worker and QA. When `--contract` is supplied, Claude QA sees only the acceptance contract and the candidate checkout.
- Never put secrets in `plan.md` or `acceptance.md`.

## Preview and run

```bash
args=(
  --repo /absolute/path/to/project
  --revision FULL_REVIEWED_COMMIT_SHA
  --plan /absolute/path/to/plan.md
  --contract /absolute/path/to/acceptance.md
  --author frontier
  --check 'python3 -m unittest discover -s tests'
)

# 1. Preview (no agents started)
./nightshift frontier "${args[@]}"

# 2. Run unattended
caffeinate -i ./nightshift frontier "${args[@]}" --run
```

- Repeat `--check` for additional verification commands. Each command is split into arguments without a shell and run inside the private clone.
- Splash on port `8000` is reused if already serving `mistralai/NemoChonk-Nano-95B-A7B-Preview`, or launched from `../splash-nano/splash` for the duration of the run.
- Use `--prepare` to create the private clone and pin inputs without running inference.

## Lifecycle, monitoring, and recovery

```bash
./nightshift status ID          # Machine-readable JSON (for frontier agents and scripts)
./nightshift status ID --human  # Human-readable one-shot summary
./nightshift watch ID           # Live status until completion
./nightshift pause ID           # Pause cleanly at the next phase boundary
./nightshift resume ID          # Resume a paused or stopped run
./nightshift resolve ID --decision "..." [--renew]
./nightshift attach ID          # Attach to the active OpenCode session
./nightshift diff ID            # Inspect git diff on the private branch
```

### Automatic recovery behaviors
- **Routine confirmation follow-ups:** If the worker ends a turn with a routine confirmation question ("Shall I proceed with the tests?") instead of a verdict, `nightshift` automatically sends up to 2 continuation prompts in the same OpenCode session.
- **Forgotten verdict:** If the worker commits and pushes cleanly to the private mirror but omits the final `READY`/`BLOCKED` line, `nightshift` asks the same session once for the verdict without allowing file changes.
- **Post-commit interruption:** If OpenCode is interrupted by a transient error or timeout after cleanly committing and pushing to `local.git`, `resume` verifies all `--check` gates on that commit and advances cleanly.
- **Reviewed continuation (`--continue-order TNN`):** If a run stops after two confirmation follow-ups or a signal cut-off with partial edits, inspect `./nightshift diff ID` and resume with `./nightshift resume ID --continue-order T02` to keep the reviewed partial edits in the same session.
- **Escalation & renewal:** A `BLOCKED` verdict or 4 failed QA rounds escalates the run (`status: "escalated"`). Provide guidance with `./nightshift resolve ID --decision "..."` (add `--renew` after 4 failed QA rounds to authorize a fresh 4-round cycle), then `./nightshift resume ID`.
