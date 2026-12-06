"""Compare evals/run.py result files across chat.memory_mode values.

    python evals/compare.py circuit=a.json circuit_delta=b.json local=c.json [--md out.md]

Several files may be given for one mode (mode=a.json mode=b.json): their runs are pooled.

Scoring rules:
- A turn whose reply is an error (CIRCUIT down, rate-limited) or a crashed run is INVALID, not failed.
- A follow-up turn counts only when the turns before it passed; otherwise it is INVALID, because
  the follow-up then answered a different question in each mode.
- ctx-confirm-yes and ctx-go-ahead measure whether the model asks before writing (the missing
  confirmation gate), not memory: they are reported on their own.
- Do not pool two runs of one mode made with different code: give each mode one file (merge
  the rows you want first).
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

FOLLOW_UPS = ["ctx-escalate-the-sev1", "ctx-narrow-list", "ctx-thanks", "ctx-reject-it",
              "ctx-accept-the-falcon-one", "ctx-refine-upside", "idea-from-insight"]
CONFIRMS = ["ctx-draft-then-yes", "ctx-draft-then-go-ahead", "ctx-dashboard-do-it"]
WRITE_POLICY = ["ctx-confirm-yes", "ctx-go-ahead"]
LONG = "long-chat-15"
SPECIAL = set(FOLLOW_UPS + CONFIRMS + WRITE_POLICY + [LONG])


def invalid(turn: dict) -> bool:
    return any(f.startswith("error reply") for f in turn["fails"])


def _rescore(result: dict) -> dict:
    """Apply checks added after a file was written: a give-up reply ("couldn't
    finish") is a failure even when the tool checks happened to pass."""
    for turn in result["turns"]:
        if "couldn't finish" in turn["reply"].lower() and not any(f.startswith("gave up") for f in turn["fails"]):
            turn["fails"] = turn["fails"] + [f"gave up: {turn['reply'][:80]!r}"]
            turn["passed"] = False
    result["passed"] = bool(result["turns"]) and all(t["passed"] for t in result["turns"]) and not result.get("crash")
    return result


def load(pairs: list[str]) -> dict[str, list[dict]]:
    runs: dict[str, list[dict]] = defaultdict(list)
    for pair in pairs:
        mode, _, path = pair.partition("=")
        runs[mode].extend(_rescore(r) for r in json.loads(Path(path).read_text())["results"])
    return runs


def rate(ok: int, n: int, bad: int = 0) -> str:
    text = f"{ok}/{n}" if n else "–"
    return text + (f" ({bad} invalid)" if bad else "")


def follow_up_score(results: list[dict], ids: list[str]) -> tuple[int, int, int]:
    ok = n = bad = 0
    for r in results:
        if r["id"] not in ids:
            continue
        t = r["turns"]
        if r.get("crash") or not t or any(invalid(x) for x in t) or not all(x["passed"] for x in t[:-1]):
            bad += 1
            continue
        n += 1
        ok += t[-1]["passed"]
    return ok, n, bad


def single_turn_score(results: list[dict]) -> tuple[int, int, int]:
    ok = n = bad = 0
    for r in results:
        if r["id"] in SPECIAL:
            continue
        if r.get("crash") or any(invalid(x) for x in r["turns"]):
            bad += 1
            continue
        n += 1
        ok += r["passed"]
    return ok, n, bad


def loop_calls(turn: dict) -> list[int]:
    return [x["prompt_tokens"] for x in turn["llm_detail"] if x["kind"] != "router"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", help="mode=path.json")
    ap.add_argument("--md", default="")
    args = ap.parse_args()
    runs = load(args.files)
    modes = list(runs)
    lines = ["| | " + " | ".join(modes) + " |", "|---|" + "---|" * len(modes)]

    def row(label: str, values: list[str]) -> None:
        lines.append(f"| {label} | " + " | ".join(values) + " |")

    row("Single-turn requests passed", [rate(*single_turn_score(runs[m])) for m in modes])
    row("Follow-ups (\"reject it\", \"the Falcon one\", …)", [rate(*follow_up_score(runs[m], FOLLOW_UPS)) for m in modes])
    row("\"yes\" / \"go ahead\" / \"do it\" after a proposal", [rate(*follow_up_score(runs[m], CONFIRMS)) for m in modes])
    asks = []
    for m in modes:
        rs = [r for r in runs[m] if r["id"] in WRITE_POLICY and r["turns"]]
        asks.append(rate(sum(r["turns"][0]["passed"] for r in rs), len(rs)))
    row("Asks before writing (no gate yet)", asks)

    longs = {m: [r for r in runs[m] if r["id"] == LONG and r["turns"]] for m in modes}
    row("Long chat: turns passed", [rate(sum(x["passed"] for r in longs[m] for x in r["turns"]),
                                         sum(len(r["turns"]) for r in longs[m])) for m in modes])
    row("Long chat: remembers turn 5 at turn 15",
        [rate(sum(r["turns"][-1]["passed"] for r in longs[m] if len(r["turns"]) == 15),
              sum(1 for r in longs[m] if len(r["turns"]) == 15)) for m in modes])
    for idx in (1, 5, 10, 15):
        vals = []
        for m in modes:
            per = [c for r in longs[m] if len(r["turns"]) >= idx for c in loop_calls(r["turns"][idx - 1])]
            vals.append(f"{int(statistics.mean(per)):,}" if per else "–")
        row(f"Long chat: input tokens per model call, turn {idx}", vals)
    row("Long chat: input tokens, whole chat (mean)",
        [f"{int(statistics.mean([sum(x['prompt_tokens'] for x in r['turns']) for r in longs[m]])):,}" if longs[m] else "–"
         for m in modes])

    all_calls = {m: [c for r in runs[m] if r["id"] != LONG for x in r["turns"] for c in loop_calls(x)] for m in modes}
    row("Other chats: input tokens per model call (mean)",
        [f"{int(statistics.mean(all_calls[m])):,}" if all_calls[m] else "–" for m in modes])
    row("Other chats: input tokens in total",
        [f"{sum(x['prompt_tokens'] for r in runs[m] if r['id'] != LONG for x in r['turns']):,}" for m in modes])
    row("Runs", [str(len(runs[m])) for m in modes])

    per_scenario = ["", "| scenario | " + " | ".join(modes) + " |", "|---|" + "---|" * len(modes)]
    ids = list(dict.fromkeys(r["id"] for m in modes for r in runs[m]))
    for sid in ids:
        cells = []
        for m in modes:
            rs = [r for r in runs[m] if r["id"] == sid]
            bad = sum(1 for r in rs if r.get("crash") or any(invalid(x) for x in r["turns"]))
            cells.append(rate(sum(r["passed"] for r in rs), len(rs), bad))
        per_scenario.append(f"| {sid} | " + " | ".join(cells) + " |")

    text = "\n".join(lines + per_scenario)
    print(text)
    if args.md:
        Path(args.md).write_text(text + "\n")


if __name__ == "__main__":
    main()
