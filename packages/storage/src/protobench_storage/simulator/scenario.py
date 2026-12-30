"""Semantic checks independent of command and channel selection."""

from protobench_storage.formats.descriptors import Tree
from protobench_storage.formats.document import fail
from protobench_frames.model.layout import MAX_FRAME
from protobench_transports.simulator.device import MAX_FRAMES


def _states(rules: list[Tree], initial: str) -> None:
    edges: dict[str, set[str]] = {}
    for rule in rules:
        targets = edges.setdefault(rule.get("state", initial), set())
        if "next_state" in rule:
            targets.add(rule["next_state"])
    pending = {initial}
    reached: set[str] = set()
    while pending:
        state = pending.pop()
        reached.add(state)
        pending.update(edges.get(state, set()) - reached)
    for rule in rules:
        if rule.get("state", initial) not in reached:
            fail(f"rules[{rule['id']}].state", "frame.error.reference")


def validate_device(tree: Tree) -> None:
    link = tree.get("link", {})
    if ("up_ms" in link) != ("down_ms" in link):
        fail("link")
    rules = tree["rules"]
    if not 1 <= len(rules) <= MAX_FRAMES:
        fail("rules", "formats.limit")
    _states(rules, tree.get("initial_state", "start"))
    for rule in rules:
        path = f"rules[{rule['id']}]"
        fault = rule.get("fault")
        if fault == "silence" and rule.get("delay_ms", 0):
            fail(path + ".delay_ms")
        if (fault == "flood") != ("count" in rule):
            fail(path + ".count")
        if (fault == "garbage") != ("garbage" in rule):
            fail(path + ".garbage")
        if len(rule.get("garbage", "")) >= 3 * MAX_FRAME:
            fail(path + ".garbage", "formats.limit")
        if fault in ("silence", "garbage"):
            for source in ("values", "values_expr"):
                if source in rule:
                    key = next(iter(rule[source]), "")
                    fail(f"{path}.{source}" + ("." + key if key else ""))
        duplicates = rule.get("values", {}).keys() & rule.get("values_expr", {}).keys()
        if duplicates:
            fail(path + ".values_expr." + min(duplicates), "formats.duplicate")
