"""Validate concrete source-backed decisions and case-specific degradation."""
from service.domain import decisions
from tests.test_cycle import EvidenceCase


class SharedDecisionTests(EvidenceCase):
    def test_validation_rejects_bad_fixture_document(self):
        with self.assertRaises(ValueError):
            decisions.validate(self.sample["initial"]["rows"][-1]["record"])

    def test_foreign_question_fields_are_rejected(self):
        with self.assertRaises(ValueError):
            decisions.query(self.sample["request"]["query"] | {"secret": "not-a-question"})

    def test_issued_quotes_are_exact_indexed_text(self):
        self.seed()
        result = self.find()
        originals = {entry["document"]: entry["record"] for entry in self.sample["initial"]["rows"]}
        self.assertEqual(result["decision"], self.sample["first"])
        self.assertTrue(result["citations"])
        for citation in result["citations"]:
            with self.subTest(document=citation["document"]):
                self.assertEqual(citation["quotation"], originals[citation["document"]]["quotation"])
                self.assertEqual(len(citation["reference"]), 64)
                self.assertEqual(citation["edition"], "morning-edition")

    def test_business_constraints_cannot_be_replaced_with_keywords(self):
        self.seed()
        value = self.find(words="unrelated lexical wording")
        self.assertEqual(value["decision"], self.sample["first"])
        self.action("stage", self.sample["revised"])
        self.publish(self.sample["revised"])
        current = self.find(words="unrelated lexical wording")
        self.assertEqual(current["decision"], self.sample["second"])

    def test_first_query_and_follow_up_differ_after_refinement(self):
        self.seed()
        request = self.sample["request"]
        result = self.call("compare-evidence-questions", request | {"against": request["query"] | self.sample["changes"]})
        self.assertNotEqual(result["first"], result["second"])


class PaperEquivalenceTests(EvidenceCase):
    def test_latest_retest_does_not_reuse_older_approval(self):
        self.seed()
        existing = self.sample["initial"]["rows"][1]["record"]["details"]
        self.amend("latest-retest", {"details": existing | {"retest": 4}}, source_index=1)
        answer = self.find()["decision"]
        self.assertEqual(answer["retest"], 4)
        self.assertEqual(answer["diagnostic"]["failed"], ["signoff_grade"])

    def test_repeated_pair_does_not_inflate_unique_sample_count(self):
        self.seed()
        entry = self.sample["initial"]["rows"][1]
        details = entry["record"]["details"]
        pairs = [details["pairs"][0], details["pairs"][0], details["pairs"][1]]
        changed = entry | {"record": entry["record"] | {"details": details | {"pairs": pairs}}}
        self.patch("repeated-sample", [changed])
        report = self.find()["decision"]["diagnostic"]
        self.assertEqual(report["observed"]["pairs"], 2)
        self.assertEqual(report["failed"], ["sample_count", "duplicate_pair"])

    def test_contract_grade_cannot_be_downgraded_by_request(self):
        self.seed()
        answer = self.find(requested_grade="reader-proof")["decision"]
        self.assertEqual(answer["grade"], "production-proof")
        self.assertEqual(self.find(requested_grade="final-print")["decision"]["diagnostic"]["failed"], ["signoff_grade"])

    def test_unrelated_paper_lot_does_not_fill_retest(self):
        self.seed()
        self.assertEqual(self.find(lot="linen-421")["decision"]["state"], "evidence_unavailable")
