# Local AI

A supervised coding CLI for Git projects. Ask a local model a question, find source excerpts, or generate a patch and run a check against it. The direct worker speaks OpenAI-compatible chat completions. Hermes and external workers are optional. Python 3.11+, Git and a running model server are sufficient for the direct path.

**Current scope** — one objective per run. The CLI leaves the target checkout untouched during normal operation. It does not yet claim tasks, commit, push, or run a backlog unattended. See [the implementation plan](PLAN.md) and [Mac measurements](LOCAL_AI.md).

## Try it from local_ai

```sh
./local-ai inspect --repo ../verse
./local-ai search --repo ../verse SetResponseHeader
./local-ai ask --repo ../verse --search SetResponseHeader 'Which servers set this response header?'
./local-ai ask --worker hermes --model fast 'Explain the difference between cargo check and cargo test.'
```

The sibling Verse checkout automatically uses [the Verse profile](profiles/verse.toml). Use `--profile verse` for another Verse clone. Inspection reads committed revision, working status, live board, archive and latest handoff. It does not invoke the network-aware briefing or begin a Verse session. The approved list is initially empty and all four optional Stage G tasks are held. An ineligible board stops a run before calling any model. Reconcile approvals with current Owner instructions before changing this profile.

For a generic trusted project, use a clean Git root with a committed HEAD. Supply relative tracked filenames. An example for a Python project follows.

```sh
./local-ai run --repo /path/to/project --file src/parser.py \
  --search parse_record --check 'python3 -m unittest discover -s tests' \
  'Fix parsing of empty records without changing valid records.'
./local-ai status RUN_ID
./local-ai resume RUN_ID
```

Use `--prompt-file path` instead of a quoted prompt, and repeat `--file` for multiple editable files. Only existing regular tracked files are supported. Parent AGENTS.md files are included for edits. Search adds up to twelve snippets from common source types at HEAD, two per file. Inspect search output for sensitive data before including it. Scope stays limited to explicit files. Prompts over 90,000 characters are rejected for edits.

Each attempt starts with a disposable local clone at the recorded revision and reapplies the previous candidate. The worker returns exact replacements. The runner checks uniqueness, file scope and actual differences. It runs the specified command directly in the clone with no shell expansion. Dependencies and ignored files from the original checkout are absent. Use a trusted project check script for multi-command checks. A successful exit verifies only that command. Without a check the result is marked proposed. Two repairs are allowed by default. An exhausted run returns a failure exit code.

The CLI prints the run ID before model work. Interrupted checks resume against the saved patch. Resume refuses changed source state and locks each run. Completed runs are idempotent. Review the printed patch before use. From the target repository, `git apply --check /absolute/path/to/attempt-N.patch` checks applicability. No changes are automatically published.

## Change the stack

Edit [settings.toml](settings.toml) or pass a trusted `--settings` file. Command-line options override worker, model and endpoint. The direct worker defaults to MLX's `default_model`. Use an explicit served ID with other servers. Model aliases select request IDs and may cause a server reload. The CLI does not start or stop servers or invoke the legacy switcher.

- `direct` uses a loopback HTTP endpoint ending in /v1. It rejects incomplete responses. The output limit in settings applies to this worker.
- `hermes` runs the installed CLI with safe mode, a custom local endpoint and one turn. The orchestrator owns file edits and testing. A dedicated home under .runs lets the Hermes gateway finish after the CLI exits. Its logs and session state may persist.
- `command` runs an executable with the prompt on stdin. Set top-level `command = ["/absolute/path/to/worker"]` before the models table. The process receives LOCAL_AI_MODEL and LOCAL_AI_ENDPOINT. Return plain text on stdout for ask and a JSON array of objects with string path, old and new fields for run. Exit zero on success.

## Trust and storage

Use trusted projects, workers, checks and local servers. A temporary clone protects against accidental edits, not malicious code. Checks run under your account, with your environment and network access. Generated code can execute during testing. External workers and the Hermes runtime have no OS network sandbox here. For inspection without running generated code, omit the check. Avoid secrets in prompts and source selection. Private ignored .runs subdirectories contain prompts, configuration, patches, feedback and timings in plaintext. Keep them local. Resume uses the original stored command and settings.

## Development

Run `python3 -m unittest discover -s tests -v`. Tests use disposable repositories and stub model responses without a live server. Existing scripts for benchmarking and historical replay are documented in LOCAL_AI.md.

Stages 1–5 have a working supervised implementation. Stage 6 has bounded literal lookup. Automatic retrieval, full Verse transactions and continuous operation remain on the roadmap.
