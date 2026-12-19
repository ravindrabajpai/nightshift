# Local coding on this Mac

**Keep MLX and Qwen3-Coder-Next. Move control of the Verse backlog into a small local program.** Let Qwen propose changes to one well-defined step. Let the program decide what is eligible, collect evidence, enforce checks and advance the board. Use Hermes interactively for investigation while testing the new path.

This is a diagnosis and proposed design. The three measurement scripts below are ready to use. No unattended worker was installed, no model was downloaded, and the running service, Hermes settings and Verse checkout were left in place.

## What happened in Verse

These are foreground turns from the local Hermes logs on December 18–19, 2026, in Mac local time. Times exclude gaps between user prompts. Model time sums completed main requests including prompt processing. Tool time sums logged tool durations. Background review, interrupted requests, compression and other overhead can leave differences from wall time.

| Start and model | Wall | Model | Tools | Calls | Output tokens | Prompt range, first to peak | Outcome |
|---|---:|---:|---:|---:|---:|---:|---|
| 22:58:38 Laguna | 76m 50s | 68m 04s | 2m 21s | 59 completed | 110,655 | 14,114 → 108,810 | Interrupted during call 60 |
| 00:19:50 Qwen | 2m 05s | 40s | 84s | 14 | 1,891 | 15,950 → 34,693 | EPT-05 link and generator fixes |
| 00:22:32 Qwen | 4m 47s | 206s | 70s | 60 | 8,499 | 34,978 → 108,413 | Claimed EPT-06, hit turn limit |

- **The two-hour figure is plausible as elapsed task time.** EPT-05 was claimed at 22:49:22 in `84c776a`. Its implementation recovery commit `980171b` landed at 01:08:14, 2h 19m later. Qwen committed the smaller fix `b6b26d0` and claimed EPT-06 in `fe75e05` while EPT-05 implementation files remained uncommitted. The logs do not establish who worked every minute or which model authored every change. This is a mixed recovery episode.
- **Laguna generated a lot of text.** One call took 776.8 seconds for 22,408 output tokens. Its stored reasoning field alone was 67,489 characters. Four compression attempts logged about 179 seconds of auxiliary model time combined. Even at 90 tokens/s, 110,655 output tokens would take over 20 minutes before input processing or tests.
- **Qwen spent substantial effort navigating.** The second request inherited the first request's history. The session contains 16 reads of build.html and four of done.html in active assistant calls. In the second request, logged file reads returned 180,608 characters. MLX reused 98.2% of cumulative prompt tokens on that request. This rules out full reprocessing on every call as the main explanation there. Cached history still takes memory and can slow generation.
- **Faster generation alone has a limited payoff.** Even halving all 206 seconds of model time on the second Qwen request would reduce 287 seconds to about 184. That run would still have claimed the wrong next task. In the first request, three test commands alone took about 80 seconds. The history also shows Cargo at the wrong root and test output piped through `tail`. Preserve each command's real exit status. I found no full `just test` in these two Qwen turns.
- **First setup skewed earlier timings.** An earlier Qwen call took 674 seconds, including 665 seconds waiting for HTTP headers. Its last local weight shard appeared during that interval. Measure readiness with a tiny completion after loading. On this installation `/v1/models` lists both cached models even though only Qwen was serving.

## What the machine can do

The OS reported an M5 Max, 18 CPU cores, 40 GPU cores, 128 GiB unified memory and about 1.4 TiB free disk. Apple specifies [up to 614 GB/s memory bandwidth](https://www.apple.com/newsroom/2026/03/apple-debuts-m5-pro-and-m5-max-to-supercharge-the-most-demanding-pro-workflows/). The local safetensors total 44.84 GB for Qwen and 71.90 GB for Laguna in decimal units. Keep one loaded at a time to leave room for caches, compilation, Docker and macOS. An initial snapshot showed 4.39 GiB of swap in use. Two later VM samples showed unchanged swap counters. These samples cannot establish memory pressure during last night's work.

I measured the already-loaded Qwen 4-bit server using MLX 0.33.0 and mlx-lm 0.32.2, greedy decoding, synthetic Rust, one request at a time and 192 output tokens per request. Each follow-up added 21 uncached prompt tokens. Each row is one pair of measurements. The output rate is approximate, measured after the first streamed content.

| New prompt tokens | New first token | Follow-up first token | New output tokens/s | Follow-up tokens/s |
|---:|---:|---:|---:|---:|
| 1,049 | 0.81s | 0.11s | 93.2 | 91.7 |
| 17,396 | 5.50s | 0.10s | 85.0 | 87.0 |
| 73,248 | 34.16s | 0.23s | 66.6 | 67.6 |

### A small correctness experiment

I supplied the Apps part of historical PB-37 from `0450492`, selected source excerpts and the intended middleware API. I withheld the accepted implementation from Qwen. This tests an assisted edit, excluding discovery, test writing, two other servers, documentation and commits.

1. In 6.69 seconds Qwen chose a nonexistent import and omitted a Cargo feature.
2. With 61 extra prompt tokens from the installed tower-http source, it selected the correct import but still omitted the feature.
3. With that context and a targeted validation message, a repeat plus one retry took 3.30 + 3.48 seconds on warm inputs. The corrected manifest matched the reference. The Rust directly wrapped the service instead of binding it to a local variable.
4. I reproduced the reviewed corrected change in a temporary Apps snapshot using the regression test from `79b2a27`. The offline build and test took 13.9 seconds. The test passed for the root page, a JS asset and a fallback route. This was one test, without a formatting pass or the full Verse gates.

The helper's feature and import checks are specific to this exercise. Real work needs compiler diagnostics, tests and review. The replay prints a textual comparison and never executes model output.

## Proposed runner

1. **Select one authorized step.** Read the mandatory briefing, rules, newest handoff, Git status and dependency graph. Require an explicit agreed task and respect Owner exclusions. On this checkout the only four TODOs are EWG-01 through EWG-04. The handoff explicitly leaves all four off even though the briefing's dependency check lists them as ready. The correct action today is to stop. If implementation files are dirty, enter recovery for that step only. Keep local orchestration under local_ai. Account for the existing untracked Verse scripts explicitly.
2. **Collect a small input.** Use an HTML parser to extract the current spec, Notes, applicable rules and handoff. Index file paths and symbols with local search. Include exact Rust signatures, feature gates, adjacent tests and one similar implementation. Begin with roughly 8–16K tokens and aim to stay under 32K per step. These are working targets. Keep the full supported context available for exceptions. Lowering the advertised context alone can cause extra compression.
3. **Request edits with limits.** Use direct loopback chat completions for a bounded edit worker, or an isolated Hermes coding profile during the transition. Give it only scoped reads, search, patch and test tools. Start with 4,096 output tokens per small edit, allow 8,192 for a justified larger edit, and reject truncated responses. Keep a stable prefix within each step. Try 12–20 model calls per step, two repair attempts and a 10-minute model budget. Stop repeated identical actions without new evidence. Save a precise handoff on failure. Never discard unfinished work to satisfy a timer.
4. **Run checks in code.** Apply only unambiguous edits in permitted files. Use a targeted test for fast feedback. Report the first relevant error with source location and trim successful output after capturing the exit code. Have deterministic helpers maintain board JSON, links and handoff rotation. Run `just gen-ui-docs`, `just check` and `just test` as required before each commit, including claims. The current justfile covers three Rust workspaces, web projects, schema and docs. Avoid redundant standalone full Cargo runs. Recheck the diff and task state against the validated files before committing. Keep one writer. Follow Verse's claim, step, completion and push rules only in an authorized live run.
5. **Escalate with evidence.** After two unsuccessful bounded fixes, send Laguna the failure, relevant source and diff for one diagnosis, then return a concrete plan to the editor. Budget output and time explicitly. Switching incurs reload costs. Avoid switching after every successful task. [Poolside describes preserved thinking and per-request control](https://huggingface.co/poolside/Laguna-S-2.1). Test disabling thinking separately for mechanical requests if needed.
6. **Separate inference from connectivity.** Pin the local model snapshot, disable cloud fallbacks and route auxiliary calls locally. Verify destinations for any remaining services. The MLX startup log showed a Hugging Face metadata request. Verse's issue briefing and Git pushes also use the network. Zero paid inference and a fully disconnected machine are different goals. Keep Git synchronization separate for a disconnected workflow.

## Configuration experiments in priority order

- Keep today's server for a baseline. The script sets Qwen defaults of temperature 0.7, top-p 0.95 and top-k 20. Compare with [Qwen's published values](https://huggingface.co/Qwen/Qwen3-Coder-Next) of 1.0, 0.95 and 40 on identical tasks. Request values override defaults. Check the effective request before assuming named-provider repetition controls apply to the generic custom route.
- The running server's 32,768 output setting is a default per request. It does not reserve or generate 32K every turn. Today's Hermes max-turns field is blank. The historical cap was 60. The described run-verse-loop.sh was absent from both scripts directories. The recorded session does not demonstrate a fresh 250-call loop.
- The prior Qwen cache reached 18.76 GB over ten entries. If pressure recurs, benchmark a smaller cache, for example `--prompt-cache-size 4`, checking hit rate and latency after the change. Test KV quantization only if needed. The [MLX server guide](https://github.com/ml-explore/mlx-lm/blob/main/mlx_lm/SERVER.md) describes its memory tradeoffs. The installed server disables batching with quantized KV. Avoid global process kills and shared Hermes config edits in a replacement launcher.
- After improving the runner, compare [Qwen3.6-35B-A3B](https://huggingface.co/Qwen/Qwen3.6-35B-A3B) as an alternative using a [compatible MLX build](https://huggingface.co/mlx-community/Qwen3.6-35B-A3B-4bit). Verify serving and tool parsing first. It was not installed or benchmarked here. Use the same cases and limits before changing defaults.

## How to decide

The target of three to five tasks per half hour implies **6–10 minutes per accepted task**. Time the required gates alone on a warm checkout and multiply by the number of required commits to estimate the minimum verification cost. Use historical snapshots for comparisons, with remotes disabled and no concurrent writer in Verse. Include a documentation move, a focused Rust change, a TypeScript change, a cross-workspace migration and an interrupted-task recovery. Run each three times with each candidate. Keep solution commits out of model context. Score correct scope, held-out tests, project gates, handoff accuracy, clean Git boundaries, intervention count, wall time and failures. Count failed attempts in total elapsed time. Reject any setup that claims disabled work or advances past unfinished changes. Compare accepted tasks per hour with the same mix of tasks.

### Reproduce the measurements

From local_ai, with the intended server already loaded on port 8080, run these commands. The first reads local logs and the session database. It only covers matching logged local foreground turns still present. The second sends synthetic code. The last two send historical Verse excerpts to loopback. They do not start Hermes, write to Verse or rerun Cargo.

```sh
python3 -B scripts/hermes_stats.py
python3 -B scripts/bench_mlx.py --lines 40 650 2600
python3 -B scripts/replay_apps.py
python3 -B scripts/replay_apps.py --grounded --retry
```
