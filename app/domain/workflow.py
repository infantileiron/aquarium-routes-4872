from hashlib import sha256

from .engine import evaluate, identifier, parse_query


def _key(prefix, *parts):
    safe = "\0".join(parts).encode()
    return prefix + "-" + sha256(safe).hexdigest()[:24]


def _lookup(records, record_id):
    return next((record for record in records if record["id"] == record_id), None)


def _issue(payload, records, policy, context):
    visitor, *_ = parse_query(payload)
    issue_ref = identifier(payload.get("issue_ref"), "发放单号")
    issue_id = _key("issue", visitor, issue_ref)
    existing = _lookup(records, issue_id)
    if existing:
        return {"response": existing}
    result = evaluate(payload, records, policy, context)
    if not result["items"]:
        raise ValueError("没有满足条件的安全游线可发放")
    chosen = result["items"][0]
    issue = {"id": issue_id, "kind": "issue", "visitor": visitor, "issue_ref": issue_ref,
             "route": chosen["id"], "stops": chosen["stops"], "variant": result["variant"],
             "experiment": result["experiment"], "fallback_reason": result["fallback_reason"]}
    changes = [issue]
    if result["variant"]:
        existing_programs = [row for row in records if row.get("kind") == "program" and row["visitor"] == visitor]
        if not existing_programs:
            changes.append({"id": _key("program", visitor), "kind": "program", "visitor": visitor,
                            "experiment": result["experiment"], "variant": result["variant"]})
    return {"changes": changes, "response": issue}


def _complete(payload, records):
    visitor = identifier(payload.get("visitor"), "访客卡")
    issue_ref = identifier(payload.get("issue_ref"), "发放单号")
    stop = identifier(payload.get("stop"), "展缸讲解点")
    issue = _lookup(records, _key("issue", visitor, issue_ref))
    if not issue or stop not in issue["stops"]:
        raise ValueError("到访点须来自该访客已发放的游线")
    record_id = _key("arrival", issue["id"], stop)
    existing = _lookup(records, record_id)
    if existing:
        return {"response": existing}
    arrival = {"id": record_id, "kind": "arrival", "issue": issue["id"], "stop": stop,
               "variant": issue["variant"], "route": issue["route"]}
    return {"changes": [arrival], "response": arrival}


def _set_stop(payload, records, policy):
    stop = identifier(payload.get("stop"), "展缸讲解点")
    closed = payload.get("closed")
    if type(closed) is not bool or not any(
        row.get("kind") == "route" and stop in row["stops"] for row in records
    ):
        raise ValueError("只能开闭已有讲解点，且关闭状态须为布尔值")
    schedule = set(policy["closed_stops"])
    if closed:
        schedule.add(stop)
    else:
        schedule.discard(stop)
    return {"policy": {**policy, "closed_stops": sorted(schedule)},
            "response": {"stop": stop, "closed": closed}}


def apply(command, payload, records, policy, context):
    if command == "issue_route":
        return _issue(payload, records, policy, context)
    if command == "complete_stop":
        return _complete(payload, records)
    if command == "set_stop":
        return _set_stop(payload, records, policy)
    raise ValueError("未知游线操作")
