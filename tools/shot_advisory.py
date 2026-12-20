"""Offline viewing-order advice for one unresolved AVS shot. Never opens media."""
import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from avs.director import _read, direct

LEVELS = ["无直接帮助或仅主题相关", "仅满足部分画面意图", "独立完整满足画面意图"]
QUESTION = "只按描述独立满足画面意图的程度评分，不推测未描述的画面。"
PRIVATE = re.compile(
    r"[/\\:@]|\.(?:mp4|mov|mkv|webm|avi|m4v|wav)\b|https?\b|www\.", re.IGNORECASE
)


def require(condition):
    if not condition:
        raise ValueError("review required")


def prepare(path):
    data = _read(path)
    require(data["approved"] is True)

    def local(key):
        name = data[key]
        require(Path(name).name == name and name.endswith(".json") and ":" not in name)
        return path.parent / name

    board = direct(local("brief"), local("catalog"),
                   decisions=local("decisions") if "decisions" in data else None)
    require(board == _read(local("board")) and data["shot"] in board["unresolved"])
    shot = next(s for s in board["shots"] if s["id"] == data["shot"])
    require(shot["selected"] is None and shot["route"] == "review")
    priorities = {k: board["components"][k].get("priority", 0) for k in shot["candidates"]}
    maximum = max(priorities.values())
    names = [k for k, priority in priorities.items() if priority == maximum]
    descriptions = data["descriptions"]
    require(2 <= len(names) <= 8 and descriptions.keys() == set(names))
    for text in [data["intent"], *descriptions.values()]:
        require(isinstance(text, str) and text.strip() and len(text) <= 300
                and text.isprintable() and not PRIVATE.search(text))

    # Alias numbers, punctuation and formatting must not create artificial differences.
    normalized = [re.sub(r"[\W_]+", "", text.casefold()) for text in descriptions.values()]
    require(all(normalized) and len(set(normalized)) == len(names))

    # Bind every local ID to the entire batch, including edits to sibling summaries.
    batch = [board["fingerprint"], shot["id"], names, data["intent"], descriptions, QUESTION, LEVELS]
    digest = hashlib.sha256(json.dumps(batch, sort_keys=True).encode()).hexdigest()
    requests = []
    for index, name in enumerate(names, 1):
        state = f"画面意图：{data['intent']}\n候选 {index}：{descriptions[name]}"
        requests.append({"id": f"{digest}-{index}", "tool": "score_levels",
                         "arguments": {"state": state, "question": QUESTION, "levels": LEVELS}})
    return names, requests


def number(value, low, high=math.inf):
    return type(value) in (float, int) and math.isfinite(value) and low <= value <= high


def rank(names, requests, receipts):
    require(isinstance(receipts, list) and len(receipts) == len(requests))
    expected = {request["id"]: (request, name) for request, name in zip(requests, names)}
    scores = {}
    models = set()
    for receipt in receipts:
        request, name = expected.pop(receipt["request"]["id"])
        require(request == receipt["request"])
        reply = receipt["reply"]
        require(reply["isError"] is False)
        result = reply["structuredContent"]
        require(result["needs_review"] is False and number(result["confidence"], .8, 1))
        require(isinstance(result["model"], str) and result["model"].strip())
        models.add(result["model"])
        require(result["levels"] == LEVELS and number(result["score"], 0, 2)
                and number(result["cost_usd"], 0) and number(result["elapsed_ms"], 0))
        probs = result["probabilities"]
        require(probs.keys() == set(LEVELS) and all(number(p, 0, 1) for p in probs.values()))
        require(math.isclose(sum(probs.values()), 1, abs_tol=1e-6))
        mean = sum(i * probs[level] for i, level in enumerate(LEVELS))
        require(math.isclose(mean, result["score"], abs_tol=1e-6))
        scores[name] = result["score"]
    require(len(models) == 1)
    ordered = sorted(names, key=scores.get, reverse=True)
    # Require a half-level gap and a meaningful match. Never split a tied group.
    for cut in range(1, min(3, len(names))):
        last = scores[ordered[cut - 1]]
        if last >= 1 and last - scores[ordered[cut]] >= .5:
            return ordered[:cut]
    return []


def advise(path, receipts=None):
    try:
        names, requests = prepare(path)
        if receipts is None:
            return {"status": "prepared", "requests": requests, "preferred": []}
        preferred = rank(names, requests, _read(receipts))
        return {"status": "advisory" if preferred else "abstain",
                "requests": [], "preferred": preferred}
    except (KeyError, AttributeError, TypeError, ValueError, OSError, OverflowError, RecursionError):
        return {"status": "abstain", "requests": [], "preferred": []}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--receipts", type=Path)
    args = parser.parse_args()
    print(json.dumps(advise(args.input, args.receipts)))
