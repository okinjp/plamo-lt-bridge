#!/usr/bin/env python3
"""Benchmark PLaMo 3 Translate on this machine and print recommended settings.

Starts llama-server with several thread counts, runs the standard cases,
measures latency / generation speed / memory, and finishes with a
recommendation for three deployment patterns:

  dedicated   - the machine (or VM) is mostly for translation
  co-hosted   - translation shares the machine with other services
  low-memory  - tight RAM; includes the resident-memory warning from our
                measurements (below ~400MB of resident memory for the
                0.8B model, generation slows down 5-7x)

Usage:
  python3 bench.py --llama-server /path/to/llama-server \
      --models model-Q4_K_M.gguf[,model-Q4_0.gguf] [--threads 1,2,4]

Results are printed as a table and also written to bench-results.json
(unless --no-save is given).
"""
import argparse
import json
import os
import platform
import subprocess
import sys
import time
import urllib.request

CASES = [
    {"name": "A_short_en-ja", "source": "en", "target": "ja",
     "text": "The meeting has been rescheduled to next Monday."},
    {"name": "B_note_ja-en", "source": "ja", "target": "en",
     "text": "今日は朝から雨だったけど、昼過ぎにやんで夕方の空がすごくきれいだった。温かいハニーミルクティーを淹れて、窓のそばで少し読書をした。こういう静かな一日が一番好きだなと思う。"},
    {"name": "C_note_en-ja", "source": "en", "target": "ja",
     "text": "I spent the afternoon working on a small update for our community server. The main change improves how custom emoji are displayed in the timeline, and it also fixes a bug where notifications were sometimes delayed. Everything is tested now and will be deployed tonight if nothing else comes up."},
    {"name": "D_long_ja-en", "source": "ja", "target": "en",
     "text": "このサーバーは小さなコミュニティのために個人が運営しているものです。参加者はそれぞれ自分のペースで投稿し、好きな作品や日々の出来事を共有しています。管理者はサーバーを安定して動かし続けるために定期的にソフトウェアを更新し、セキュリティに関する告知にも目を通しています。先週は新しいバージョンが公開されたため、週末にテスト環境で動作を確認し、問題がなければ本番へ反映する予定です。反映の際にはまたお知らせします。"},
    {"name": "E_short_zh-ja", "source": "zh-Hans", "target": "ja",
     "text": "我们计划下周去海边旅行，希望天气晴朗。"},
]


def post_json(url, payload, timeout=600):
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def wait_health(port, proc, timeout=300):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"llama-server exited with {proc.returncode}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=3) as resp:
                if json.loads(resp.read().decode()).get("status") == "ok":
                    return
        except Exception:
            time.sleep(1)
    raise RuntimeError("llama-server did not become healthy in time")


def proc_memory(pid):
    """(rss_mb, anon_mb) from /proc/<pid>/smaps_rollup + status."""
    rss = anon = None
    try:
        with open(f"/proc/{pid}/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) / 1024
    except OSError:
        pass
    try:
        with open(f"/proc/{pid}/smaps_rollup") as fh:
            for line in fh:
                if line.startswith("Anonymous:"):
                    anon = int(line.split()[1]) / 1024
    except OSError:
        pass
    return rss, anon


def run_config(llama, model, threads, port, ctx):
    cmd = [llama, "-m", model, "-c", str(ctx), "--port", str(port),
           "--host", "127.0.0.1", "--alias", "plamo-3-translate",
           "--jinja", "--no-prefill-assistant", "-t", str(threads)]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        wait_health(port, proc)
        rss0, anon0 = proc_memory(proc.pid)
        rows = []
        for case in CASES:
            payload = {
                "model": "plamo-3-translate",
                "messages": [{"role": "user", "content": case["text"]}],
                "chat_template_kwargs": {
                    "source_lang": case["source"].lower(),
                    "target_lang": case["target"].lower(),
                },
                "temperature": 0, "max_tokens": 2048,
                "stop": ["<|plamo:tag|>", "<|plamo:bos|>"],
            }
            started = time.time()
            body = post_json(f"http://127.0.0.1:{port}/v1/chat/completions", payload)
            elapsed = time.time() - started
            timings = body.get("timings") or {}
            tps = timings.get("predicted_per_second")
            if not tps:
                usage = body.get("usage") or {}
                if usage.get("completion_tokens"):
                    tps = usage["completion_tokens"] / elapsed
            rows.append({"case": case["name"], "seconds": round(elapsed, 2),
                         "gen_tok_s": round(tps, 1) if tps else None})
        rss1, anon1 = proc_memory(proc.pid)
        return {"threads": threads, "cases": rows,
                "rss_mb_after_load": rss0, "anon_mb_after_load": anon0,
                "rss_mb_after_cases": rss1, "anon_mb_after_cases": anon1}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def recommend(results, cpus, total_mem_mb):
    """Pick per-pattern recommendations from the measured configurations."""
    def avg_speed(r):
        vals = [c["gen_tok_s"] or 0 for c in r["cases"]]
        return sum(vals) / len(vals) if vals else 0

    by_threads = {r["threads"]: r for r in results}
    full = max(results, key=avg_speed)  # fastest measured, not just max threads
    full_speed = avg_speed(full)
    anon = full.get("anon_mb_after_cases") or 0

    half_threads = max(1, cpus // 2)
    half_candidates = [r for r in results if r["threads"] <= half_threads]
    half = max(half_candidates, key=avg_speed) if half_candidates else None
    half_speed = avg_speed(half) if half else None

    lines = []
    lines.append("== Recommended settings ==")
    lines.append(f"dedicated : -t {full['threads']} -c 8192 "
                 f"(avg {full_speed:.1f} tok/s, resident anon ~{anon:.0f} MB)")
    if half and half["threads"] != full["threads"]:
        keep = (half_speed / full_speed * 100) if full_speed else 0
        lines.append(f"co-hosted : -t {half['threads']} -c 8192 "
                     f"(avg {half_speed:.1f} tok/s, {keep:.0f}% of the dedicated speed, "
                     "leaves the rest of the cores to the host)")
    lines.append(f"low-memory: needs ~{anon:.0f} MB of resident (anonymous) memory "
                 "for the model process; below ~400 MB resident the 0.8B model "
                 "slows down 5-7x in our measurements. zram works as a cushion "
                 "for spill, not as a substitute for resident memory.")
    if total_mem_mb and anon and total_mem_mb < anon * 2:
        lines.append("WARNING: total RAM is less than twice the resident size; "
                     "co-hosting will be tight.")
    lines.append("")
    lines.append("Bridge environment for the co-hosted pattern:")
    lines.append(f"  PLAMO_LT_LLAMA_URL=http://127.0.0.1:8080")
    lines.append(f"  llama-server flags: -t {half['threads'] if half else full['threads']} -c 8192 --parallel 1")
    lines.append(f"  systemd guardrail: MemoryMax=1.5G")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--llama-server", required=True)
    ap.add_argument("--models", required=True,
                    help="comma-separated GGUF paths (compared in order)")
    ap.add_argument("--threads", default=None,
                    help="comma-separated thread counts (default: 1, half, all)")
    ap.add_argument("--port", type=int, default=18100)
    ap.add_argument("--ctx", type=int, default=8192)
    ap.add_argument("--out", default="bench-results.json")
    ap.add_argument("--no-save", action="store_true",
                    help="print results only, do not write the JSON file")
    args = ap.parse_args()

    cpus = os.cpu_count() or 1
    if args.threads:
        thread_list = sorted({int(t) for t in args.threads.split(",")})
    else:
        thread_list = sorted({1, max(1, cpus // 2), cpus})
    total_mem_mb = None
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    total_mem_mb = int(line.split()[1]) / 1024
    except OSError:
        pass

    print(f"machine: {platform.machine()} cpus={cpus} "
          f"mem={total_mem_mb:.0f} MB" if total_mem_mb else
          f"machine: {platform.machine()} cpus={cpus}")
    all_results = {}
    for model in args.models.split(","):
        model = model.strip()
        print(f"\n== {os.path.basename(model)} ==")
        results = []
        for threads in thread_list:
            print(f"  threads={threads} ...", flush=True)
            res = run_config(args.llama_server, model, threads, args.port, args.ctx)
            results.append(res)
            for row in res["cases"]:
                print(f"    {row['case']:<16} {row['seconds']:>6.2f}s  {row['gen_tok_s']} tok/s")
            print(f"    RSS after cases: {res['rss_mb_after_cases']:.0f} MB, "
                  f"anon: {res['anon_mb_after_cases']:.0f} MB")
        all_results[model] = results
        print()
        print(recommend(results, cpus, total_mem_mb))

    if not args.no_save:
        with open(args.out, "w") as fh:
            json.dump({"machine": platform.machine(), "cpus": cpus,
                       "mem_mb": total_mem_mb, "results": all_results},
                      fh, indent=2)
        print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
