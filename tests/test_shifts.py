"""Shift ledgers, retry-proof counts and privacy-preserving settlement reports."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest

from service.application import Application
from service.domain import shifts, workflow
from service.errors import ServiceError


RECEIPTS = ["receipt-a", "receipt-b", "receipt-c", "receipt-d"]


class ShiftCase(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "shifts.sqlite3"
        self.app = Application(self.db, workflow.configure, workflow.ACTIONS)
        self.call("open-evidence-shelf", {"shelf": "reading-room", "clock": 10})
        for actor in ("clerk-one", "clerk-two"):
            self.call("register-audience", {
                "shelf": "reading-room", "actor": actor, "expected_epoch": 0, "expires": 800,
                "role": "editor", "channels": ["production-desk"], "scopes": ["published"]})

    def call(self, action, data):
        return self.app.dispatch(action, data)[0]

    def expect(self, action, data, status, code):
        with self.assertRaises(ServiceError) as caught:
            self.call(action, data)
        self.assertEqual((caught.exception.status, caught.exception.code), (status, code))

    def open(self, receipts=RECEIPTS, shift="shift-one"):
        return self.call("open-receipt-shift", {"shift": shift, "receipts": list(receipts)})

    def close(self, shift="shift-one"):
        return self.call("close-receipt-shift", {"shift": shift})

    def issue(self, receipt):
        return self.call("issue-receipt", {"receipt": receipt})

    def book(self, shift="shift-one"):
        return self.call("read-operation-book", {"shift": shift})

    def statement(self, statement, party, circled, cycle=1):
        return self.call("file-settlement-statement", {
            "shift": "shift-one", "cycle": cycle, "statement": statement,
            "party": party, "circled": circled})

    def publish(self, cycle=1):
        return self.call("publish-shift-report", {"shift": "shift-one", "cycle": cycle})


class LedgerTests(ShiftCase):
    def test_retries_count_one_copy_and_stay_visible_in_the_book(self):
        self.open()
        for _ in range(3):
            self.issue("receipt-a")
        result = self.issue("receipt-a")
        self.assertTrue(result["replayed"])
        book = self.book()
        self.assertEqual(book["issued_count"], 1)
        entry = next(row for row in book["ledger"] if row["receipt"] == "receipt-a")
        self.assertEqual(entry["attempts"], 4)
        self.assertTrue(entry["issued"])

    def test_each_receipt_belongs_to_one_shift_only(self):
        self.open()
        self.expect("open-receipt-shift",
                    {"shift": "shift-two", "receipts": ["receipt-a", "receipt-z"]},
                    409, "receipt_assigned")
        self.assertEqual(self.book()["receipt_count"], 4)

    def test_reopening_the_same_shift_replays_and_conflicts(self):
        self.open()
        self.assertTrue(self.open()["replayed"])
        self.expect("open-receipt-shift", {"shift": "shift-one", "receipts": ["receipt-a"]},
                    409, "shift_conflict")

    def test_closing_stops_new_issuance_but_not_retries(self):
        self.open()
        self.issue("receipt-a")
        self.close()
        self.assertTrue(self.issue("receipt-a")["replayed"])
        self.expect("issue-receipt", {"receipt": "receipt-b"}, 409, "shift_closed")

    def test_withdrawal_after_issue_is_counted_and_before_issue_is_not(self):
        self.open()
        self.issue("receipt-a")
        self.assertTrue(self.call("withdraw-receipt", {"receipt": "receipt-a"})["counted"])
        self.assertFalse(self.call("withdraw-receipt", {"receipt": "receipt-b"})["counted"])
        self.assertEqual(self.book()["issued_count"], 1)
        # A fresh issue after withdrawal is a new copy, so it counts and does not double.
        self.assertFalse(self.issue("receipt-b")["replayed"])
        self.assertTrue(self.issue("receipt-b")["replayed"])
        self.assertEqual(self.book()["issued_count"], 2)

    def test_correction_before_issue_stops_it_and_after_issue_keeps_it_counted(self):
        self.open()
        self.issue("receipt-a")
        self.call("correct-receipt", {"receipt": "receipt-a", "correction": "fix-one"})
        self.call("correct-receipt", {"receipt": "receipt-b", "correction": "fix-two"})
        self.expect("issue-receipt", {"receipt": "receipt-b"}, 409, "receipt_corrected")
        book = self.book()
        self.assertEqual(book["issued_count"], 1)
        self.assertTrue(next(row for row in book["ledger"] if row["receipt"] == "receipt-a")["issued"])

    def test_internal_book_is_not_part_of_the_published_report(self):
        self.open()
        self.issue("receipt-a")
        self.close()
        self.statement("slip-one", "printer", ["receipt-a", "receipt-b"])
        published = self.publish()
        text = json.dumps(published)
        self.assertNotIn("ledger", published)
        self.assertNotIn("issued_at", text)
        self.assertNotIn("attempts", text)

    def test_operations_are_audited(self):
        self.open()
        self.issue("receipt-a")
        actions = [event["action"] for event in self.app.recent_actions(5)]
        self.assertIn("open-receipt-shift", actions)
        self.assertIn("issue-receipt", actions)


class ReportTests(ShiftCase):
    def test_report_is_refused_while_the_shift_is_open(self):
        self.open()
        self.expect("publish-shift-report", {"shift": "shift-one", "cycle": 1}, 409, "shift_open")
        self.close()
        self.expect("publish-shift-report", {"shift": "shift-one", "cycle": 1}, 422, "no_statements")

    def test_statement_cannot_circle_another_shifts_receipt(self):
        self.open()
        self.close()
        self.expect("file-settlement-statement", {
            "shift": "shift-one", "cycle": 1, "statement": "slip-x",
            "party": "printer", "circled": ["receipt-a", "elsewhere"]}, 422, "receipt_unknown")

    def test_same_receipt_may_appear_on_several_statements(self):
        self.open()
        self.close()
        self.statement("slip-one", "printer", ["receipt-a", "receipt-b"])
        self.statement("slip-two", "publisher", ["receipt-a", "receipt-c"])
        report = self.publish()
        circles = {item["statement"]: item["circled"] for item in report["statements"]}
        self.assertEqual(circles["slip-one"], ["receipt-a", "receipt-b"])
        self.assertEqual(circles["slip-two"], ["receipt-a", "receipt-c"])

    def test_published_cycle_is_immutable_and_readable_by_cycle(self):
        self.open()
        self.close()
        self.statement("slip-one", "printer", ["receipt-a", "receipt-b"])
        first = self.publish()
        again = self.call("publish-shift-report", {"shift": "shift-one", "cycle": 1})
        self.assertTrue(again["replayed"])
        self.assertEqual(again["statements"], first["statements"])
        # Filing after publication conflicts; the numbers already published stand.
        self.expect("file-settlement-statement", {
            "shift": "shift-one", "cycle": 1, "statement": "slip-late",
            "party": "publisher", "circled": ["receipt-c"]}, 409, "cycle_published")

    def test_reading_needs_a_current_profile_and_old_numbers_survive_revocation(self):
        self.open()
        self.close()
        self.statement("slip-one", "printer", ["receipt-a", "receipt-b"])
        self.publish()
        read = {"shift": "shift-one", "cycle": 1, "actor": "clerk-one", "channel": "production-desk"}
        self.assertEqual(self.call("read-shift-report", read)["statements"][0]["circled"],
                         ["receipt-a", "receipt-b"])
        self.call("revoke-audience", {"shelf": "reading-room", "actor": "clerk-one", "expected_epoch": 1})
        self.expect("read-shift-report", read, 403, "profile_unavailable")
        self.expect("read-shift-report", read | {"actor": "clerk-two", "channel": "other"}, 403, "channel_denied")

    def test_unknown_cycle_is_not_found(self):
        self.open()
        self.close()
        self.statement("slip-one", "printer", ["receipt-a"])
        self.publish()
        self.expect("read-shift-report", {
            "shift": "shift-one", "cycle": 9, "actor": "clerk-one", "channel": "production-desk"},
            404, "report_unknown")


class PrivacyTests(ShiftCase):
    def _both_possible(self, reports, receipts, issued):
        """Every receipt must admit an issued and an unissued ledger explaining all numbers."""
        admitted = None
        for report in reports:
            for item in report["statements"]:
                if not item["settled"]:
                    continue
                members = set(item["circled"])
                count = item["issued_count"]
                allowed = {mask for mask in range(1 << len(receipts))
                           if sum(mask >> index & 1 for index, receipt in enumerate(receipts)
                                  if receipt in members) == count}
                admitted = allowed if admitted is None else admitted & allowed
        if admitted is None:
            return True
        for index in range(len(receipts)):
            values = {(mask >> index) & 1 for mask in admitted}
            if values != {0, 1}:
                return False
        return True

    def test_published_counts_never_reveal_an_individual_receipt(self):
        for issued_set in ({"receipt-a", "receipt-d"}, {"receipt-b", "receipt-c"}, {"receipt-a"}):
            with self.subTest(issued=issued_set):
                temporary = TemporaryDirectory()
                self.addCleanup(temporary.cleanup)
                app = Application(Path(temporary.name) / "case.sqlite3",
                                  workflow.configure, workflow.ACTIONS)
                call = lambda action, data: app.dispatch(action, data)[0]
                call("open-evidence-shelf", {"shelf": "reading-room", "clock": 10})
                call("register-audience", {"shelf": "reading-room", "actor": "clerk-one",
                                           "expected_epoch": 0, "expires": 800, "role": "editor",
                                           "channels": ["production-desk"], "scopes": ["published"]})
                call("open-receipt-shift", {"shift": "shift-one", "receipts": RECEIPTS})
                for receipt in issued_set:
                    call("issue-receipt", {"receipt": receipt})
                call("close-receipt-shift", {"shift": "shift-one"})
                statements = [
                    ("slip-one", "printer", ["receipt-a", "receipt-b"]),
                    ("slip-two", "publisher", ["receipt-c", "receipt-d"]),
                    ("slip-three", "printer", ["receipt-a", "receipt-c"]),
                    ("slip-four", "publisher", ["receipt-b", "receipt-d"]),
                ]
                for name, owner, circled in statements:
                    call("file-settlement-statement", {
                        "shift": "shift-one", "cycle": 1, "statement": name,
                        "party": owner, "circled": circled})
                report = call("publish-shift-report", {"shift": "shift-one", "cycle": 1})
                self.assertTrue(any(item["settled"] for item in report["statements"]))
                self.assertTrue(self._both_possible([report], RECEIPTS, issued_set))

    def test_monthly_publications_stay_private_together(self):
        self.open()
        for receipt in ("receipt-a", "receipt-c"):
            self.issue(receipt)
        self.close()
        reports = []
        for cycle, statements in (
            (1, [("s1", "printer", ["receipt-a", "receipt-b"]),
                 ("s2", "publisher", ["receipt-c", "receipt-d"])]),
            (2, [("s3", "printer", ["receipt-a", "receipt-c"]),
                 ("s4", "publisher", ["receipt-b", "receipt-d"])]),
        ):
            for name, owner, circled in statements:
                self.statement(name, owner, circled, cycle=cycle)
            reports.append(self.publish(cycle=cycle))
        self.assertTrue(self._both_possible(reports, RECEIPTS, {"receipt-a", "receipt-c"}))

    def test_an_unsettled_statement_has_no_count(self):
        self.open()
        self.close()
        self.statement("slip-one", "printer", ["receipt-a"])
        report = self.publish()
        self.assertIsNone(report["statements"][0]["issued_count"])
        self.assertFalse(report["statements"][0]["settled"])


class QuotaTests(ShiftCase):
    def _statements(self):
        self.statement("slip-one", "printer", ["receipt-a", "receipt-b"])
        self.statement("slip-two", "printer", ["receipt-c", "receipt-d"])
        self.statement("slip-three", "publisher", ["receipt-a", "receipt-c"])
        self.statement("slip-four", "publisher", ["receipt-b", "receipt-d"])

    def _settled(self, report, party):
        return sum(1 for item in report["statements"] if item["settled"] and item["party"] == party)

    def test_both_minimums_are_honoured_when_confidentiality_allows(self):
        self.open()
        for receipt in ("receipt-a", "receipt-d"):
            self.issue(receipt)
        self.close()
        self._statements()
        self.call("declare-settlement-quota", {"shift": "shift-one", "cycle": 1,
                                              "party": "printer", "minimum": 1})
        self.call("declare-settlement-quota", {"shift": "shift-one", "cycle": 1,
                                              "party": "publisher", "minimum": 1})
        report = self.publish()
        self.assertGreaterEqual(self._settled(report, "printer"), 1)
        self.assertGreaterEqual(self._settled(report, "publisher"), 1)

    def test_one_party_cannot_be_cut_below_its_minimum_while_the_other_gains(self):
        self.open()
        for receipt in ("receipt-a", "receipt-d"):
            self.issue(receipt)
        self.close()
        self._statements()
        self.call("declare-settlement-quota", {"shift": "shift-one", "cycle": 1,
                                              "party": "printer", "minimum": 1})
        self.call("declare-settlement-quota", {"shift": "shift-one", "cycle": 1,
                                              "party": "publisher", "minimum": 1})
        report = self.publish()
        # Every statement can be settled together here while keeping all receipts ambiguous.
        self.assertEqual(self._settled(report, "printer"), 2)
        self.assertEqual(self._settled(report, "publisher"), 2)

    def test_unreachable_minimum_is_reported_without_overclaiming(self):
        self.open()
        for receipt in ("receipt-a", "receipt-d"):
            self.issue(receipt)
        self.close()
        # Single-receipt statements pin those receipts, so no printer statement can
        # settle privately; the report states the shortfall instead of overclaiming.
        self.statement("slip-one", "printer", ["receipt-a"])
        self.statement("slip-two", "printer", ["receipt-b"])
        self.statement("slip-three", "publisher", ["receipt-c", "receipt-d"])
        self.call("declare-settlement-quota", {"shift": "shift-one", "cycle": 1,
                                              "party": "printer", "minimum": 2})
        report = self.publish()
        self.assertEqual(report["printer_unsettled"], 2)
        self.assertEqual(self._settled(report, "printer"), 0)
        self.assertEqual(report["publisher_unsettled"], 0)
        self.assertEqual(self._settled(report, "publisher"), 1)

    def test_wide_obvious_sets_are_settled_as_far_as_privacy_allows(self):
        self.open()
        for receipt in ("receipt-a", "receipt-d"):
            self.issue(receipt)
        self.close()
        self._statements()
        report = self.publish()
        # Four intersecting pairs keep every receipt ambiguous, so all four settle.
        self.assertEqual(self._settled(report, "printer"), 2)
        self.assertEqual(self._settled(report, "publisher"), 2)


class ConcurrencyTests(ShiftCase):
    def test_two_desks_read_the_old_report_while_a_new_one_publishes(self):
        self.open()
        for receipt in ("receipt-a", "receipt-c"):
            self.issue(receipt)
        self.close()
        for name, owner, circled in (("s1", "printer", ["receipt-a", "receipt-b"]),
                                     ("s2", "publisher", ["receipt-c", "receipt-d"]),
                                     ("s3", "printer", ["receipt-a", "receipt-c"])):
            self.statement(name, owner, circled, cycle=1)
        first = self.publish(cycle=1)
        for name, owner, circled in (("t1", "printer", ["receipt-b", "receipt-d"]),
                                     ("t2", "publisher", ["receipt-a", "receipt-b"]),
                                     ("t3", "publisher", ["receipt-c", "receipt-d"])):
            self.statement(name, owner, circled, cycle=2)
        first_without_replayed = {key: value for key, value in first.items() if key != "replayed"}
        latencies, failures = [], []

        def reader(actor):
            for _ in range(24):
                started = time.perf_counter()
                try:
                    result = self.call("read-shift-report", {
                        "shift": "shift-one", "cycle": 1, "actor": actor,
                        "channel": "production-desk"})
                    if result != first_without_replayed:
                        failures.append((actor, "mismatch"))
                except Exception as exc:  # pragma: no cover - reported below
                    failures.append((actor, repr(exc)))
                latencies.append((time.perf_counter() - started) * 1000)

        workers = [Thread(target=reader, args=(actor,)) for actor in ("clerk-one", "clerk-two")]
        for worker in workers:
            worker.start()
        self.publish(cycle=2)
        for worker in workers:
            worker.join()
        self.assertEqual(failures, [])
        self.assertEqual(len(latencies), 48)
        latencies.sort()
        p95 = latencies[int(len(latencies) * 0.95) - 1]
        self.assertLessEqual(p95, 85, f"p95 lookup took {p95:.1f} ms")


class DeskIntegrationTests(ShiftCase):
    """The evidence-copy workflow writes into the same shift ledger."""

    def _seed_copy(self):
        app = self.app
        app.dispatch("open-evidence-shelf", {"shelf": "reading-room", "clock": 10})
        from service.domain import workflow as wf
        from tests.test_cycle import EvidenceCase
        # Reuse the documented demo flow to obtain issuable evidence.
        from service.scenario import load_steps, play
        from tests import FIXTURE_DIRECTORY
        play(app, load_steps(FIXTURE_DIRECTORY / "demo.json")[:5])

    def test_issue_copy_retries_count_once_in_the_shift(self):
        self._seed_copy()
        request = {"file": "counter-question-12", "actor": "lead-reader"}
        self.call("open-paper-proof-question", {
            "file": "counter-question-12", "shelf": "reading-room", "actor": "lead-reader",
            "channel": "production-desk", "query": {
                "words": "重测 克重 厚度", "press": "maple-print", "title": "canal-journal",
                "issue": "issue-31", "lot": "linen-420", "requested_grade": "production-proof"}})
        self.call("prepare-evidence-copy", request | {"copy": "receipt-12", "turn": 1})
        self.open(["receipt-12", "receipt-13"])
        for _ in range(3):
            self.call("issue-evidence-copy", request | {"copy": "receipt-12"})
        book = self.book()
        self.assertEqual(book["issued_count"], 1)
        entry = next(row for row in book["ledger"] if row["receipt"] == "receipt-12")
        self.assertTrue(entry["issued"])

    def test_issue_copy_after_close_is_stopped_unless_it_already_left(self):
        self._seed_copy()
        request = {"file": "counter-question-12", "actor": "lead-reader"}
        self.call("open-paper-proof-question", {
            "file": "counter-question-12", "shelf": "reading-room", "actor": "lead-reader",
            "channel": "production-desk", "query": {
                "words": "重测 克重 厚度", "press": "maple-print", "title": "canal-journal",
                "issue": "issue-31", "lot": "linen-420", "requested_grade": "production-proof"}})
        for copy in ("receipt-12", "receipt-13"):
            self.call("prepare-evidence-copy", request | {"copy": copy, "turn": 1})
        self.open(["receipt-12", "receipt-13"])
        self.call("issue-evidence-copy", request | {"copy": "receipt-12"})
        self.close()
        # Retrying the issued copy still returns its receipt; a new copy is refused.
        self.assertEqual(self.call("issue-evidence-copy", request | {"copy": "receipt-12"})["status"], "issued")
        self.expect("issue-evidence-copy", request | {"copy": "receipt-13"}, 409, "shift_closed")
        self.assertEqual(self.book()["issued_count"], 1)
