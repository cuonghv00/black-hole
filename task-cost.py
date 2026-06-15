#!/usr/bin/env python3
import json, os, sys

try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(0)

# Extract prompt text
prompt = ""
if "prompt" in data:
    prompt = str(data["prompt"])
else:
    content = data.get("message", {}).get("content", [])
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                prompt = item.get("text", "")
                break
    elif isinstance(content, str):
        prompt = content

if "task cost" not in prompt.lower():
    sys.exit(0)

# Claude Sonnet 4.6 pricing (USD per million tokens)
PRICING = {
    "input": 3.00,
    "output": 15.00,
    "cache_write_5m": 3.75,   # 1.25× base
    "cache_write_1h": 6.00,   # 2.0× base (Claude Code uses 1h TTL)
    "cache_read": 0.30,
}

def find_session():
    cwd = data.get("cwd", os.getcwd())
    sessions_dir = os.path.expanduser("~/.claude/sessions")
    try:
        for fname in os.listdir(sessions_dir):
            if not fname.endswith(".json"):
                continue
            try:
                with open(os.path.join(sessions_dir, fname)) as f:
                    session = json.load(f)
                if session.get("cwd") == cwd:
                    session_id = session["sessionId"]
                    project_dir = cwd.replace("/", "-")
                    jsonl_path = os.path.expanduser(
                        f"~/.claude/projects/{project_dir}/{session_id}.jsonl"
                    )
                    if os.path.exists(jsonl_path):
                        return session_id, jsonl_path
            except Exception:
                continue
    except Exception:
        pass
    return None, None

session_id, jsonl_path = find_session()
if not jsonl_path:
    print(json.dumps({"decision": "block", "reason": "Could not find session transcript."}))
    sys.exit(0)

# Load checkpoint (message IDs already counted in previous calls)
checkpoint_path = f"/tmp/claude_cost_{session_id}.json"
try:
    with open(checkpoint_path) as f:
        checkpoint = json.load(f)
    seen_ids = set(checkpoint.get("seen_ids", []))
    call_count = checkpoint.get("call_count", 0)
except Exception:
    seen_ids = set()
    call_count = 0

# Count only NEW messages since last checkpoint
totals = {
    "input_tokens": 0,
    "output_tokens": 0,
    "cache_write_1h": 0,
    "cache_write_5m": 0,
    "cache_read_input_tokens": 0,
}
title = "Untitled session"
new_ids = set()

with open(jsonl_path) as f:
    for line in f:
        try:
            d = json.loads(line)
            if d.get("aiTitle"):
                title = d["aiTitle"]
            if d.get("isSidechain"):
                continue
            msg = d.get("message", {})
            usage = msg.get("usage")
            if not usage:
                continue
            msg_id = msg.get("id")
            if not msg_id or msg_id in seen_ids or msg_id in new_ids:
                continue
            new_ids.add(msg_id)
            totals["input_tokens"] += usage.get("input_tokens", 0)
            totals["output_tokens"] += usage.get("output_tokens", 0)
            totals["cache_read_input_tokens"] += usage.get("cache_read_input_tokens", 0)
            # Try nested breakdown for 1h vs 5m cache writes
            cache_creation = usage.get("cache_creation", {})
            h1 = cache_creation.get("ephemeral_1h_input_tokens", 0)
            m5 = cache_creation.get("ephemeral_5m_input_tokens", 0)
            if h1 + m5 > 0:
                totals["cache_write_1h"] += h1
                totals["cache_write_5m"] += m5
            else:
                # Flat field — assume 5m TTL as conservative fallback
                totals["cache_write_5m"] += usage.get("cache_creation_input_tokens", 0)
        except Exception:
            continue

# Save updated checkpoint
try:
    with open(checkpoint_path, "w") as f:
        json.dump({
            "seen_ids": list(seen_ids | new_ids),
            "call_count": call_count + 1,
        }, f)
except Exception:
    pass

cache_write_total = totals["cache_write_1h"] + totals["cache_write_5m"]
cost = (
    totals["input_tokens"] * PRICING["input"] / 1_000_000
    + totals["output_tokens"] * PRICING["output"] / 1_000_000
    + totals["cache_write_1h"] * PRICING["cache_write_1h"] / 1_000_000
    + totals["cache_write_5m"] * PRICING["cache_write_5m"] / 1_000_000
    + totals["cache_read_input_tokens"] * PRICING["cache_read"] / 1_000_000
)

period = "session total" if call_count == 0 else f"since last check #{call_count}"
reason = (
    f"Task: {title}\n"
    f"Cost: ${cost:.4f} ({period})\n\n"
    f"Tokens — input: {totals['input_tokens']:,}  |  output: {totals['output_tokens']:,}  |  "
    f"cache-read: {totals['cache_read_input_tokens']:,}  |  cache-write: {cache_write_total:,}"
    f" (1h: {totals['cache_write_1h']:,} / 5m: {totals['cache_write_5m']:,})"
)

print(json.dumps({"decision": "block", "reason": reason}))
