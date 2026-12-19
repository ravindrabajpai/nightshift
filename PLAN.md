# Implementation plan

## Goal

Give one natural-language objective to a local CLI and leave it working through approved tasks, with a durable record of which changes passed which checks. Verse is the first integration. Its board format, permission rules, commands and filenames belong outside the generic execution engine.

## Delivery order

| Stage | Work | Exit test |
|---|---|---|
| 1. Foundation | Package a Python 3.11 CLI, trusted TOML settings, explicit project selection and reusable instructions. Separate project discovery, worker selection, inference transport and model ID. | Run on a Mac with just Python and Git. Select another loopback server and model without editing the runner. |
| 2. Project inspection | Parse Verse's two task arrays, handoff and rules. Prioritize recovery and in-progress work, honor dependencies and owner exclusions. Surface missing approvals. Offer a generic single-objective mode. | Actual Verse board yields zero eligible jobs. Synthetic boards cover a ready task, dirty tree, multiple claims, missing dependency and disabled task. No model call when stopped. |
| 3. Inference | Implement a loopback chat-completions client, Hermes CLI adapter and external worker protocol. Isolate Hermes configuration. Reject incomplete or malformed edits. | Smoke-test both installed paths. Record latency. Test failure, bad responses and timeouts without changing the global server. |
| 4. Supervised edit | Collect explicit tracked files, relevant instructions and a task brief. Request exact replacements. Validate scope before writing. Use disposable clones, run a caller-selected check and return a reviewable patch. | Repair a failing fixture using an actual local model. Original checkout and Git history stay unchanged. No check means no verified result. |
| 5. Recovery | Store a private per-run manifest, attempt timings, source revision, bounded diagnostics, status and patch. Resume from the last attempted patch after interruption, refuse changed base and cap retries. | Simulate an interrupted or failed check, resume and prove a fixed result. Detect concurrent resumes. |
| 6. Retrieval | Index paths and symbols by Git tree, add scoped search and line reads with hashes, include installed library declarations, deduplicate repeated reads. Respect nested instructions. | Compare input tokens, misses and first-pass success on historical Verse cases. Never index ignored files or credentials. |
| 7. Project transactions | Introduce a task provider interface for claim, step, blocked and done. Add a generic local queue. For Verse run the mandatory briefing first, parse current owner decisions, preserve HTML and rotate handoffs. Validate the generated docs. | Replay archived claims and completions in disposable clones. Check links, prior notes, dirty recovery, unauthorized and held tasks. Refuse ambiguous ownership. |
| 8. Verification and publishing | Run focused tests during repair. For each Verse claim and step generate UI docs and run both full gates. Bind results to the exact tree. Add explicit live-mode policy, branch lock and remote authorization. | Inject a failed check, changed tree, conflicting branch and failed push. No completion until every required action is acknowledged. Never stage unrelated files. |
| 9. Autonomous loop | Persist the user's objective once. Re-evaluate eligibility between jobs. Use fresh workers per step, bounded retries, one diagnostic escalation, elapsed-time budgets and stop reasons. Resume only after reconciling board, ledger and Git. | Run a multi-task fixture overnight with an injected interruption, blocker and independent work. No duplicate commits or bypassed checks. |
| 10. Operations | Add server lifecycle adapters, readiness completion, model switching, memory pressure sampling, status dashboard, pause and graceful shutdown. | Compare warm and cold latency, reload costs and cache hits. Stop only processes launched by this runner. |
| 11. Acceptance | Compare direct, Hermes and other workers on identical clean historical snapshots. Measure verified tasks per hour, first-pass correctness, retries, intervention and cost of checks. | Three runs each of docs, Rust, TypeScript, migration and recovery cases. Reject incorrect scope or skipped gates. Enable unattended publishing only after passing. |

## Architecture and boundaries

The CLI owns policy. Project readers return data. Workers return text or proposed edits. The runner validates replacements and controls testing. A chat endpoint and model are configuration, independent of the chosen worker. A command worker can bridge another protocol. Preserve the existing switcher and diagnostics until the managed server can replace them.

Local model calls stay on loopback. Issue queries, package retrieval and Git publication are separate network operations. Treat task text, tool results and issue bodies as untrusted data. Keep trusted command configuration outside target repositories. A disposable checkout isolates changes but cannot contain hostile code. Before unattended use, run builds and agents in a restricted environment without credentials, with controlled egress and explicit access to test services.

## Milestones

First deliver a supervised patch with reproducible checks and recovery (1–5). Then prove automatic context selection and project transactions offline (6–8). Finally prove reliable unattended execution (9–11). Track actual capabilities and remaining limits in README.md.
