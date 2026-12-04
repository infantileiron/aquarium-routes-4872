#!/usr/bin/env python3
"""浅屿水族馆·圆窗/水母幕闭馆后的余程接续场景复现脚本。

按任务叙述驱动真实的 CatalogService（与 `python3 -m app operate` 同一落库路径）：
  1. seed 目录与策略（generation 1，闭馆点为空）；
  2. 用 examples/query.json 的 canonical 访客 CARD-257（en/20 分钟/无障碍/jelly）
     发放原导览单 -> SH-jelly 水母听潮 [圆窗, 水母幕]，稳定散列落入对照组 control；
  3. 登记「圆窗」已听完；
  4. 登记「水母幕」关闭（即 examples/operation.json 的事件）；
  5. 为原导览单推荐并发放余程（reroute_route）；
  6. 同改线单号重试 -> 不重复发放；
  7. 余程所经「珊瑚缸」随后关闭 -> 该余程终态失效；
  8. 同单号再试 -> 失效余程不再返回；新单号在双缸关闭下 -> 无路可接、保留进度；
  9. 改线后迟到的圆窗到访重放 -> 仍挂原单、仍归 control 组。

用法：
  python3 scripts/run_reroute_scenario.py [--db data/reroute-scenario.sqlite3]
                                          [--remaining 20] [--report /tmp/report.json]
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.access import Actor  # noqa: E402
from app.domain.workflow import apply  # noqa: E402
from app.inventory import rows_at_head  # noqa: E402
from app.policies import get as get_policy  # noqa: E402
from app.releases import active  # noqa: E402
from app.service import CatalogService  # noqa: E402

VISITOR = "CARD-257"
ISSUE_REF = "SHEET-CARD-257-JELLY"
REROUTE_REF = "REROUTE-CARD-257-01"
PUBLISHER = Actor("duty-operator", "publisher")


def main():
    parser = argparse.ArgumentParser(description="复现圆窗后下一缸关闭的余程接续场景")
    parser.add_argument("--db", default=str(ROOT / "data" / "reroute-scenario.sqlite3"))
    parser.add_argument("--remaining", type=int, default=20,
                        help="改线时刻登记的剩余可听分钟数（默认 20，即沿用原单时间上限）")
    parser.add_argument("--report", default=None, help="把 JSON 报告同时写入该路径")
    args = parser.parse_args()

    db_path = Path(args.db)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        path = Path(str(db_path) + suffix)
        if path.exists():
            path.unlink()

    service = CatalogService(db_path)
    report = {"scenario": "圆窗听完、下一缸水母幕关闭后的余程接续", "steps": []}

    def record(name, output):
        report["steps"].append({"step": name, "output": output})
        return output

    def operate(command, payload, key, generation):
        body = {"command": command, "payload": payload, "expected_generation": generation}
        output = service.edit(PUBLISHER, "operate", body, key)
        return output, output["generation"]

    seed = service.seed()
    generation = seed["generation"]
    record("seed", {"generation": generation, "created": seed.get("created")})

    query = json.loads((ROOT / "examples" / "query.json").read_text(encoding="utf-8"))
    issue_out, generation = operate(
        "issue_route", {**query, "issue_ref": ISSUE_REF}, "scenario-issue-257", generation)
    record("issue_route", issue_out)
    original_issue = issue_out["response"]
    report["original_sheet"] = {
        "visitor": VISITOR, "route": original_issue["route"], "stops": original_issue["stops"],
        "experiment": original_issue["experiment"], "variant": original_issue["variant"],
        "language": original_issue["language"], "minutes_budget": original_issue["minutes"],
        "step_free": original_issue["step_free"],
    }

    arrival_out, generation = operate(
        "complete_stop", {"visitor": VISITOR, "issue_ref": ISSUE_REF, "stop": "圆窗"},
        "scenario-arrival-round-window", generation)
    record("complete_stop_圆窗", arrival_out)

    close_jelly, generation = operate(
        "set_stop", {"stop": "水母幕", "closed": True},
        "scenario-close-jelly-curtain", generation)
    record("set_stop_水母幕_closed", close_jelly)

    rr_payload = {"visitor": VISITOR, "issue_ref": ISSUE_REF,
                  "reroute_ref": REROUTE_REF, "remaining_minutes": args.remaining}
    rr_out, generation = operate("reroute_route", rr_payload, "scenario-reroute-01", generation)
    record("reroute_route_primary", rr_out)
    primary = rr_out["response"]
    report["recommendation"] = {
        "status": primary["status"], "anchor": primary["anchor"],
        "heard_stops": primary["heard_stops"], "variant": primary["variant"],
        "continuation": primary["continuation"], "items": primary["items"],
        "rejected": primary["rejected"], "reasons": primary["reasons"],
    }

    # 同改线单号、换幂等键重试：业务层只返回原余程，不产生新发放。
    retry_out, generation = operate("reroute_route", rr_payload,
                                    "scenario-reroute-01-retry-key", generation)
    record("reroute_retry_same_ref", retry_out)
    report["retry_deduped"] = {
        "replayed": retry_out["response"].get("replayed"),
        "changed": retry_out["changed"],
        "same_reroute_id": retry_out["response"].get("reroute_id") == primary.get("reroute_id"),
    }

    # 余程所经的珊瑚缸随后关闭：已发放余程失效。
    close_reef, generation = operate(
        "set_stop", {"stop": "珊瑚缸", "closed": True},
        "scenario-close-reef-tank", generation)
    record("set_stop_珊瑚缸_closed_invalidates", close_reef)

    dead_retry, generation = operate("reroute_route", rr_payload,
                                     "scenario-reroute-01-after-closure", generation)
    record("reroute_replay_after_invalidation", dead_retry)
    report["invalidated_replay"] = {
        "status": dead_retry["response"]["status"],
        "continuation": dead_retry["response"].get("continuation"),
        "reason": dead_retry["response"].get("reason"),
        "changed": dead_retry["changed"],
    }

    # 新改线单号面对双缸关闭：无路可接则保留进度。
    new_rr, generation = operate(
        "reroute_route",
        {"visitor": VISITOR, "issue_ref": ISSUE_REF,
         "reroute_ref": "REROUTE-CARD-257-02", "remaining_minutes": args.remaining},
        "scenario-reroute-02-no-route", generation)
    record("reroute_new_ref_no_route", new_rr)
    report["final_no_route"] = {
        "status": new_rr["response"]["status"],
        "reasons": new_rr["response"]["reasons"],
        "progress": new_rr["response"]["progress"],
    }

    # 改线后迟到的圆窗到访重放：幂等且仍归原实验组。
    late_out, generation = operate(
        "complete_stop", {"visitor": VISITOR, "issue_ref": ISSUE_REF, "stop": "圆窗"},
        "scenario-late-arrival-round-window", generation)
    record("late_complete_stop_圆窗_replay", late_out)
    report["late_arrival_attribution"] = {
        "arrival_id": late_out["response"]["id"],
        "issue_id": late_out["response"]["issue"],
        "variant": late_out["response"]["variant"],
        "route": late_out["response"]["route"],
        "same_as_first_arrival": late_out["response"]["id"] == arrival_out["response"]["id"],
    }

    # 只读的剩余时间阈值分析：同一“仅水母幕关闭”状态下，不同剩余预算的接续结果。
    with service.store.transaction() as db:
        current = active(db)
        live_rows = [body for _, _, body in rows_at_head(db)]
        live_policy = get_policy(db, current["revision"])
    threshold_table = []
    for budget in (10, 14, 15, 20, 30):
        probe = apply("reroute_route",
                      {"visitor": VISITOR, "issue_ref": ISSUE_REF,
                       "reroute_ref": f"PROBE-BUDGET-{budget}", "remaining_minutes": budget},
                      live_rows, {**live_policy, "closed_stops": ["水母幕"]}, {})
        resp = probe["response"]
        threshold_table.append({
            "remaining_minutes": budget,
            "status": resp["status"],
            "chosen": resp["continuation"]["id"] if resp.get("continuation") else None,
            "segment_stops": resp["continuation"]["stops"] if resp.get("continuation") else None,
            "segment_minutes": resp["continuation"]["segment_minutes"] if resp.get("continuation") else None,
        })
    report["time_gate_thresholds"] = threshold_table
    report["final_generation"] = generation
    report["db"] = str(db_path)

    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.report:
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
