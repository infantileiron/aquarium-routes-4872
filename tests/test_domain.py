import unittest

from app.domain.contracts import DEMOS, OTHER_POLICY, POLICY, RECORDS
from app.domain.engine import bucket, evaluate
from app.domain.workflow import apply


class AudioRoutes(unittest.TestCase):
    def test_fixture_expectations(self):
        for query, expected in DEMOS:
            items = evaluate(query, RECORDS, POLICY, {})["items"]
            self.assertEqual(items[0]["id"] if items else None, expected)

    def test_constraints_precede_experiment(self):
        out = evaluate({"visitor": "v", "step_free": True, "themes": ["shoal"]}, RECORDS,
                       {**POLICY, "treatment_percent": 100}, {})
        self.assertNotIn("SH-above", [row["id"] for row in out["items"]])

    def test_kill_and_closed_routes(self):
        out = evaluate({"visitor": "v", "language": "en"}, RECORDS, OTHER_POLICY, {})
        self.assertIsNone(out["variant"])
        self.assertEqual(out["fallback_reason"], "experiment_disabled")
        self.assertEqual([row["id"] for row in out["items"]], ["SH-jelly"])

    def test_exclusivity_uses_stored_assignment(self):
        out = evaluate({"visitor": "v"}, RECORDS + [
            {"id": "p", "kind": "program", "visitor": "v", "experiment": "door-rate", "variant": "control"}
        ], POLICY, {})
        self.assertEqual(out["fallback_reason"], "mutual_exclusion")

    def test_bucketing_stable_and_populated(self):
        assignments = [bucket(f"v{n}", POLICY) for n in range(100)]
        self.assertEqual(assignments, [bucket(f"v{n}", POLICY) for n in range(100)])
        self.assertGreater(len(set(assignments)), 45)

    def test_one_issue_and_actual_visit(self):
        supplied = {"visitor": "v", "issue_ref": "counter-13"}
        issue = apply("issue_route", supplied, RECORDS, POLICY, {})
        rows = RECORDS + issue["changes"]
        self.assertEqual(apply("issue_route", supplied, rows, OTHER_POLICY, {})["response"], issue["response"])
        stop = issue["response"]["stops"][0]
        arrival = apply("complete_stop", {**supplied, "stop": stop}, rows, POLICY, {})
        replay = apply("complete_stop", {**supplied, "stop": stop}, rows + arrival["changes"], POLICY, {})
        self.assertNotIn("changes", replay)
        with self.assertRaises(ValueError):
            apply("complete_stop", {**supplied, "stop": "不存在"}, rows, POLICY, {})

    def test_closure_checks_route_inventory(self):
        result = apply("set_stop", {"stop": "珊瑚缸", "closed": True}, RECORDS, POLICY, {})
        self.assertEqual(result["policy"]["closed_stops"], ["珊瑚缸"])
        with self.assertRaises(ValueError):
            apply("set_stop", {"stop": "虚构缸", "closed": True}, RECORDS, POLICY, {})
