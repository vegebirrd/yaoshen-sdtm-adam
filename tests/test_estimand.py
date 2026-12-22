"""Offline estimand review with synthetic documents and an in-process model double."""
import base64
import http.client
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

from poc.ai_traceability import AITraceabilityManager
from poc.estimand import review_estimands
from poc.llm import ModelServiceError
from poc.sdtm_review import _rule_candidates
from poc.server import Handler, ThreadingHTTPServer


def document(text, name="plan.txt", role="screened_rules"):
    return {"filename": name, "text": text, "role": role, "kind": name.split(".")[-1]}


LOCAL = {"no_clinical_data_attested": True}
MODEL = dict(LOCAL, use_model=True, model_use_confirmed=True, model_source_indices=[0])


class EstimandTests(unittest.TestCase):
    @patch("poc.estimand.review_with_model")
    def test_all_attributes_local_only(self, model):
        source = document(
            "治疗条件：试验药每日一次，安慰剂作对照。\n"
            "目标人群：所有符合条件的已随机化受试者。\n"
            "主要终点为第 12 周评分变化量。\n"
            "伴发事件：救援治疗后仍收集疗效评分。\n"
            "人群层面的汇总方式为组间均值差。\n"
            "敏感性分析改用符合方案分析集。"
        )
        rows = review_estimands([source], LOCAL)["candidates"]
        self.assertEqual({r["attribute"] for r in rows if r["kind"] == "primary"},
                         {"population", "treatment", "summary", "endpoint", "intercurrent"})
        variant = next(r for r in rows if r["kind"] == "sensitivity")
        self.assertEqual(variant["attribute"], "population")
        self.assertEqual(variant["location"], "提取文本第 6 行")
        self.assertEqual(variant["source_type"], "local")
        model.assert_not_called()

    def test_pdf_bullets_anchored_to_existing_rule_ids(self):
        doc = document(
            "[PDF 第 4 页]\nThe primary analysis set for example A is FAS.\n"
            "The primary endpoint is the difference at day 56.\n"
            "[PDF 第 5 页]\n3.2. Sensitivity analysis for primary endpoint\n"
            "• Response assessed on the efficacy evaluable set . Assessments will follow\n"
            "the same decision rule.\n"
            "3.3. Secondary endpoints\n", "other.pdf")
        rules = _rule_candidates([doc])
        rows = review_estimands([doc], LOCAL)["candidates"]
        primary = next(r for r in rows if r["kind"] == "primary" and r["attribute"] == "population")
        self.assertEqual(primary["rule_id"], rules[0]["id"])
        self.assertFalse(any(r["attribute"] in ("treatment", "intercurrent") for r in rows))
        change = next(r for r in rows if r["kind"] == "sensitivity" and r["attribute"] == "population")
        self.assertEqual(change["location"], "PDF 物理第 5 页")
        self.assertIn("same decision rule.", change["quote"])
        self.assertIn(change["rule_id"], [r["id"] for r in rules if "same decision rule" in r["text"]])

    def test_model_quote_from_pdf_continuation_does_not_approve_first_line(self):
        doc = document("[PDF 第 4 页]\nThe primary analysis set is FAS for all\n"
                       "randomized participants.\n", "sample.pdf")
        candidate = dict(evidence_id="1", attribute="population", kind="primary",
                         quote="randomized participants.", value="已随机化受试者")
        with patch("poc.estimand.review_with_model", return_value={"candidates": [candidate]}):
            rows = review_estimands([doc], MODEL)["candidates"]
        self.assertTrue(rows[0]["rule_id"])
        self.assertEqual(rows[-1]["source_type"], "ai")
        self.assertFalse(rows[-1]["rule_id"])

    def test_unknowns_stay_unknown(self):
        result = review_estimands([document("STATISTICAL ANALYSIS PLAN\nIntroduction")], LOCAL)
        self.assertFalse(result["candidates"])
        self.assertTrue(result["warnings"])

    @patch("poc.estimand.review_with_model")
    def test_consent_role_scope_and_same_name(self, model):
        docs = [document("Primary analysis set is FAS."), document("x", "code.txt", "applicant_sas")]
        for body in (dict(MODEL, model_use_confirmed=False), dict(MODEL, use_model=1),
                     dict(MODEL, no_clinical_data_attested=False),
                     *[dict(MODEL, model_source_indices=value) for value in ([], None, [1], [True], [0, -1], [0, 0])]):
            with self.subTest(body=body), self.assertRaises(ValueError):
                review_estimands(docs, body)
        with self.assertRaises(ValueError):
            review_estimands([docs[0], docs[0]], MODEL)
        with self.assertRaises(ValueError):
            review_estimands([dict(docs[0], role="")], MODEL)
        model.assert_not_called()

    def setUp(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.audit = AITraceabilityManager(store.name)
        for context in (patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic", "LLM_MODEL": "mock"}),
                        patch("poc.estimand.get_tracer", return_value=self.audit),
                        patch("poc.llm._load_env")):
            context.start()
            self.addCleanup(context.stop)

    def test_authorized_evidence_only_and_reject_untrusted_locations(self):
        quote = "Target population is adults enrolled at day 1."
        docs = [document(quote), document("Primary population is SECRET.", "private.md"),
                document("Primary endpoint is PRIVATE_CODE.", "applicant.txt", "applicant_sas")]
        candidate = dict(evidence_id="1", quote=quote, value="第 1 日入组的成人", attribute="population",
                         kind="primary", rule_id="forged", location="invented")
        answer = {"candidates": [candidate, dict(candidate, quote="missing text"), dict(candidate, evidence_id="2"),
                                 dict(candidate, attribute=[]), candidate], "provider_status_code": 200}
        with patch("poc.estimand.review_with_model", return_value=answer) as model:
            result = review_estimands(docs, MODEL)
        self.assertEqual(model.call_count, 1)
        sent = str(model.call_args)
        self.assertIn(quote, sent)
        self.assertNotIn("SECRET", sent)
        self.assertNotIn("PRIVATE_CODE", sent)
        ai = [r for r in result["candidates"] if r["source_type"] == "ai"]
        self.assertEqual(len(ai), 1)
        self.assertEqual(ai[0]["rule_id"], _rule_candidates(docs)[0]["id"])
        self.assertEqual(ai[0]["location"], "提取文本第 1 行")
        manifest = self.audit.get_manifest(result["model_invocation_id"])
        self.assertEqual(manifest.provider_status_code, 200)
        self.assertNotIn(quote, manifest.to_json())
        self.assertEqual(manifest.output["candidate_count"], 1)
        self.assertEqual([d["filename"] for d in manifest.input_materials], ["plan.txt"])

    @patch("poc.estimand.review_with_model", side_effect=ModelServiceError("unexpected private text", 503))
    def test_service_failure_retains_local_without_raw_error(self, model):
        result = review_estimands([document("Analysis population is ITT.")], MODEL)
        self.assertEqual(result["model_status"], "failed")
        self.assertNotIn("unexpected private text", str(result))
        self.assertTrue(result["candidates"])
        manifest = self.audit.get_manifest(result["model_invocation_id"])
        self.assertFalse(manifest.success)
        self.assertNotIn("unexpected private text", manifest.to_json())

    def test_no_model_config_keeps_local_review(self):
        with patch.dict(os.environ, {}, clear=True), patch("poc.estimand.review_with_model") as invoke:
            result = review_estimands([document("Target population is adults.")], MODEL)
        invoke.assert_not_called()
        self.assertEqual(result["model_status"], "not_configured")
        self.assertTrue(result["candidates"])

    def test_api_roundtrip_no_model(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                data = {"documents": [{"filename": "review.txt", "role": "screened_rules",
                                       "content_base64": base64.b64encode(b"Primary endpoint is pain score.").decode()}]}
                for body, expected in ((data, 400), ({**data, **LOCAL}, 200)):
                    conn = http.client.HTTPConnection(*httpd.server_address, timeout=4)
                    conn.request("POST", "/api/sdtm/estimands", json.dumps(body), {"Content-Type": "application/json"})
                    response = conn.getresponse()
                    actual = json.loads(response.read())
                    conn.close()
                    self.assertEqual(response.status, expected, actual)
                    if expected == 200:
                        self.assertEqual(actual["candidates"][0]["attribute"], "endpoint")
            finally:
                httpd.shutdown()
                thread.join()
