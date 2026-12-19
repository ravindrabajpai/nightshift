"""Measure localhost chat latency with synthetic code. No repository or credentials."""
import argparse
import http.client
import json
import time
import uuid


def complete(port, model, messages, limit):
    body = json.dumps(dict(model=model, messages=messages, stream=True,
                           stream_options={"include_usage": True},
                           max_tokens=limit, temperature=0.0))
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=180)
    start = time.monotonic()
    first = last = usage = None
    answer = ""
    try:
        conn.request("POST", "/v1/chat/completions", body, {"Content-Type": "application/json"})
        res = conn.getresponse()
        if res.status != 200:
            raise RuntimeError(f"Server returned HTTP {res.status}")
        for line in res:
            if line.strip() == b"data: [DONE]":
                break
            if not line.startswith(b"data: "):
                continue
            event = json.loads(line[6:])
            if event.get("usage"):
                usage = event["usage"]
            for choice in event.get("choices", []):
                delta = choice.get("delta", {})
                part = delta.get("content") or ""
                if part or delta.get("reasoning_content") or delta.get("reasoning"):
                    last = time.monotonic()
                    first = first or last
                answer += part
    finally:
        conn.close()
    if not usage or first is None or last <= first:
        raise RuntimeError("Need a streaming endpoint with usage and multiple output chunks")
    count = usage["completion_tokens"]
    return answer, dict(prompt=usage["prompt_tokens"],
                        cached=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                        output=count, first_s=round(first-start, 3),
                        approx_decode_tps=round((count-1)/(last-first), 1),
                        elapsed_s=round(time.monotonic()-start, 3))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--model", default="default_model", help="Use server default to avoid switching models")
    p.add_argument("--lines", type=int, nargs="+", default=[40, 800, 3200])
    p.add_argument("--tokens", type=int, default=192)
    args = p.parse_args()
    for lines in args.lines:
        code = "".join(f"pub fn f{i}(x: u32) -> u32 {{ x.wrapping_add({i}) }}\n"
                       for i in range(lines))
        prompt = (f"// Sample {uuid.uuid4().hex}\n{code}\n"
                  "Write 30 individual Rust unit tests, one per function, starting with f0. "
                  "Return code only. Do not use loops.")
        messages = [dict(role="user", content=prompt)]
        for phase in ["new", "followup"]:
            answer, stats = complete(args.port, args.model, messages, args.tokens)
            print(json.dumps(dict(lines=lines, phase=phase, **stats)), flush=True)
            if not answer:
                break
            messages.extend([dict(role="assistant", content=answer),
                             dict(role="user", content="Continue with 30 more individual tests in Rust.")])


if __name__ == "__main__":
    main()
