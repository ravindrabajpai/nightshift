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
- Each claim, step, completion or blocker updates board data, Notes and handoffs inside the run. Older handoffs rotate into done.html. Completion moves the spec and fixes task links. Each candidate must pass `just gen-ui-docs`, `just check` and `just test`. Provision the normal Verse toolchain and Docker. These gates can install dependencies and touch the shared development database. Clean clones may require substantial rebuild time.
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
