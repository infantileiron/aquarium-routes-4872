"""原导览单中途闭馆后的余程接续（reroute）。

业务不变量（见任务说明）：
- 从原单最后一个已听完的展缸接续，已听点不进入余程；
- 沿用原单的语言、无障碍要求与当前剩余时间；
- 优先保留原定展缸，其次选择同锚点、绕行时间短的候选；
- 新发余程的每个点都必须与当前闭馆集合不相交（闭馆与改线并发时以本次读到的策略为准）；
- 同一改线单号（reroute_ref）重试只返回同一余程，不重复发放；
- 已发放余程因后续闭馆失效后终态失效，重放不再返回该余程，也不在原单号下补发；
- 到访记录始终挂在原发放单上，实验组别继承原单，迟到记录不改写改线快照。
"""

from hashlib import sha256
from math import ceil

from .engine import identifier, text_set

REF_FIELDS = ("reroute_ref", "change_ref", "continuation_ref", "reroute_key")
TIME_FIELDS = ("remaining_minutes", "remaining", "time_left", "minutes")


def _key(prefix, *parts):
    safe = "\0".join(parts).encode()
    return prefix + "-" + sha256(safe).hexdigest()[:24]


def _lookup(records, record_id):
    return next((record for record in records if record["id"] == record_id), None)


def _first(payload, names):
    for name in names:
        if name in payload and payload[name] is not None:
            return payload[name]
    return None


def stop_minutes(route, stop):
    """单讲解点时长：目录显式给出 stop_minutes 时用之，否则按路线总时长均摊（向上取整）。"""
    explicit = route.get("stop_minutes")
    if isinstance(explicit, dict):
        value = explicit.get(stop)
        if type(value) is int and value > 0:
            return value
    stops = route.get("stops") or []
    total = route.get("minutes")
    if type(total) is int and total > 0 and stops:
        return max(1, ceil(total / len(stops)))
    return 1


def heard_progress(issue, records):
    """返回 (最后听完锚点, 已听集合, 按原单顺序排列的已听点)。"""
    arrivals = [row for row in records
                if row.get("kind") == "arrival" and row.get("issue") == issue["id"]]
    heard = []
    for arrival in arrivals:
        stop = arrival.get("stop")
        if isinstance(stop, str) and stop not in heard:
            heard.append(stop)
    ordered = [stop for stop in issue.get("stops", []) if stop in heard]
    anchor = ordered[-1] if ordered else (heard[-1] if heard else None)
    return anchor, set(heard), ordered


def resolve_constraints(issue, payload):
    """语言/无障碍以原导览单快照为准；载荷值只在旧单缺少快照时兜底。"""
    language = payload.get("language")
    if not isinstance(language, str) or not language.strip():
        language = issue.get("language") or "zh"
    language = identifier(language, "语言")

    step_free = payload.get("step_free")
    if type(step_free) is not bool:
        step_free = bool(issue.get("step_free", False))

    themes_value = payload.get("themes")
    if isinstance(themes_value, list):
        themes = text_set(themes_value, "主题")
    else:
        themes = {item for item in issue.get("themes", []) if isinstance(item, str)}
    return language, step_free, themes


def resolve_remaining(issue, payload, original_route, heard_ordered):
    """剩余时间：显式登记优先；否则用原单时间预算扣除已听点估时；再缺省按上限放宽。"""
    raw = _first(payload, TIME_FIELDS)
    if raw is not None:
        if type(raw) is not int or not 1 <= raw <= 180:
            raise ValueError("剩余分钟数须为 1–180 的整数")
        return raw, f"剩余时间按改线请求登记为 {raw} 分钟，余程段耗时不得超过它"

    elapsed = sum(stop_minutes(original_route, stop) for stop in heard_ordered) if original_route else 0
    budget = issue.get("minutes")
    if type(budget) is int and 1 <= budget <= 180:
        remaining = max(0, budget - elapsed)
        basis = "目录未提供逐点时长，已听点按路线总时长均摊向上取整"
        return remaining, (f"原单可用时间 {budget} 分钟，已听 {len(heard_ordered)} 点估时 {elapsed} 分钟"
                           f"（{basis}），剩余约 {remaining} 分钟")
    return 180, "原单未登记时间预算，按 180 分钟上限校验余程耗时"


def rank_candidates(routes, *, anchor, heard, closed, language, step_free, themes,
                    remaining, original_unheard, fallback_rank):
    """生成余程候选卡与排除记录。硬约束（语言/无障碍/时间/闭馆）先行，再按保留度与绕行排序。"""
    cards = []
    rejected = []
    for route in routes:
        if route.get("kind") != "route":
            continue
        route_id = route["id"]
        route_name = route.get("name", route_id)
        stops = list(route.get("stops", []))

        if language not in route.get("languages", []):
            rejected.append({"id": route_id, "name": route_name,
                             "reasons": [f"原语言为 {language}，该路线只支持 {route.get('languages', [])}"]})
            continue
        if step_free and not route.get("step_free"):
            rejected.append({"id": route_id, "name": route_name,
                             "reasons": ["原单要求全程无障碍（step_free），该路线含非无障碍段"]})
            continue

        anchor_index = stops.index(anchor) if anchor in stops else -1
        anchor_shared = anchor_index >= 0
        if anchor_shared:
            segment = stops[anchor_index + 1:]
        else:
            segment = list(stops)
        # 已听点绝不重复进入余程（锚点本身及其前序点都已听完）。
        segment = [stop for stop in segment if stop not in heard]
        if not segment:
            rejected.append({"id": route_id, "name": route_name,
                             "reasons": ["从最后听完的锚点之后没有未听讲解点"]})
            continue

        blocked = [stop for stop in segment if stop in closed]
        if blocked:
            rejected.append({"id": route_id, "name": route_name,
                             "reasons": [f"余程经过已关闭展缸：{'、'.join(blocked)}"]})
            continue

        segment_minutes = sum(stop_minutes(route, stop) for stop in segment)
        if segment_minutes > remaining:
            rejected.append({"id": route_id, "name": route_name,
                             "reasons": [f"余程段约需 {segment_minutes} 分钟，超过剩余 {remaining} 分钟"]})
            continue

        preserved = [stop for stop in segment if stop in original_unheard]
        reasons = [f"语言 {language} 与无障碍要求均满足"]
        if anchor_shared:
            reasons.append(f"与原单共享最后听完的锚点「{anchor}」，直接接续 {segment}，不跨区绕行")
        else:
            reasons.append(f"不含锚点「{anchor}」，需先前往「{route_name}」区域，按绕行候选排序")
        if preserved:
            reasons.append(f"保留原定未听展缸 {preserved}")
        else:
            reasons.append("原单剩余展缸已关闭或不在该路线，无法原样保留")
        reasons.append(f"余程段估时 {segment_minutes} 分钟 ≤ 剩余 {remaining} 分钟，且不含关闭点")

        matched = sorted(themes.intersection(route.get("themes", [])))
        card = {
            "id": route_id,
            "name": route_name,
            "minutes": route.get("minutes"),
            "stops": segment,
            "route_stops": stops,
            "step_free": route.get("step_free"),
            "theme_matches": matched,
            "anchor": anchor,
            "anchor_shared": anchor_shared,
            "preserved_stops": preserved,
            "detour": not anchor_shared,
            "segment_minutes": segment_minutes,
            "reasons": reasons,
        }
        key = (
            -len(preserved),                                  # 尽量保留原定展缸
            0 if anchor_shared else 1,                        # 同锚点接续优先，少绕行
            segment_minutes,                                  # 绕行/讲解耗时更短
            len(segment),
            fallback_rank.get(route_id, len(fallback_rank)),
            route_id,
        )
        cards.append((key, card))

    cards.sort(key=lambda item: item[0])
    return [card for _, card in cards], rejected


def progress_snapshot(issue, records, heard_ordered):
    arrivals = [row for row in records
                if row.get("kind") == "arrival" and row.get("issue") == issue["id"]]
    return {
        "issue_id": issue["id"],
        "issue_ref": issue.get("issue_ref"),
        "route": issue.get("route"),
        "route_name": issue.get("route_name"),
        "route_stops": list(issue.get("stops", [])),
        "heard_stops": heard_ordered,
        "arrival_ids": [arrival.get("id") for arrival in arrivals],
        "progress_preserved": True,
    }


def card_view(card):
    return {key: card[key] for key in (
        "id", "name", "minutes", "stops", "step_free", "theme_matches",
        "segment_minutes", "route_stops", "anchor", "anchor_shared",
        "preserved_stops", "detour", "reasons")}


def issued_view(record, *, replayed):
    candidates = record.get("candidates") or []
    continuation = card_view(candidates[0]) if candidates else None
    return {
        "command": "reroute_route",
        "status": record.get("status", "issued"),
        "replayed": replayed,
        "reroute_id": record["id"],
        "id": record["id"],
        "visitor": record["visitor"],
        "issue_id": record["issue"],
        "issue_ref": record.get("issue_ref"),
        "reroute_ref": record["reroute_ref"],
        "experiment": record.get("experiment"),
        "variant": record.get("variant"),
        "attribution": "original_issue_group",
        "language": record.get("language"),
        "step_free": record.get("step_free"),
        "themes": record.get("themes", []),
        "anchor": record.get("anchor"),
        "heard_stops": record.get("heard_stops", []),
        "remaining_minutes": record.get("remaining_minutes"),
        "closed_stops": record.get("closed_stops", []),
        "route": record.get("route"),
        "stops": record.get("stops", []),
        "segment_minutes": record.get("segment_minutes"),
        "continuation": continuation,
        "items": [card_view(card) for card in candidates],
        "reasons": record.get("reasons", []),
        "rejected": record.get("rejected", []),
        "progress": record.get("progress", {}),
    }


def invalidated_view(existing, closed):
    dead = sorted(set(existing.get("stops", [])) & closed)
    if not dead and existing.get("invalidated_stop"):
        dead = [existing["invalidated_stop"]]
    reason = (f"余程 {existing.get('reroute_ref')} 经过的展缸 {dead} 已关闭，"
              "该余程已失效且不再返回；请使用新的改线单号按当前闭馆状态重新接续")
    return {
        "command": "reroute_route",
        "status": "invalidated",
        "replayed": True,
        "reroute_id": existing["id"],
        "id": existing["id"],
        "visitor": existing.get("visitor"),
        "issue_id": existing.get("issue"),
        "issue_ref": existing.get("issue_ref"),
        "reroute_ref": existing.get("reroute_ref"),
        "experiment": existing.get("experiment"),
        "variant": existing.get("variant"),
        "attribution": "original_issue_group",
        "anchor": existing.get("anchor"),
        "heard_stops": existing.get("heard_stops", []),
        "route": existing.get("route"),
        "stops": existing.get("stops", []),
        "invalidated_stops": dead,
        "continuation": None,
        "items": [],
        "reason": reason,
        "reasons": [reason],
        "progress": existing.get("progress", {"progress_preserved": True}),
    }


def no_route_view(*, visitor, issue, reroute_ref, language, step_free, themes, anchor,
                  heard_ordered, remaining, closed, rejected, time_note, progress):
    reasons = [
        f"从最后听完的展缸「{anchor or '起点'}」接续，已听点 {heard_ordered or '无'} 不重复发放",
        f"原语言 {language}、无障碍要求 {'全程无障碍' if step_free else '不限制'} 为硬约束",
        time_note,
        f"当前封闭点 {sorted(closed) or '无'}，新发余程不得经过",
        "没有候选同时满足全部硬约束与排序偏好；原导览单、已听到访记录与原实验组归属原样保留",
    ]
    return {
        "command": "reroute_route",
        "status": "no_route",
        "replayed": False,
        "reroute_ref": reroute_ref,
        "visitor": visitor,
        "issue_id": issue["id"],
        "issue_ref": issue.get("issue_ref"),
        "experiment": issue.get("experiment"),
        "variant": issue.get("variant"),
        "attribution": "original_issue_group",
        "language": language,
        "step_free": step_free,
        "themes": sorted(themes),
        "anchor": anchor,
        "heard_stops": heard_ordered,
        "remaining_minutes": remaining,
        "closed_stops": sorted(closed),
        "continuation": None,
        "items": [],
        "rejected": rejected,
        "reasons": reasons,
        "progress": progress,
    }


def invalidating_changes(records, stop):
    """闭馆时把经过该点的已发放余程标记为终态失效（返回需要落库的更新记录）。"""
    changes = []
    seen = set()
    for row in records:
        if (row.get("kind") == "reroute"
                and row.get("status", "issued") == "issued"
                and stop in row.get("stops", [])
                and row.get("id") not in seen):
            seen.add(row["id"])
            changes.append({
                **row,
                "status": "invalidated",
                "invalidated_stop": stop,
                "invalidated_reason": f"stop_closed:{stop}",
            })
    return changes


def reroute(payload, records, policy):
    visitor = identifier(payload.get("visitor"), "访客卡")
    issue_ref = identifier(payload.get("issue_ref"), "发放单号")
    reroute_ref = identifier(_first(payload, REF_FIELDS), "改线单号")

    issue_id = _key("issue", visitor, issue_ref)
    issue = _lookup(records, issue_id)
    if issue is None or issue.get("kind") != "issue":
        raise ValueError("原导览单不存在或不属于该访客，无法从其进度接续")

    reroute_id = _key("reroute", issue_id, reroute_ref)
    closed = text_set(policy.get("closed_stops", []), "闭馆点")

    existing = _lookup(records, reroute_id)
    if existing is not None:
        planned = set(existing.get("stops", []))
        still_valid = (existing.get("status", "issued") == "issued"
                       and planned.isdisjoint(closed))
        if still_valid:
            return {"response": issued_view(existing, replayed=True)}
        # 因闭馆失效（或策略闭馆集合已覆盖其站点）的余程不再返回，原单号也不补发。
        return {"response": invalidated_view(existing, closed)}

    anchor, heard, heard_ordered = heard_progress(issue, records)
    language, step_free, themes = resolve_constraints(issue, payload)
    original_route = _lookup(records, issue.get("route"))
    remaining, time_note = resolve_remaining(issue, payload, original_route, heard_ordered)

    original_unheard = [stop for stop in issue.get("stops", []) if stop not in heard]
    fallback_rank = {rid: rank for rank, rid in enumerate(policy.get("fallback_ids", []))}
    candidates, rejected = rank_candidates(
        records, anchor=anchor, heard=heard, closed=closed, language=language,
        step_free=step_free, themes=themes, remaining=remaining,
        original_unheard=original_unheard, fallback_rank=fallback_rank)

    progress = progress_snapshot(issue, records, heard_ordered)
    if not candidates:
        return {"response": no_route_view(
            visitor=visitor, issue=issue, reroute_ref=reroute_ref, language=language,
            step_free=step_free, themes=themes, anchor=anchor,
            heard_ordered=heard_ordered, remaining=remaining, closed=closed,
            rejected=rejected, time_note=time_note, progress=progress)}

    chosen = candidates[0]
    base_reasons = [
        f"从最后听完的展缸「{anchor or '起点'}」接续；已听点 {heard_ordered or '无'} 已避开",
        f"沿用原导览单语言 {language} 与无障碍要求（{'全程无障碍' if step_free else '不限制'}）",
        time_note,
        f"以当前闭馆集合 {sorted(closed) or '空'} 校验，余程不经过任何已关闭点",
        "排序优先级：保留原定未听展缸 → 同锚点接续减少绕行 → 余程耗时更短",
    ]
    record = {
        "id": reroute_id,
        "kind": "reroute",
        "visitor": visitor,
        "issue": issue_id,
        "issue_ref": issue.get("issue_ref", issue_ref),
        "reroute_ref": reroute_ref,
        "experiment": issue.get("experiment"),
        "variant": issue.get("variant"),
        "language": language,
        "step_free": step_free,
        "themes": sorted(themes),
        "anchor": anchor,
        "heard_stops": heard_ordered,
        "route": chosen["id"],
        "route_name": chosen["name"],
        "stops": chosen["stops"],
        "route_stops": chosen["route_stops"],
        "route_minutes": chosen["minutes"],
        "segment_minutes": chosen["segment_minutes"],
        "remaining_minutes": remaining,
        "closed_stops": sorted(closed),
        "preserved_stops": chosen["preserved_stops"],
        "anchor_shared": chosen["anchor_shared"],
        "detour": chosen["detour"],
        "status": "issued",
        "reasons": base_reasons + chosen["reasons"],
        "candidates": [card_view(card) for card in candidates],
        "rejected": rejected,
        "progress": progress,
    }
    return {"changes": [record], "response": issued_view(record, replayed=False)}
