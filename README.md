# Local AI

Run a natural-language coding objective against a clean Git project on your Mac. The autonomous runner creates a private branch, commits verified steps there, continues eligible tasks and leaves a reviewable diff. It never advances the source branch. Use Python 3.11 or newer and Git. MLX, Hermes and the model IDs can be replaced independently.

## Run the General Build Prompt on Verse

From this directory with the local model already running, use the saved [General Build Prompt](profiles/verse.txt).

```sh
./local-ai server probe
./local-ai build --repo ../verse --trusted-checks
```

The second command authorizes Verse's own checks outside the built-in sandbox. Only use it with a trusted checkout and trusted generated code. Omit the flag to check current eligibility and stop before an eligible build. You may supply your own quoted prompt or `--prompt-file path`. Use `--profile verse` for a different Verse clone.

- The runner executes `python3 tools/handoff.py` first. The briefing can query GitHub. Its issue text is excluded from the worker prompt. Scheduling reads the board, archive, task spec, Agent Rules and most recent handoff. Changes other than the existing untracked switcher stop the run. A modified briefing script also stops the run.
- [The local policy](profiles/verse.toml) lists approved task IDs and owner holds. The four optional Stage G tasks are held. Today a correct run selects nothing. When new tasks are agreed, include their IDs in `approved`. Holds take precedence. Draft, conflicting, unapproved and other agents' active work do not proceed. Automated checks for free-form owner language are conservative heuristics. The approval list is authoritative for entry.
- Task code paths define retrieval scope. Unchecked numbered steps become separate jobs within the task. Optional TOML tables `[steps]`, `[extra_files]` and `[create]` map a task ID to a list of steps, extra source paths and explicitly permitted new filenames respectively. Keep step counts consistent with Notes.
- Each claim, step, completion or blocker updates board data, Notes and handoffs inside the run. Older handoffs rotate into done.html. Completion moves the spec and fixes task links. Each candidate must pass `just gen-ui-docs`, `just check` and `just test`. Steps that change code must also pass the browser tests in `just e2e`. Board-only commits skip them. Provision the normal Verse toolchain and Docker. These gates can install dependencies and touch the shared development database. Clean clones may require substantial rebuild time.
- A branch claim is local to the run. Do not run a second builder on the same backlog. Remote publication and autonomous updates of the live checkout are disabled pending full acceptance. Only a dedicated local bare mirror can receive automatic pushes.

## Other projects

For one objective, supply the project root, a prompt and the verification command. File arguments are optional. When omitted, the runner selects candidate files by task text, paths and symbols. Prefer explicit scope where possible.

```sh
./local-ai build --repo /path/to/project --file src/parse.py \
  --check 'python3 -m unittest discover -s tests' \
  'Fix parsing of empty records without changing valid records.'
```

For multiple tasks use `./local-ai build --repo /path/to/project --queue /path/to/jobs.json`. The queue is a trusted input outside the target checkout. For example, the second task below is eligible after the first passes.

```json
[
  {"id":"P1","goal":"Fix parsing of empty records","files":["src/parse.py"],
   "checks":[["python3","-m","unittest","discover","-s","tests"]]},
  {"id":"P2","deps":["P1"],"goal":"Document empty records in the README","files":["README.md"],
   "checks":[["python3","tools/check_docs.py"]]}
]
```

Optional `steps` are ordered strings, each with its own commit and the same checks. `create` lists new paths permitted in addition to tracked sources. A command-line `--check` supplies a fallback for rows with no checks. Commands are argument arrays without shell evaluation. The runner persists queue progress in the run directory. A failed task blocks dependents while independent work continues. An owner decision interrupts the run. Resume keeps the original objective, configuration and queue.

## Operate and review

```sh
./local-ai watch RUN_ID
./local-ai pause RUN_ID
./local-ai status RUN_ID
./local-ai resume RUN_ID
./local-ai diff RUN_ID
```

The CLI prints its run ID first. Pause takes effect at the next checkpoint. Ctrl-C interrupts. The default time budget is one hour per invocation, configurable with `--seconds`. Timeouts apply to model and check calls. Git, cleanup and setup can add wall time. Resume rechecks the source revision, source branch, cleanliness, run branch and pending delivery. It redoes any uncommitted attempt. A blocked run retains its failed tasks. Start a new run with corrected inputs to address them.

The authoritative state is in `.runs/RUN_ID/state.json` with a short `handoff.txt`. The branch is `local-ai/RUN_ID` in `.runs/RUN_ID/repo`. Review with the diff command. To bring a reviewed branch into the source repository without merging, run from local_ai and replace both placeholders.

```sh
git -C /path/to/project fetch "$PWD/.runs/RUN_ID/repo" refs/heads/local-ai/RUN_ID:refs/heads/local-ai/RUN_ID
```

For a second local copy, initialize a dedicated empty bare repository with `git init --bare /path/to/mirror.git` and pass `--mirror /path/to/mirror.git` when starting a build. The runner checks the mirror ref before and after delivery. Resume retries interrupted delivery without repeating a verified task.

## Other commands

```sh
./local-ai inspect --repo ../verse
./local-ai search --repo ../verse SetResponseHeader
./local-ai ask --repo ../verse --search SetResponseHeader 'Which servers set this header?'
./local-ai ask --worker hermes --model fast 'Explain Cargo workspaces.'
```

`run` keeps the earlier supervised patch workflow. It requires explicit tracked files, supports one optional check and never commits. Without a check it marks the patch proposed. Unlike build, its check runs with your environment and permissions.

## Inference and operations

Edit [settings.toml](settings.toml) or pass `--settings path`. Override `--worker`, `--endpoint` or `--model` per invocation. The direct OpenAI-compatible worker uses loopback chat completions. The default MLX model ID is `default_model`. Use a served model ID for other engines. Optional top-level `escalate = "deep"` requests one diagnosis before the final repair when the server supports switching by request ID. This may trigger model reloads. The default is two repairs with no model switch.

Hermes runs a one-turn CLI worker under a separate runtime home with safe mode and only the todo toolset requested. Its gateway can persist until idle exit. The command adapter accepts a trusted top-level `command = ["/path/to/worker"]`, stdin prompt, LOCAL_AI_MODEL and LOCAL_AI_ENDPOINT. Write the final answer on stdout and exit zero. Autonomous jobs use the JSON contract in [editor.py](localai/editor.py). Supervised edits expect an array of path, old and new strings.

The legacy switcher stays separate. To manage a dedicated server, first ensure enough memory and a free port. The optional foreground supervisor starts cached models offline and probes an actual completion. Use a second terminal for switch and stop. Never switch during a build.

```sh
./local-ai server serve --model fast
./local-ai server switch --model deep
./local-ai server stop
```

These control commands act only on a supervisor started here, using a lock and request file keyed by port. They cannot stop an existing independent MLX service. The launch argument template lives in settings.toml.

## Limits and safety

Use trusted repositories. The macOS check sandbox restricts network, home reads and writes beyond the clone. It is not a hardened hostile-code environment. Trusted checks, the Verse briefing, Git and external workers run outside it. Keep secrets out of inputs and diagnostics. Filtering common sensitive filenames and patterns cannot detect every secret. Loopback inference does not prevent network access by the server, other tools or Git. Run files include plaintext prompts, diagnostics, histories, model metadata and source snapshots. They are ignored by Git. Manage their retention locally.

The source index stores path and symbol names per tree. Large files, ignored files, hidden paths, suspected credentials and unsupported extensions are skipped. Excerpts are bounded, hashed and deduplicated. Nested instructions and selected local Cargo declarations supplement model input. Passing checks only establishes the behavior those checks cover. Review before integrating changes.

See [plan](PLAN.md), [validation](VALIDATION.md) and [original Mac measurements](LOCAL_AI.md). Run `python3 -m unittest discover -s tests -v` for the offline suite and `python3 scripts/replay_board.py` for a historical Verse board replay.

## Optional subscription-assisted builds

The default build stays local for inference. With `--hybrid`, the runner can send task details, paths, source excerpts, check failures, local instructions and diffs to third-party CLIs. Use only on projects approved for those services. The secret pattern filter is incomplete. The CLIs run in temporary folders with restricted tool settings and inherited account access. Their service settings, retention, web access and billing policies still apply. Disable paid overages with each provider if required. No API key is needed by the harness.

```sh
./local-ai quotas
./local-ai server probe
./local-ai inspect --repo ../verse
# After configuring the approved scope and checking the local Qwen server
./local-ai build --repo ../verse --hybrid --trusted-checks --seconds 28800
```

For a first Verse trial, set `approved = ["ERS-01"]` in [the project profile](profiles/verse.toml) and review any new filenames required under `[create]`. The committed list is empty. An empty selection can finish without implementing anything. Check the actual scheduled tasks. Use the same flag with a generic JSON queue. Include project-specific integration and end-to-end tests in the gates. A reviewer sees the current implementation diff, checks and specification, without generated Verse board changes or a full checkout.

1. A subscription model suggests a plan. The configured fast model (Qwen) writes the first patch and handles ordinary retries. The last repair attempt can use a subscription model. Missing planner or repair capacity falls back to the local worker.
2. The harness applies scoped edits and runs the project's gates. Each implementation step needs explicit independent approval. A cloud repair author cannot review its own patch. A rejection consumes a repair attempt. A failed repair or review CLI triggers a fresh quota check and another eligible route. Repairs may take up to `repair_timeout` seconds. A verdict inside a JSON code fence is accepted. Malformed verdicts pause delivery. Builds that need a subscription at the same time take turns. If a prompt looks sensitive or is too long, planning and repair fall back to the local worker, and a review pauses.
3. If a known reset fits the remaining time budget, the runner polls for review capacity. Otherwise it saves the candidate and pauses. Use `./local-ai resume RUN_ID` to reapply the saved patch and rerun checks. Use `./local-ai status RUN_ID` to inspect the dispatch history and generated `.runs/RUN_ID/UAT.md`. Copy the checklist before recording owner results as checkpoints regenerate it. Inspect blocked and unscheduled work before UAT.

### Subscription policy

Edit [settings.toml](settings.toml) before starting a run. Resumes use the saved settings. The quota command reads account metadata without sending a model prompt. A positive dispatch margin means both the five-hour and weekly windows have room after the guard. Missing or expired readings disable that pool. A provider may report additional limits and restrict actual access.

| Pool | Routes | CLI |
|---|---|---|
| codex | GPT 6.2 Sol and GPT 6.2 Astra High | Codex |
| agy | Gemini Neon High and Gemini Carbon High | Antigravity |
| agy-opus | Claude Opus 5.5 High | Antigravity third-party allowance |
| claude | Opus High via the Claude Code `opus` alias (currently 5.5) | Claude Pro |

Each of the four entries in `[hybrid.limits]` defaults to 80% and counts activity across sessions. The global `target_percent` applies only when the pool has no explicit limit. Both Opus routes participate in planning, repair and review. Neither can approve a repair written by the other. With `guard_points = 3`, dispatch stops at 77% used in either window. Set individual overrides under `[hybrid.limits]`, for example `codex = 65` or `agy = 0`. Set `poll_seconds = 0` to pause immediately on quota exhaustion. Routes with fewer calls in this run are preferred, then those with more headroom, then role list order. Remove a route from all three lists to disable it. The target is a soft ceiling. Usage updates can lag and individual turns can overshoot. The scheduler does not generate extra work to consume unused quota.

### Diagnosing checks and retries

`./local-ai watch RUN_ID` shows the active check and attempt or subscription request. Use `./local-ai status RUN_ID` for the check history, including durations, exit codes and log paths. The private `.runs/RUN_ID/checks/` directory retains combined stdout and stderr for each attempt, including partial output on timeout. Raw model replies are kept in `.runs/RUN_ID/replies/`. Treat both as sensitive and inspect them locally before sharing. Only new checks generate these logs.

If Verse's `just test` exits unsuccessfully, the harness retries the entire test command once after two seconds if HEAD, the index and tracked files still match the candidate. Both attempts remain visible. A second failure during a claim interrupts the run. For implementation candidates the normal repair budget applies. Timeouts, process signals, sandbox errors, unexpected tree changes and other commands do not receive this automatic retry. To continue after resolving an interruption, run `./local-ai resume RUN_ID` with the original model server available.

After correcting the cause of a recorded Verse blocker, use `./local-ai resume RUN_ID --retry-blocked TASK_ID` to explicitly retry the last blocked task. This preserves the prior commits and repeats verification before reclaiming it. The runner requires its own previous claim, current approval, unchanged scope and remaining steps, satisfied dependencies and no other active task. Verse workers receive bounded read-only excerpts from local HTML sections linked under “Read first”. Those links grant no edit permissions.

For a hybrid Verse patch modifying one existing JS/TS source file with one located ESLint error, the runner can ask the local model for one bounded fix using the failing lines. The original subscription author remains excluded from review. All checks run again. For a previously blocked run with a retained `pending.patch`, inspect that patch and the corresponding last failed check before supplying its SHA-256 digest via `--retry-blocked TASK_ID --repair-patch SHA256`. When the tool or environment caused the failure and the retained patch is sound, use `--retry-blocked TASK_ID --reuse-patch SHA256` instead. The patch keeps its author and repeats every check and the independent review. A changed digest, different task, ambiguous diagnostic or unsupported file scope prevents this recovery.
