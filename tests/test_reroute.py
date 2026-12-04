import http.client
import json
import subprocess
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Thread

from app.domain.contracts import POLICY, RECORDS
from app.domain.workflow import apply
from app.http_api import create_server
from app.inventory import rows_at_head
from app.errors import Conflict, Forbidden
from tests.support import CatalogCase, PUBLISHER, VIEWER


CANONICAL_QUERY = {
    "visitor": "CARD-257", "language": "en", "minutes": 20,
    "step_free": True, "themes": ["jelly"],
}


def upsert(rows, changes):
    """Mimic the document store: each record id has one head row (updates replace)."""
    by_id = {row["id"]: row for row in rows}
    for change in changes or []:
        by_id[change["id"]] = change
    return list(by_id.values())


def canonical_state(remaining_minutes=20, reroute_ref="rr-257-1", reroute_command="reroute_route"):
    """Run the repo's canonical story up to the first reroute and return threaded state."""
    issue_payload = {**CANONICAL_QUERY, "issue_ref": "sheet-257"}
    issue = apply("issue_route", issue_payload, RECORDS, POLICY, {})
    rows = upsert(RECORDS, issue["changes"])
    issue_record = issue["response"]

    arrival = apply("complete_stop",
                    {"visitor": "CARD-257", "issue_ref": "sheet-257", "stop": "圆窗"},
                    rows, POLICY, {})
    rows = upsert(rows, arrival.get("changes"))

    closure = apply("set_stop", {"stop": "水母幕", "closed": True}, rows, POLICY, {})
    policy = closure["policy"]
    rows = upsert(rows, closure.get("changes"))

    reroute_payload = {"visitor": "CARD-257", "issue_ref": "sheet-257",
                        "reroute_ref": reroute_ref}
    if remaining_minutes is not None:
        reroute_payload["remaining_minutes"] = remaining_minutes
    reroute = apply(reroute_command, reroute_payload, rows, policy, {})
    return {
        "issue": issue_record, "arrival": arrival["response"], "policy": policy,
        "rows": rows, "reroute": reroute, "reroute_payload": reroute_payload,
        "reroute_ref": reroute_ref,
    }


class RerouteDomainTests(unittest.TestCase):
    def test_canonical_story_continues_from_round_window_to_reef_tail(self):
        state = canonical_state(remaining_minutes=20)
        response = state["reroute"]["response"]
        self.assertEqual(response["status"], "issued")
        self.assertFalse(response["replayed"])
        self.assertEqual(response["anchor"], "圆窗")
        self.assertEqual(response["heard_stops"], ["圆窗"])
        # 原导览单 CARD-257 按稳定散列落在对照组（bucket 63 >= 50）。
        self.assertEqual(state["issue"]["variant"], "control")
        self.assertEqual(response["variant"], "control")
        self.assertEqual(response["experiment"], "audio-themes")
        self.assertEqual(response["attribution"], "original_issue_group")
        self.assertEqual(response["language"], "en")
        self.assertTrue(response["step_free"])

        card = response["continuation"]
        self.assertEqual(card["id"], "SH-reef")
        self.assertEqual(card["stops"], ["珊瑚缸"])  # 已听的圆窗不再发放
        self.assertTrue(card["anchor_shared"])
        self.assertEqual(card["segment_minutes"], 14)  # 28 分钟两站均摊向上取整
        # 所有候选都不得经过当前关闭点。
        self.assertTrue(all(set(item["stops"]).isdisjoint({"水母幕"}) for item in response["items"]))
        # 原计划下一缸水母幕关闭，SH-jelly 被排除并给出缘由。
        rejected_ids = {item["id"]: item for item in response["rejected"]}
        self.assertIn("SH-jelly", rejected_ids)
        self.assertTrue(any("已关闭" in reason for reason in rejected_ids["SH-jelly"]["reasons"]))
        self.assertIn("SH-above", rejected_ids)  # 语言/无障碍不满足原约束
        self.assertIn("SH-quiet", rejected_ids)

        record = state["reroute"]["changes"][0]
        self.assertEqual(record["kind"], "reroute")
        self.assertEqual(record["issue"], state["issue"]["id"])
        self.assertEqual(record["status"], "issued")
        self.assertEqual(record["variant"], "control")
        self.assertTrue(any("关闭" in line for line in response["reasons"]))
        self.assertTrue(any("保留" in line or "排序优先级" in line for line in response["reasons"]))

    def test_reroute_retry_same_ref_does_not_duplicate(self):
        state = canonical_state(remaining_minutes=20, reroute_ref="rr-retry")
        first = state["reroute"]["response"]
        rows = upsert(state["rows"], state["reroute"]["changes"])

        replay = apply("reroute", {**state["reroute_payload"], "reroute_ref": "rr-retry"},
                       rows, state["policy"], {})
        self.assertNotIn("changes", replay)
        self.assertEqual(replay["response"]["status"], "issued")
        self.assertTrue(replay["response"]["replayed"])
        self.assertEqual(replay["response"]["reroute_id"], first["reroute_id"])
        sheets = [row for row in rows if row.get("kind") == "reroute"
                  and row.get("reroute_ref") == "rr-retry"]
        self.assertEqual(len(sheets), 1)

    def test_concurrent_closure_policy_blocks_new_continuation(self):
        state = canonical_state(remaining_minutes=60)
        # 闭馆与改线并发：改线读到的策略里珊瑚缸也已关闭（闭馆先提交）。
        raced_policy = {**state["policy"], "closed_stops": ["水母幕", "珊瑚缸"]}
        result = apply("reroute_route",
                       {"visitor": "CARD-257", "issue_ref": "sheet-257",
                        "reroute_ref": "rr-race", "remaining_minutes": 60},
                       state["rows"], raced_policy, {})
        response = result["response"]
        self.assertEqual(response["status"], "no_route")
        self.assertIsNone(response["continuation"])
        self.assertEqual(response["items"], [])
        self.assertNotIn("changes", result)
        blocked = {item["id"]: item for item in response["rejected"]}
        self.assertTrue(any("珊瑚缸" in reason for reason in blocked["SH-reef"]["reasons"]))
        self.assertTrue(any("水母幕" in reason for reason in blocked["SH-jelly"]["reasons"]))

    def test_tight_remaining_time_keeps_progress(self):
        state = canonical_state(remaining_minutes=10, reroute_ref="rr-tight")
        response = state["reroute"]["response"]
        self.assertEqual(response["status"], "no_route")
        self.assertIsNone(response["continuation"])
        self.assertNotIn("changes", state["reroute"])
        self.assertEqual(response["progress"]["heard_stops"], ["圆窗"])
        self.assertTrue(response["progress"]["progress_preserved"])
        # 原导览单与圆窗到访仍在状态里。
        self.assertIn(state["issue"]["id"], {row["id"] for row in state["rows"]})
        self.assertTrue(any(row.get("kind") == "arrival" and row["stop"] == "圆窗"
                            for row in state["rows"]))
        rejected = {item["id"]: item for item in response["rejected"]}
        self.assertTrue(any("超过剩余 10 分钟" in reason
                            for reason in rejected["SH-reef"]["reasons"]))

    def test_derived_remaining_time_deducts_heard_segment(self):
        state = canonical_state(remaining_minutes=None, reroute_ref="rr-derived")
        response = state["reroute"]["response"]
        # 原单预算 20；圆窗按 SH-jelly 两站均摊估时 ceil(19/2)=10；剩余约 10。
        self.assertEqual(response["remaining_minutes"], 10)
        self.assertEqual(response["status"], "no_route")
        rejected = {item["id"]: item for item in response["rejected"]}
        self.assertTrue(any("14 分钟" in reason for reason in rejected["SH-reef"]["reasons"]))

    def test_closure_invalidates_issued_continuation_and_it_is_not_returned(self):
        state = canonical_state(remaining_minutes=20, reroute_ref="rr-dead")
        rows = upsert(state["rows"], state["reroute"]["changes"])
        reroute_id = state["reroute"]["response"]["reroute_id"]

        closure = apply("set_stop", {"stop": "珊瑚缸", "closed": True},
                       rows, state["policy"], {})
        policy2 = closure["policy"]
        self.assertEqual(policy2["closed_stops"], ["水母幕", "珊瑚缸"])
        invalidations = closure["changes"]
        self.assertEqual([change["id"] for change in invalidations], [reroute_id])
        self.assertEqual(invalidations[0]["status"], "invalidated")
        rows = upsert(rows, invalidations)

        # 同改线单号重试：失效余程不再返回，且不产生新发放。
        replay = apply("reroute_route", state["reroute_payload"], rows, policy2, {})
        response = replay["response"]
        self.assertEqual(response["status"], "invalidated")
        self.assertIsNone(response["continuation"])
        self.assertEqual(response["items"], [])
        self.assertNotIn("changes", replay)
        self.assertEqual(response["invalidated_stops"], ["珊瑚缸"])
        self.assertIn("不再返回", response["reason"])

        # 新单号按当前闭馆状态重算：两缸皆闭 + 语言/无障碍约束 -> 无路可接。
        fresh = apply("reroute_route",
                      {"visitor": "CARD-257", "issue_ref": "sheet-257",
                       "reroute_ref": "rr-new", "remaining_minutes": 20},
                      rows, policy2, {})
        self.assertEqual(fresh["response"]["status"], "no_route")
        self.assertNotIn("changes", fresh)

        # 重新开放珊瑚缸也不会复活已终态失效的余程。
        reopen = apply("set_stop", {"stop": "珊瑚缸", "closed": False}, rows, policy2, {})
        policy3 = reopen["policy"]
        self.assertEqual(policy3["closed_stops"], ["水母幕"])
        self.assertEqual(reopen["changes"], [])
        replay_after_reopen = apply("reroute_route", state["reroute_payload"],
                                    upsert(rows, reopen.get("changes")), policy3, {})
        self.assertEqual(replay_after_reopen["response"]["status"], "invalidated")

    def test_late_arrival_stays_on_original_issue_and_group(self):
        state = canonical_state(remaining_minutes=20, reroute_ref="rr-attrib")
        rows = upsert(state["rows"], state["reroute"]["changes"])
        original_arrival_id = state["arrival"]["id"]
        original_issue_id = state["issue"]["id"]

        # 改线后迟到的圆窗到访（重放）：仍挂原单、仍归原实验组。
        late = apply("complete_stop",
                     {"visitor": "CARD-257", "issue_ref": "sheet-257", "stop": "圆窗"},
                     rows, state["policy"], {})
        self.assertNotIn("changes", late)  # 幂等：不重复登记
        self.assertEqual(late["response"]["id"], original_arrival_id)
        self.assertEqual(late["response"]["issue"], original_issue_id)
        self.assertEqual(late["response"]["variant"], "control")
        self.assertEqual(late["response"]["route"], "SH-jelly")

        # 14:00 切换停实验策略后，迟到记录的归属仍以原发放单快照为准。
        disabled_policy = {**state["policy"], "enabled": False}
        late2 = apply("complete_stop",
                      {"visitor": "CARD-257", "issue_ref": "sheet-257", "stop": "圆窗"},
                      rows, disabled_policy, {})
        self.assertEqual(late2["response"]["variant"], "control")

        # 余程段（珊瑚缸）的到访可挂在余程单上，组别继承原单。
        rr_ref = "rr-attrib"
        cont_arrival = apply("complete_stop",
                             {"visitor": "CARD-257", "issue_ref": rr_ref, "stop": "珊瑚缸"},
                             rows, state["policy"], {})
        self.assertEqual(cont_arrival["response"]["issue"],
                         state["reroute"]["response"]["reroute_id"])
        self.assertEqual(cont_arrival["response"]["variant"], "control")
        self.assertEqual(cont_arrival["response"]["route"], "SH-reef")
        replay_cont = apply("complete_stop",
                            {"visitor": "CARD-257", "issue_ref": rr_ref, "stop": "珊瑚缸"},
                            upsert(rows, cont_arrival["changes"]), state["policy"], {})
        self.assertNotIn("changes", replay_cont)

    def test_prefers_original_remaining_tank_when_still_open(self):
        # CARD-257 散列 63 -> control；zh/60 分钟/无障碍下按 default_rank 首发 SH-reef。
        issue = apply("issue_route",
                      {"visitor": "CARD-257", "language": "zh", "minutes": 60,
                       "step_free": True, "themes": [], "issue_ref": "sheet-zh-reef"},
                      RECORDS, POLICY, {})
        rows = upsert(RECORDS, issue["changes"])
        self.assertEqual(issue["response"]["route"], "SH-reef")
        arrival = apply("complete_stop",
                        {"visitor": "CARD-257", "issue_ref": "sheet-zh-reef", "stop": "圆窗"},
                        rows, POLICY, {})
        rows = upsert(rows, arrival.get("changes"))

        result = apply("reroute_route",
                       {"visitor": "CARD-257", "issue_ref": "sheet-zh-reef",
                        "reroute_ref": "r-keep", "remaining_minutes": 30},
                       rows, POLICY, {})
        response = result["response"]
        self.assertEqual(response["status"], "issued")
        self.assertEqual(response["continuation"]["id"], "SH-reef")
        self.assertEqual(response["continuation"]["stops"], ["珊瑚缸"])
        self.assertEqual(response["continuation"]["preserved_stops"], ["珊瑚缸"])
        self.assertEqual([item["id"] for item in response["items"]][0], "SH-reef")

    def test_same_anchor_continuation_beats_shorter_detour_alternative(self):
        issue = apply("issue_route",
                      {"visitor": "CARD-257", "language": "zh", "minutes": 60,
                       "step_free": True, "themes": [], "issue_ref": "sheet-zh-reef-2"},
                      RECORDS, POLICY, {})
        rows = upsert(RECORDS, issue["changes"])
        arrival = apply("complete_stop",
                        {"visitor": "CARD-257", "issue_ref": "sheet-zh-reef-2", "stop": "圆窗"},
                        rows, POLICY, {})
        rows = upsert(rows, arrival.get("changes"))
        closure = apply("set_stop", {"stop": "珊瑚缸", "closed": True}, rows, POLICY, {})
        policy = closure["policy"]
        rows = upsert(rows, closure.get("changes"))

        result = apply("reroute_route",
                       {"visitor": "CARD-257", "issue_ref": "sheet-zh-reef-2",
                        "reroute_ref": "r-detour", "remaining_minutes": 30},
                       rows, policy, {})
        response = result["response"]
        self.assertEqual(response["status"], "issued")
        # 原下一缸珊瑚缸关闭；与圆窗同锚点的 SH-jelly 续段 [水母幕] 优先于
        # 耗时更短但不含锚点、需要跨区绕行的 SH-quiet [浅池]。
        self.assertEqual(response["continuation"]["id"], "SH-jelly")
        self.assertEqual(response["continuation"]["stops"], ["水母幕"])
        self.assertTrue(response["continuation"]["anchor_shared"])
        self.assertEqual([item["id"] for item in response["items"]], ["SH-jelly", "SH-quiet"])
        rejected = {item["id"]: item for item in response["rejected"]}
        self.assertIn("SH-reef", rejected)
        self.assertTrue(any("珊瑚缸" in reason for reason in rejected["SH-reef"]["reasons"]))

    def test_reroute_validates_identity_and_time(self):
        with self.assertRaises(ValueError):
            apply("reroute_route",
                  {"visitor": "CARD-257", "issue_ref": "missing-sheet", "reroute_ref": "r"},
                  RECORDS, POLICY, {})
        issue = apply("issue_route", {**CANONICAL_QUERY, "issue_ref": "sheet-guard"},
                      RECORDS, POLICY, {})
        rows = upsert(RECORDS, issue["changes"])
        base = {"visitor": "CARD-257", "issue_ref": "sheet-guard"}
        with self.assertRaises(ValueError):
            apply("reroute_route", {**base}, rows, POLICY, {})  # 缺改线单号
        with self.assertRaises(ValueError):
            apply("reroute_route", {**base, "reroute_ref": "r", "remaining_minutes": 0},
                  rows, POLICY, {})
        with self.assertRaises(ValueError):
            apply("reroute_route", {**base, "reroute_ref": "r", "remaining_minutes": "15"},
                  rows, POLICY, {})
        with self.assertRaises(ValueError):
            apply("reroute_route", {**base, "reroute_ref": "r", "remaining_minutes": 181},
                  rows, POLICY, {})


class RerouteServiceTests(CatalogCase):
    def operate(self, actor, command, payload, key, generation):
        body = {"command": command, "payload": payload, "expected_generation": generation}
        output = self.catalog.edit(actor, "operate", body, key)
        return output, output["generation"]

    def head_records(self):
        with self.catalog.store.transaction() as db:
            return [body for _, _, body in rows_at_head(db)]

    def test_viewer_can_reroute_but_cannot_close_stops_and_retry_is_deduped(self):
        generation = self.seed()

        issue_out, generation = self.operate(
            VIEWER, "issue_route",
            {**CANONICAL_QUERY, "issue_ref": "svc-sheet"}, "svc-issue-key", generation)
        self.assertEqual(issue_out["response"]["route"], "SH-jelly")

        _, generation = self.operate(
            VIEWER, "complete_stop",
            {"visitor": "CARD-257", "issue_ref": "svc-sheet", "stop": "圆窗"},
            "svc-arrival-key", generation)

        # 闭馆是馆员操作：viewer 被角色门禁拒绝。
        with self.assertRaises(Forbidden):
            self.operate(VIEWER, "set_stop",
                          {"stop": "水母幕", "closed": True}, "svc-close-denied", generation)

        _, generation = self.operate(
            PUBLISHER, "set_stop", {"stop": "水母幕", "closed": True},
            "svc-close-key", generation)

        rr_payload = {"visitor": "CARD-257", "issue_ref": "svc-sheet",
                      "reroute_ref": "svc-rr-1", "remaining_minutes": 20}
        rr_body = {"command": "reroute_route", "payload": rr_payload,
                   "expected_generation": generation}
        rr_out = self.catalog.edit(VIEWER, "operate", rr_body, "svc-rr-key-1")
        generation = rr_out["generation"]
        self.assertEqual(rr_out["response"]["status"], "issued")
        self.assertEqual(rr_out["response"]["continuation"]["stops"], ["珊瑚缸"])
        rr_doc_id = rr_out["response"]["reroute_id"]
        self.assertIn(rr_doc_id, rr_out["changed"])

        # 同一业务改线单号、换一个幂等键重试：领域层不重复发放。
        retry_out, generation = self.operate(VIEWER, "reroute_route", rr_payload,
                                              "svc-rr-key-2", generation)
        self.assertEqual(retry_out["response"]["status"], "issued")
        self.assertTrue(retry_out["response"]["replayed"])
        self.assertEqual(retry_out["changed"], [])

        # 同一幂等键 + 完全相同的请求体重放：传输层读回原结果。
        same_key_out = self.catalog.edit(VIEWER, "operate", rr_body, "svc-rr-key-1")
        self.assertEqual(same_key_out, rr_out)

        # 馆员关闭珊瑚缸 -> 余程失效；viewer 同单号重试只得到失效结果。
        _, generation = self.operate(PUBLISHER, "set_stop",
                                     {"stop": "珊瑚缸", "closed": True},
                                     "svc-close-reef-key", generation)
        dead_out, generation = self.operate(VIEWER, "reroute_route", rr_payload,
                                             "svc-rr-key-3", generation)
        self.assertEqual(dead_out["response"]["status"], "invalidated")
        self.assertEqual(dead_out["changed"], [])

        reroute_docs = [row for row in self.head_records() if row.get("kind") == "reroute"]
        self.assertEqual(len(reroute_docs), 1)
        self.assertEqual(reroute_docs[0]["reroute_ref"], "svc-rr-1")
        self.assertEqual(reroute_docs[0]["status"], "invalidated")
        # 原单与到访仍在，且实验组归属不变。
        issues = [row for row in self.head_records() if row.get("kind") == "issue"]
        self.assertEqual(len(issues), 1)
        self.assertEqual(issues[0]["variant"], "control")
        arrivals = [row for row in self.head_records() if row.get("kind") == "arrival"]
        self.assertTrue(any(a["stop"] == "圆窗" and a["variant"] == "control" for a in arrivals))

    def test_concurrent_closure_and_reroute_keep_new_plan_clean(self):
        generation = self.seed()
        _, generation = self.operate(PUBLISHER, "issue_route",
                                     {**CANONICAL_QUERY, "issue_ref": "race-sheet"},
                                     "race-issue", generation)
        _, generation = self.operate(PUBLISHER, "complete_stop",
                                     {"visitor": "CARD-257", "issue_ref": "race-sheet",
                                      "stop": "圆窗"}, "race-arrival", generation)
        _, generation = self.operate(PUBLISHER, "set_stop",
                                     {"stop": "水母幕", "closed": True},
                                     "race-close-jelly", generation)
        base_generation = generation

        barrier = threading.Barrier(2)
        rr_payload = {"visitor": "CARD-257", "issue_ref": "race-sheet",
                      "reroute_ref": "race-rr", "remaining_minutes": 20}

        def close_reef():
            barrier.wait(timeout=5)
            try:
                out, gen = self.operate(PUBLISHER, "set_stop",
                                        {"stop": "珊瑚缸", "closed": True},
                                        "race-close-reef", base_generation)
                return ("ok", out["generation"])
            except Conflict as error:
                return ("conflict", str(error))

        def reroute():
            barrier.wait(timeout=5)
            try:
                out, gen = self.operate(PUBLISHER, "reroute_route", rr_payload,
                                        "race-rr-key", base_generation)
                return ("ok", out["response"]["status"])
            except Conflict as error:
                return ("conflict", str(error))

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda fn: fn(), [close_reef, reroute]))
        statuses = [outcome[0] for outcome in outcomes]
        self.assertIn("ok", statuses)
        self.assertIn("conflict", statuses)  # CAS 保证只有一个写竞争胜出

        records = self.head_records()
        with self.catalog.store.transaction() as db:
            from app.policies import get
            from app.releases import active
            policy = get(db, active(db)["revision"])
        closed = set(policy["closed_stops"])
        for doc in records:
            if doc.get("kind") == "reroute" and doc.get("status") == "issued":
                self.assertTrue(set(doc["stops"]).isdisjoint(closed))
        race_sheets = [doc for doc in records if doc.get("kind") == "reroute"
                       and doc.get("reroute_ref") == "race-rr"]
        self.assertLessEqual(len(race_sheets), 1)

        # 输家按新版本重试：若闭馆先提交，新余程必须绕开珊瑚缸（此处无路可接则保留进度）。
        current = self.catalog.status()["generation"]
        retry_out, _ = self.operate(PUBLISHER, "reroute_route",
                                     {**rr_payload, "reroute_ref": "race-rr-retry"},
                                     "race-rr-retry-key", current)
        self.assertIn(retry_out["response"]["status"], {"issued", "no_route"})
        if retry_out["response"]["status"] == "issued":
            self.assertTrue(set(retry_out["response"]["stops"]).isdisjoint(closed))


class RerouteCliTests(CatalogCase):
    def run_cli(self, *args, input_json=None):
        return subprocess.run([sys.executable, "-m", "app", "--db", str(self.database), *args],
                             input=json.dumps(input_json) if input_json is not None else None,
                             capture_output=True, text=True, timeout=15, cwd="/workspace")

    def operate_cli(self, command, payload, key, generation):
        body = {"command": command, "payload": payload, "expected_generation": generation}
        path = self.database.parent / f"op-{key}.json"
        path.write_text(json.dumps(body), encoding="utf-8")
        result = self.run_cli("operate", str(path), "--key", key)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_cli_canonical_reroute_sequence(self):
        seeded = self.run_cli("seed")
        self.assertEqual(seeded.returncode, 0, seeded.stderr)
        generation = json.loads(seeded.stdout)["generation"]

        out = self.operate_cli("issue_route", {**CANONICAL_QUERY, "issue_ref": "cli-sheet"},
                               "cli-issue", generation)
        generation = out["generation"]
        self.assertEqual(out["response"]["route"], "SH-jelly")

        out = self.operate_cli("complete_stop",
                               {"visitor": "CARD-257", "issue_ref": "cli-sheet", "stop": "圆窗"},
                               "cli-arrival", generation)
        generation = out["generation"]

        out = self.operate_cli("set_stop", {"stop": "水母幕", "closed": True},
                               "cli-close", generation)
        generation = out["generation"]

        out = self.operate_cli("reroute_route",
                              {"visitor": "CARD-257", "issue_ref": "cli-sheet",
                               "reroute_ref": "cli-rr", "remaining_minutes": 20},
                              "cli-reroute", generation)
        self.assertEqual(out["response"]["status"], "issued")
        self.assertEqual(out["response"]["continuation"]["stops"], ["珊瑚缸"])

        # 重试（新 --key、同改线单号）不重复发放。
        retry = self.operate_cli("reroute_route",
                                 {"visitor": "CARD-257", "issue_ref": "cli-sheet",
                                  "reroute_ref": "cli-rr", "remaining_minutes": 20},
                                 "cli-reroute-retry", out["generation"])
        self.assertTrue(retry["response"]["replayed"])
        self.assertEqual(retry["changed"], [])


class RerouteHttpTests(CatalogCase):
    VIEW_TOKEN = "reroute-fixture-viewer-token-0001"
    PUBLISH_TOKEN = "reroute-fixture-publisher-token-0002"

    def setUp(self):
        super().setUp()
        tokens = {self.VIEW_TOKEN: VIEWER, self.PUBLISH_TOKEN: PUBLISHER}
        self.server = create_server(("127.0.0.1", 0), self.catalog, tokens)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02},
                             daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.generation = self.seed()

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, body, token, key=None):
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        if key:
            headers["Idempotency-Key"] = key
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request("POST", "/v1/operate", json.dumps(body), headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def operate(self, command, payload, generation, token, key):
        status, body = self.request(
            {"command": command, "payload": payload, "expected_generation": generation},
            token, key)
        self.assertEqual(status, 200, body)
        return body, body["generation"]

    def test_http_reroute_sequence_authz_and_key_replay(self):
        generation = self.generation
        out, generation = self.operate(
            "issue_route", {**CANONICAL_QUERY, "issue_ref": "http-sheet"},
            generation, self.VIEW_TOKEN, "http-issue-key")
        self.assertEqual(out["response"]["route"], "SH-jelly")

        _, generation = self.operate(
            "complete_stop", {"visitor": "CARD-257", "issue_ref": "http-sheet", "stop": "圆窗"},
            generation, self.VIEW_TOKEN, "http-arrival-key")

        # viewer 不能登记闭馆。
        status, body = self.request(
            {"command": "set_stop",
             "payload": {"stop": "水母幕", "closed": True},
             "expected_generation": generation},
            self.VIEW_TOKEN, "http-close-denied-key")
        self.assertEqual(status, 403)
        self.assertIn("error", body)

        _, generation = self.operate(
            "set_stop", {"stop": "水母幕", "closed": True},
            generation, self.PUBLISH_TOKEN, "http-close-key")

        rr_payload = {"visitor": "CARD-257", "issue_ref": "http-sheet",
                      "reroute_ref": "http-rr", "remaining_minutes": 20}
        rr_body = {"command": "reroute_route", "payload": rr_payload,
                   "expected_generation": generation}
        status, out = self.request(rr_body, self.VIEW_TOKEN, "http-rr-key")
        self.assertEqual(status, 200, out)
        self.assertEqual(out["response"]["status"], "issued")
        self.assertEqual(out["response"]["continuation"]["stops"], ["珊瑚缸"])
        generation = out["generation"]

        # 同一 Idempotency-Key + 同体重放：读回原结果，不重复发放。
        status, replay = self.request(rr_body, self.VIEW_TOKEN, "http-rr-key")
        self.assertEqual(status, 200)
        self.assertEqual(replay, out)

        # 同业务单号、新键重试：领域幂等，changed 为空。
        retry_body, _ = self.operate("reroute_route", rr_payload, generation,
                                     self.VIEW_TOKEN, "http-rr-retry-key")
        self.assertTrue(retry_body["response"]["replayed"])
        self.assertEqual(retry_body["changed"], [])


if __name__ == "__main__":
    unittest.main()
