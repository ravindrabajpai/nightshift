# Local AI validation on the M5 Max

## What passed

- The offline unit and integration suite passed 30 tests. It exercises scoped replacements, changed revisions, failed verification, duplicate delivery prevention, pause, resume, blocked dependencies, independent work, explicit escalation, local bare Git delivery and conflicting refs. The Verse integration test uses a miniature board and substitutes the check commands. Server lifecycle tests use process doubles.
- A live Qwen run on a disposable Python repository completed two dependent tasks, each with a separate verified commit. The first corrected a clamp implementation, the second documented it. Reviewing an early result exposed a duplicate return that passed functional checks. A Python syntax and unreachable-code check was added. The reviewed final diff contains one return and one docstring.
- The historical PB-37 board replay used a temporary clone with its original claim reset in the fixture. Claim, intermediate step and completion each passed generation and the real nine-page documentation checker.
- The saved General Build Prompt ran on the sibling Verse checkout. The current owner holds left zero eligible tasks. There were no model requests or commits. The live checkout retained its untracked switcher.
- A real completion against the existing local endpoint verified readiness. The running server and its loaded model were left in place.

## How the comparison works

The script extracts small historical inputs from the Verse Git history, then builds new isolated fixtures. Each worker receives the same five objectives with a scoped filename. The verification script is outside the model's editable scope. Each trial uses a new repository snapshot, permits two repairs and includes elapsed time for unsuccessful attempts. Both adapters use mlx-community/Qwen3-Coder-Next-4bit. Hermes uses safe mode, a separate home, the todo toolset and one turn per invocation. Direct calls use temperature zero. The adapters have different prompt overhead and sampling behavior.

The tasks cover changing a PB-37 link, wrapping a static Rust service, adding a TypeScript client method, appending a partial SQL index and recovering a Python 3.9 compatibility edit. Checks inspect text and selected invariants. They do not compile the entire application, run a database migration or prove semantic correctness. Cases informed prompt tuning. These are regression probes and cannot estimate full tasks per hour.

## Recorded results

| Worker | Docs | Rust | TypeScript | SQL | Recovery | Passed | Total wall time |
|---|---:|---:|---:|---:|---:|---:|---:|
| Direct MLX | 3/3 | 3/3 | 3/3 | 3/3 | 3/3 | 15/15 | 28.1 s |
| Hermes | 3/3 | 0/3 | 0/3 | 2/3 | 1/3 | 6/15 | 255.9 s |

The runs were sequential within each worker. Some requests overlapped other diagnostics on the same server. Timing is indicative. Hermes frequently attempted a tool action or failed to return usable edits within the turn limit.

## Reproduce

Run from local_ai. The first two commands are offline. The last two need a running loopback model. The sandboxed verification process must be able to initialize the macOS sandbox.

```sh
python3 -m unittest discover -s tests -v
python3 scripts/replay_board.py
python3 scripts/queue_probe.py --worker direct
python3 scripts/queue_probe.py --worker hermes
```

For the earlier single-call experiment use `python3 scripts/acceptance.py` and repeat with `--lines`. Those probes have different criteria and no repair loop. In the first autonomous direct run 12 of 15 trials passed. All three migration attempts dropped or displaced a required comment. The runner rejected them. The revised instructions make append semantics explicit and the check now explains which invariant failed.

## Unverified boundaries

No source or external remote was updated. The live board contained no approved change. The full Verse Docker-backed test suite, overnight endurance, cold model switching, adversarial sandbox resistance and live publication remain unqualified. Keep the automated destination local and review code before integration.
