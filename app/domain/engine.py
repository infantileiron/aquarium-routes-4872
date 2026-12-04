from hashlib import blake2b


def identifier(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 80:
        raise ValueError(f"{label}须为 1–80 字的标识")
    return value.strip()


def text_set(value, label):
    if not isinstance(value, list) or len(value) > 20:
        raise ValueError(f"{label}须为最多 20 项的列表")
    return {identifier(item, label) for item in value}


def parse_query(query):
    visitor = identifier(query.get("visitor"), "访客卡")
    language = identifier(query.get("language", "zh"), "语言")
    minutes = query.get("minutes", 30)
    step_free = query.get("step_free", False)
    if type(minutes) is not int or not 1 <= minutes <= 180 or type(step_free) is not bool:
        raise ValueError("分钟数须为 1–180 的整数，且无障碍字段须为布尔值")
    return visitor, language, minutes, step_free, text_set(query.get("themes", []), "主题")


def bucket(visitor, policy):
    digest = blake2b(digest_size=8, person=b"audio-routes")
    for value in (policy["experiment"], policy["salt"], visitor):
        encoded = value.encode()
        digest.update(len(encoded).to_bytes(4, "big"))
        digest.update(encoded)
    return int.from_bytes(digest.digest(), "big") % 100


def eligible(route, language, minutes, step_free, closed_stops):
    return (
        route.get("kind") == "route"
        and language in route["languages"]
        and route["minutes"] <= minutes
        and (not step_free or route["step_free"])
        and closed_stops.isdisjoint(route["stops"])
    )


def recommendation_cards(routes, themes, fallbacks, variant):
    fallback_rank = {record_id: rank for rank, record_id in enumerate(fallbacks)}
    method = variant or "fallback"
    ranked = []
    for route in routes:
        matched = sorted(themes.intersection(route["themes"]))
        if method == "fallback" and route["id"] not in fallback_rank:
            continue
        fallback_position = fallback_rank.get(route["id"], len(fallback_rank))
        if method == "treatment":
            key = (-len(matched), route["minutes"], fallback_position, route["id"])
        elif method == "control":
            key = (route["default_rank"], route["minutes"], route["id"])
        else:
            key = (fallback_position, route["minutes"], route["id"])
        ranked.append((key, {
            "id": route["id"], "name": route["name"], "minutes": route["minutes"],
            "stops": route["stops"], "step_free": route["step_free"], "theme_matches": matched,
        }))
    return [item for _, item in sorted(ranked)]


def evaluate(query, records, policy, context):
    visitor, language, minutes, step_free, themes = parse_query(query)
    treatment = policy.get("treatment_percent")
    if type(treatment) is not int or not 0 <= treatment <= 100 or type(policy.get("enabled")) is not bool:
        raise ValueError("实验分流策略配置无效")
    programs = [row for row in records if row.get("kind") == "program" and row.get("visitor") == visitor]
    if len(programs) > 1:
        raise ValueError("访客卡存在重复的互斥实验归属")
    assignment = None
    fallback_reason = None
    if not policy["enabled"]:
        fallback_reason = "experiment_disabled"
    elif programs and programs[0]["experiment"] != policy["experiment"]:
        fallback_reason = "mutual_exclusion"
    elif programs:
        assignment = programs[0]["variant"]
    else:
        assignment = "treatment" if bucket(visitor, policy) < treatment else "control"

    closed = text_set(policy["closed_stops"], "闭馆点")
    accepted = [row for row in records if eligible(row, language, minutes, step_free, closed)]
    cards = recommendation_cards(accepted, themes, policy["fallback_ids"], assignment)
    return {
        "items": cards,
        "experiment": policy["experiment"],
        "variant": assignment,
        "fallback_reason": fallback_reason or ("no_eligible_route" if not cards else None),
    }
