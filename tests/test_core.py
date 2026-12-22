import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from poc.documents import parse_define_xml, parse_sas_risks, propose_rules
from poc.generation import generate_sas
from poc.validation import compare_csv, inspect_sas_log
from poc.agent import ReviewAgent, run_review_agent
from poc.sdtm_review import (
    _checked_mappings,
    analyze_sdtm_review,
    assess_sensitivity_readiness,
    generate_existing_adam_analysis_program,
    generate_sdtm_program,
    generate_sensitivity_program,
)
from poc.study_sensitivity import generate_study_sensitivity_programs
from poc.sensitivity import generate_sensitivity_candidate, inspect_primary_program


class CoreTests(unittest.TestCase):
    SDTM_DEFINE = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" Version="1.3.2"><Study><MetaDataVersion>
      <ItemDef OID="IT.AGE" Name="AGE" DataType="integer"><Description><TranslatedText>Age</TranslatedText></Description></ItemDef>
      <ItemDef OID="IT.USUBJID" Name="USUBJID" DataType="text"><Description><TranslatedText>Subject</TranslatedText></Description></ItemDef>
      <ItemGroupDef OID="IG.DM" Name="DM"><ItemRef ItemOID="IT.USUBJID"/><ItemRef ItemOID="IT.AGE"/></ItemGroupDef>
    </MetaDataVersion></Study></ODM>'''
    ADAM_DEFINE = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" Version="1.3.2"><Study><MetaDataVersion>
      <ItemDef OID="IT.AGE.A" Name="AGE" DataType="integer"><Description><TranslatedText>Analysis age</TranslatedText></Description>
        <Origin Type="Predecessor"><ItemGroupOID>IG.DM</ItemGroupOID><ItemOID>IT.AGE</ItemOID><Description><TranslatedText>DM.AGE</TranslatedText></Description></Origin>
      </ItemDef>
      <ItemGroupDef OID="IG.ADSL" Name="ADSL"><ItemRef ItemOID="IT.AGE.A"/></ItemGroupDef>
    </MetaDataVersion></Study></ODM>'''

    def _generic_sensitivity_input(self):
        import hashlib
        primary_text = (
            "data work.main;\n"
            "  set adam.adsl;\n"
            "  if AVISIT='Week 12';\n"
            "run;\n"
            "proc means data=work.main; var CHG; run;\n"
        )
        documents = [
            {"filename":"adam_define.xml","kind":"xml","role":"adam_define","text":self.ADAM_DEFINE},
            {"filename":"confirmed_sap.txt","kind":"txt","role":"screened_rules","text":"敏感性分析采用第8周访视作为替代分析时点。"},
        ]
        analysis = analyze_sdtm_review(documents)
        rule = next(item for item in analysis["rules"] if item["name"] == "敏感性分析")
        payload = {
            "confirmed_rule_ids":[rule["id"]],
            "primary_program_reviewed":True,
            "primary_program":{
                "text":primary_text,"snapshot_id":"SNAP-GEN-01",
                "sha256":hashlib.sha256(primary_text.encode()).hexdigest(),
            },
            "adjustment":{
                "attribute":"访视时点",
                "primary_definition":"主要分析采用第12周访视",
                "sensitivity_definition":"敏感性分析采用第8周访视",
                "specification_confirmed":True,
            },
            "patches":[{
                "rule_id":rule["id"],
                "evidence_quote":"敏感性分析采用第8周访视作为替代分析时点。",
                "affected_step":"DATA 步骤中的访视筛选",
                "rationale":"SAP 指定的替代分析时点与主分析不同。",
                "before":"  if AVISIT='Week 12';",
                "after":"  if AVISIT='Week 8';",
            }],
        }
        return documents, payload

    def test_generic_sensitivity_candidate_uses_confirmed_rule_and_primary_snapshot(self):
        documents, payload = self._generic_sensitivity_input()
        result = generate_sensitivity_candidate(documents, payload)
        self.assertIn("if AVISIT='Week 8';", result["program"])
        self.assertEqual(result["base_snapshot_id"], "SNAP-GEN-01")
        self.assertEqual(result["patches"][0]["line_start"], 3)
        self.assertIn("Week 12", result["diff"])
        self.assertIn("未运行", result["execution"])

    def test_generic_sensitivity_candidate_blocks_unconfirmed_or_untraceable_change(self):
        documents, payload = self._generic_sensitivity_input()
        payload["confirmed_rule_ids"] = []
        with self.assertRaisesRegex(ValueError, "已确认的规则"):
            generate_sensitivity_candidate(documents, payload)
        documents, payload = self._generic_sensitivity_input()
        payload["patches"][0]["evidence_quote"] = "SAP里没有这句话"
        with self.assertRaisesRegex(ValueError, "无法在所选规则原文中回查"):
            generate_sensitivity_candidate(documents, payload)

    def test_generic_candidate_preserves_test_provenance_and_rejects_incomplete_edits(self):
        import hashlib
        documents, payload = self._generic_sensitivity_input()
        primary = payload["primary_program"]
        marker = "/* SOFTWARE TEST ONLY */"
        primary["text"] = marker + "\n" + primary["text"]
        primary["sha256"] = hashlib.sha256(primary["text"].encode()).hexdigest()
        result = generate_sensitivity_candidate(documents, payload)
        self.assertTrue(result["test_source"])
        self.assertIn(marker, result["program"])
        payload["patches"][0]["after"] = "/* TODO: add adjustment */"
        with self.assertRaisesRegex(ValueError, "未完成项"):
            generate_sensitivity_candidate(documents, payload)
        payload["patches"][0].update(before=marker, after="/* replaced */")
        with self.assertRaisesRegex(ValueError, "测试用途标识"):
            generate_sensitivity_candidate(documents, payload)

    def test_generic_sensitivity_candidate_blocks_ambiguous_or_stale_primary_program(self):
        documents, payload = self._generic_sensitivity_input()
        payload["primary_program"]["text"] += "* if AVISIT='Week 12';\n"
        payload["primary_program"]["sha256"] = __import__("hashlib").sha256(payload["primary_program"]["text"].encode()).hexdigest()
        with self.assertRaisesRegex(ValueError, "出现 2 次"):
            generate_sensitivity_candidate(documents, payload)
        documents, payload = self._generic_sensitivity_input()
        payload["primary_program"]["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            generate_sensitivity_candidate(documents, payload)
        documents, payload = self._generic_sensitivity_input()
        payload["primary_program"]["structural_issues"] = ["主要模型方法尚未确认"]
        with self.assertRaisesRegex(ValueError, "结构项"):
            generate_sensitivity_candidate(documents, payload)

    def test_primary_program_inspection_returns_steps_and_rejects_bad_fingerprint(self):
        import hashlib
        text = "data x; set y; run;\nproc means data=x; run;"
        payload = {"text":text,"snapshot_id":"S1","sha256":hashlib.sha256(text.encode()).hexdigest()}
        result = inspect_primary_program(payload)
        self.assertGreaterEqual(len(result["steps"]), 2)
        self.assertEqual(result["sha256"], payload["sha256"])
        payload["sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            inspect_primary_program(payload)

    def test_server_generic_sensitivity_routes_inspection_and_candidate_generation(self):
        import base64, json
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from urllib.request import Request, urlopen
        from poc.server import Handler

        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            docs,payload=self._generic_sensitivity_input()
            encoded=[{"filename":item["filename"],"role":item["role"],"content_base64":base64.b64encode(item["text"].encode()).decode()} for item in docs]
            inspect_body={"no_clinical_data_attested":True,"primary_program":payload["primary_program"]}
            request=Request(f"http://127.0.0.1:{server.server_address[1]}/api/sdtm/inspect-primary-program",data=json.dumps(inspect_body).encode(),headers={"Content-Type":"application/json"},method="POST")
            with urlopen(request,timeout=5) as response:
                inspected=json.loads(response.read().decode())
            self.assertGreaterEqual(len(inspected["steps"]),2)

            body={**payload,"no_clinical_data_attested":True,"documents":encoded}
            request=Request(f"http://127.0.0.1:{server.server_address[1]}/api/sdtm/generate-sensitivity-candidate",data=json.dumps(body).encode(),headers={"Content-Type":"application/json"},method="POST")
            with urlopen(request,timeout=5) as response:
                result=json.loads(response.read().decode())
            self.assertIn("if AVISIT='Week 8';",result["program"])
            self.assertIn("Week 12",result["diff"])
        finally:
            server.shutdown();server.server_close();thread.join(timeout=2)

    def test_server_ai_sensitivity_suggest_verifies_model_patch_before_returning(self):
        import base64, json
        from http.server import ThreadingHTTPServer
        from tempfile import TemporaryDirectory
        from threading import Thread
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        from unittest.mock import patch
        from poc.ai_traceability import AITraceabilityManager
        from poc.server import Handler

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            documents, payload = self._generic_sensitivity_input()
            documents[0]["text"] = documents[0]["text"].replace('Name="ADSL"', 'Name="ADLB"').replace(
                '<ItemDef OID="IT.AGE.A"', '<ItemDef OID="IT.AVISIT" Name="AVISIT" DataType="text"/><ItemDef OID="IT.AGE.A"'
            ).replace('<ItemRef ItemOID="IT.AGE.A"/>', '<ItemRef ItemOID="IT.AGE.A"/><ItemRef ItemOID="IT.AVISIT"/>')
            documents.append({"filename": "unselected.sas", "role": "applicant_sas", "text": "/* EXCLUDE_FROM_MODEL_REQUEST */"})
            documents.append({"filename": "primary_lab.sas", "role": "main_analysis_sas", "text": payload["primary_program"]["text"].replace("adam.adsl", "adam.adlb").replace("\n", "\r\n")})
            encoded = [
                {"filename": item["filename"], "role": item["role"],
                 "content_base64": base64.b64encode(item["text"].encode()).decode()}
                for item in documents
            ]
            rule_id = payload["confirmed_rule_ids"][0]
            model_answer = {
                "suggestions": [{
                    "rule_id": rule_id,
                    "evidence_quote": "敏感性分析采用第8周访视作为替代分析时点。",
                    "attribute": "访视时点",
                    "primary_definition": "主要分析采用第12周访视",
                    "sensitivity_definition": "敏感性分析采用第8周访视",
                    "affected_step": "访视筛选",
                    "rationale": "遵循 SAP 的替代访视要求",
                    "before": "  if AVISIT='Week 12';",
                    "after": "  if AVISIT='Week 8';",
                    "field_references": ["ADLB.AVISIT"],
                    "uncertainties": [],
                }],
                "request_id": "model-request-1",
                "model": "test-model",
                "provider_status_code": 200,
            }
            body = {
                "no_clinical_data_attested": True,
                "model_use_confirmed": True,
                "primary_program_reviewed": True,
                "confirmed_rule_ids": [rule_id],
                "primary_program": payload["primary_program"],
                "adjustment": payload["adjustment"],
                "documents": encoded,
            }
            def submit(content, endpoint="sensitivity-ai-suggest"):
                request = Request(
                    f"http://127.0.0.1:{server.server_address[1]}/api/sdtm/{endpoint}",
                    data=json.dumps(content).encode(),
                    headers={"Content-Type": "application/json"}, method="POST",
                )
                with urlopen(request, timeout=5) as response:
                    return json.loads(response.read().decode())
            with self.assertRaises(HTTPError) as error:
                submit({**body, "documents": [encoded[-2]]}, "snapshot-primary-material")
            self.assertEqual(error.exception.code, 400)
            snapshot = submit({**body, "documents": [encoded[-1]]}, "snapshot-primary-material")
            self.assertEqual(snapshot["source_file"], "primary_lab.sas")
            self.assertIn("adam.adlb", snapshot["program"])
            self.assertNotIn("\r", snapshot["program"])
            self.assertFalse(snapshot["review"]["blockers"])
            body["primary_program"] = {"text": snapshot["program"], "snapshot_id": snapshot["snapshot_id"], "sha256": snapshot["program_sha256"]}
            with TemporaryDirectory() as tmp:
                tracer = AITraceabilityManager(manifest_dir=Path(tmp))
                with patch.dict("os.environ", {"LLM_MODEL": "test-model", "LLM_API_KEY": "test-key"}), patch("poc.server.get_tracer", return_value=tracer), patch("poc.server.review_with_model", return_value=model_answer) as review:
                    with self.assertRaises(HTTPError) as error:
                        submit({**body, "model_use_confirmed": False})
                    self.assertEqual(error.exception.code, 400)
                    review.assert_not_called()
                    result = submit(body)
                    context_docs = review.call_args.args[0]
                    self.assertEqual(len(context_docs), 1)
                    self.assertNotIn("EXCLUDE_FROM_MODEL_REQUEST", context_docs[0]["text"])
                    # In a batch a second reviewed clause is context, not permission
                    # to apply the model's edit to a different selected scenario.
                    primary_doc = dict(filename="main_rule.txt", role="screened_rules", kind="txt",
                                       text="主要分析采用第12周访视。")
                    from poc.sdtm_review import _rule_candidates
                    primary_id = _rule_candidates([primary_doc])[0]["id"]
                    pair = dict(body, target_rule_id=rule_id, confirmed_rule_ids=[primary_id, rule_id],
                                documents=[*encoded, {"filename": primary_doc["filename"], "role": primary_doc["role"],
                                                     "content_base64": base64.b64encode(primary_doc["text"].encode()).decode()}],
                                adjustment={**body["adjustment"], "primary_definition": primary_doc["text"],
                                            "sensitivity_definition": documents[1]["text"]})
                    with self.assertRaises(HTTPError):
                        submit({**pair, "target_rule_id": primary_id})
                    self.assertEqual(review.call_count, 1)
                    self.assertEqual(submit(pair)["status"], "candidate_review_required")
                    self.assertEqual(json.loads(review.call_args.args[0][0]["text"])["target_rule_id"], rule_id)
                    with patch.dict(model_answer["suggestions"][0],
                                    {"rule_id": primary_id, "evidence_quote": primary_doc["text"]}):
                        self.assertEqual(submit(pair)["status"], "blocked_no_verified_candidate")
                    model_answer["suggestions"][0]["field_references"] = ["ADLB.MADEUP"]
                    self.assertEqual(submit(body)["status"], "blocked_no_verified_candidate")
            self.assertEqual(result["status"], "candidate_review_required")
            self.assertEqual(result["suggestions"][0]["rule_id"], rule_id)
            self.assertTrue(result["suggestions"][0]["evidence_verified"])
            self.assertTrue(result["suggestions"][0]["code_location_verified"])
            self.assertTrue(result["model_invocation_id"])
            self.assertRegex(result["prompt_sha256"], r"^[abcdef0-9]{64}$")
            candidate = submit({**body, "patches": result["suggestions"]}, "generate-sensitivity-candidate")
            self.assertIn("if AVISIT='Week 8';", candidate["program"])
            self.assertIn("Week 12", candidate["diff"])
            self.assertEqual(candidate["base_snapshot_id"], snapshot["snapshot_id"])
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)

    def _sdtm_documents(self):
        return [
            {"filename": "sdtm_define.xml", "kind": "xml", "role": "sdtm_define", "text": self.SDTM_DEFINE},
            {"filename": "adam_define.xml", "kind": "xml", "role": "adam_define", "text": self.ADAM_DEFINE},
            {"filename": "screened_rules.txt", "kind": "txt", "role": "screened_rules", "text": "主要疗效指标采用确认的 AGE 变量。"},
            {"filename": "applicant.sas", "kind": "sas", "role": "applicant_sas", "text": "data work.adsl;\n set sdtm.dm;\n if AGE=99 then AGE=18;\nrun;"},
        ]

    def _study_sensitivity_documents(self, include_adtr=True):
        fields = {
            "ADSL": ["USUBJID", "FASFL", "IRCEVFL", "COHORT", "DTHDT", "FNEWCDT", "CUTOFFDT", "ANLENDDT"],
            "ADRS": ["USUBJID", "PARAMCD", "AVALC", "RSEVAL", "RSEVALID", "DTYPE", "ADT", "PARCAT1", "PARCAT2"],
        }
        if include_adtr:
            fields["ADTR"] = ["USUBJID", "PARAMCD", "PCHG", "AVISIT", "ADT", "TREVAL", "TREVALID", "TRGRPID"]
        items=[]
        groups=[]
        for dataset, variables in fields.items():
            refs=[]
            for variable in variables:
                oid=f"IT.{dataset}.{variable}"
                items.append(f'<ItemDef OID="{oid}" Name="{variable}" DataType="text"/>')
                refs.append(f'<ItemRef ItemOID="{oid}"/>')
            groups.append(f'<ItemGroupDef OID="IG.{dataset}" Name="{dataset}">{"".join(refs)}</ItemGroupDef>')
        define=(
            '<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3"><Study><MetaDataVersion>'
            + ''.join(items)+''.join(groups)
            + '</MetaDataVersion></Study></ODM>'
        )
        sap=(
            '[PDF 第 1 页]\n'
            'The primary endpoint is IRC ORR using Cheson 2007 criteria.\n'
            '5.2.8.2. Sensitivity Analysis for Primary Efficacy Endpoint\n'
            'Sensitivity analysis for primary efficacy endpoint includes:\n'
            '• ORR evaluated by IRC (Lugano 2014 criteria) on FAS. ORR, BOR, maximum percent tumor reduction.\n'
            '• ORR evaluated by IRC (Cheson 2007 criteria) on IRC efficacy evaluable set. ORR and BOR.\n'
            '• ORR evaluated by IRC (Lugano 2014 criteria) on IRC efficacy evaluable set. ORR and BOR.\n'
            '5.2.8.3. Secondary Efficacy Endpoints\n'
        )
        return [
            {"filename":"adam_define.xml","kind":"xml","role":"adam_define","text":define},
            {"filename":"confirmed_sap.txt","kind":"txt","role":"screened_rules","text":sap},
            {"filename":"primary_analysis.sas","kind":"sas","role":"main_analysis_sas","text":"proc freq data=adam.adrs; tables paramcd; run;","sha256":"b"*64},
        ]

    def _study_sensitivity_payload(self, docs=None):
        docs=docs or self._study_sensitivity_documents()
        rules=analyze_sdtm_review(docs)["rules"]
        bullets = [r for r in rules if r["name"] == "主要疗效与应答" and "ORR evaluated by IRC" in r["text"]]
        self.assertEqual(len(bullets), 3)
        variants = dict(zip(("lugano_fas", "cheson_ircev", "lugano_ircev"), bullets))
        return {
            "base_program_sha256": docs[-1]["sha256"],
            "primary_program_reviewed": True,
            "confirmed_rule_ids": [rule["id"] for rule in bullets],
            "variant_rule_ids": {key: rule["id"] for key, rule in variants.items()},
            "variant_evidence_quotes": {key: rule["text"].lstrip("• ") for key, rule in variants.items()},
            "common":{
                "study_id":"STUDY-01","subject_variable":"USUBJID","cohort_variable":"COHORT",
                "cohort_value":"Cohort 1","population_flag_value":"Y",
                "assessor_variable":"RSEVAL","assessor_value":"独立评估者",
                "assessor_id_variable":"RSEVALID","assessor_id_value":"肿瘤学家",
                "response_yes_value":"是","derived_type_variable":"DTYPE","derived_type_value":"派生",
                "sap_confirmed":True,"population_confirmed":True,"response_confirmed":True,
                "assessor_confirmed":True,"cohort_confirmed":True,
            },
        }

    def _synthetic_sensitivity_payload(self):
        import base64
        import json
        from poc.documents import decode_upload
        from poc.sdtm_review import analyze_sdtm_review, generate_existing_adam_analysis_program

        package = ROOT / "examples" / "synthetic_orR_workflow"
        roles = {
            "01_sdtm_define.xml": "sdtm_define",
            "02_adam_define.xml": "adam_define",
            "03_synthetic_sap.txt": "screened_rules",
            "04_synthetic_applicant_derivation.sas": "applicant_sas",
            "05_synthetic_primary_orr.sas": "main_analysis_sas",
            "06_synthetic_tfl_shell.txt": "table_shell",
        }
        encoded_documents = []
        for filename, role in roles.items():
            content = (package / filename).read_bytes()
            encoded_documents.append({
                "filename": filename,
                "role": role,
                "content_base64": base64.b64encode(content).decode("ascii"),
            })
        documents = [decode_upload(item) for item in encoded_documents]
        analysis = analyze_sdtm_review(documents)
        confirmed_rule_ids = [rule["id"] for rule in analysis["rules"]]
        required_topics = {"分析集", "主要疗效与应答", "缺失日期与缺失值"}
        analysis_rule_ids = [
            rule["id"] for rule in analysis["rules"] if rule["name"] in required_topics
        ]
        mapping = {
            "dataset": "ADSL",
            "population_flag": "FASFL",
            "treatment": "TRTA",
            "subject": "USUBJID",
            "response": "RESP",
            "population_value": "Y",
            "treatment_emergent_value": "Y",
        }
        generation_payload = {
            "analysis_task": "binary",
            "analysis_mapping": mapping,
            "analysis_rule_ids": analysis_rule_ids,
            "confirmed_rule_ids": confirmed_rule_ids,
            "analysis_scope_confirmed": True,
        }
        candidate = generate_existing_adam_analysis_program(documents, generation_payload)
        data = (package / "07_synthetic_adam_orr.csv").read_bytes()
        body = {
            "no_clinical_data_attested": True,
            "synthetic_data_attested": True,
            "documents": encoded_documents,
            "synthetic_data": {
                "filename": "07_synthetic_adam_orr.csv",
                "content_base64": base64.b64encode(data).decode("ascii"),
            },
            "confirmed_rule_ids": confirmed_rule_ids,
            "analysis_rule_ids": analysis_rule_ids,
            "analysis_task": "binary",
            "analysis_mapping": mapping,
            "analysis_scope_confirmed": True,
            "primary_program_sha256": candidate["program_sha256"],
            "primary_snapshot_id": candidate["snapshot_id"],
        }
        return body, candidate["program"]

    def test_synthetic_orr_primary_candidate_uses_confirmed_exact_ci_and_keeps_missing_as_zero(self):
        body, candidate_program = self._synthetic_sensitivity_payload()

        self.assertIn("exact binomial", candidate_program)
        self.assertIn("_RESPONDER = (RESP = 1)", candidate_program)
        self.assertIn("non-response and missing/NE response are retained as 0", candidate_program)
        self.assertNotIn("if missing(RESP) then delete", candidate_program)
        self.assertEqual(body["analysis_task"], "binary")

    def test_synthetic_sensitivity_demo_calculates_uploaded_fixture(self):
        from poc.sensitivity_demo import run_synthetic_sensitivity_demo

        package = ROOT / "examples" / "synthetic_orR_workflow"
        data = (package / "07_synthetic_adam_orr.csv").read_bytes()
        result = run_synthetic_sensitivity_demo(
            data,
            base_program_sha256="a" * 64,
            snapshot_id="synthetic-snapshot",
        )

        self.assertTrue(result["synthetic_only"])
        self.assertEqual(result["record_count"], 8)
        self.assertEqual(
            [(row["responders"], row["denominator"]) for row in result["analyses"]],
            [(3, 8), (4, 8), (3, 6), (4, 6)],
        )
        self.assertAlmostEqual(result["analyses"][0]["ci_lower_percent"], 8.5233, places=3)
        self.assertAlmostEqual(result["analyses"][0]["ci_upper_percent"], 75.5137, places=3)
        self.assertEqual(len(result["sensitivity_programs"]), 3)
        self.assertIn("sensitivity_3_lugano_evaluable", result["sensitivity_programs"][2]["program"])

    def test_synthetic_sensitivity_demo_rejects_changed_csv(self):
        from poc.sensitivity_demo import run_synthetic_sensitivity_demo

        with self.assertRaisesRegex(ValueError, "原始合成 CSV"):
            run_synthetic_sensitivity_demo(
                b"USUBJID,FASFL\nREAL-001,Y\n",
                base_program_sha256="a" * 64,
                snapshot_id="synthetic-snapshot",
            )

    def test_synthetic_sensitivity_upload_rejects_real_or_modified_file(self):
        import base64
        from poc.sensitivity_demo import decode_uploaded_synthetic_data

        with self.assertRaisesRegex(ValueError, "配套的原始合成 CSV"):
            decode_uploaded_synthetic_data({
                "filename": "07_synthetic_adam_orr.csv",
                "content_base64": base64.b64encode(b"REAL-001").decode("ascii"),
            })

    def test_study_orr_synthetic_demo_uses_current_rule_and_uploaded_rows(self):
        import base64
        from poc.documents import extract_document
        from poc.study_orr_demo import run_study_orr_synthetic_demo

        define = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3"><Study><MetaDataVersion>
        <ItemDef OID="IT.ADSL.USUBJID" Name="USUBJID" DataType="text"/><ItemDef OID="IT.ADSL.FASFL" Name="FASFL" DataType="text"/><ItemDef OID="IT.ADSL.IRCEVFL" Name="IRCEVFL" DataType="text"/><ItemDef OID="IT.ADSL.COHORT" Name="COHORT"/>
        <ItemDef OID="IT.ADRS.USUBJID" Name="USUBJID" DataType="text"/><ItemDef OID="IT.ADRS.PARAMCD" Name="PARAMCD" DataType="text"/><ItemDef OID="IT.ADRS.AVALC" Name="AVALC"/><ItemDef OID="IT.ADRS.RSEVAL" Name="RSEVAL"/><ItemDef OID="IT.ADRS.RSEVALID" Name="RSEVALID"/><ItemDef OID="IT.ADRS.DTYPE" Name="DTYPE"/>
        <ItemGroupDef OID="IG.ADSL" Name="ADSL"><ItemRef ItemOID="IT.ADSL.USUBJID"/><ItemRef ItemOID="IT.ADSL.FASFL"/><ItemRef ItemOID="IT.ADSL.IRCEVFL"/><ItemRef ItemOID="IT.ADSL.COHORT"/></ItemGroupDef>
        <ItemGroupDef OID="IG.ADRS" Name="ADRS"><ItemRef ItemOID="IT.ADRS.USUBJID"/><ItemRef ItemOID="IT.ADRS.PARAMCD"/><ItemRef ItemOID="IT.ADRS.AVALC"/><ItemRef ItemOID="IT.ADRS.RSEVAL"/><ItemRef ItemOID="IT.ADRS.RSEVALID"/><ItemRef ItemOID="IT.ADRS.DTYPE"/></ItemGroupDef>
        </MetaDataVersion></Study></ODM>'''
        sap = '''5.2.8.1 Primary Efficacy Endpoint
        ORR evaluated by IRC Cheson 2007 on FAS.
        5.2.8.2. Sensitivity Analysis for Primary Efficacy Endpoint
        Sensitivity analysis includes:
        • ORR evaluated by IRC (Lugano 2014 criteria) on FAS. ORR and BOR.
        • ORR evaluated by IRC (Cheson 2007 criteria) on IRC efficacy evaluable set. ORR and BOR.
        • ORR evaluated by IRC (Lugano 2014 criteria) on IRC efficacy evaluable set. ORR and BOR.
        5.2.8.3 Secondary Efficacy Endpoints'''
        documents = []
        for filename, text, role in (
            ("demo_adam.xml", define, "adam_define"),
            ("demo_sap.txt", sap, "screened_rules"),
        ):
            document = extract_document(filename, text.encode("utf-8"))
            document["role"] = role
            documents.append(document)
        rules = analyze_sdtm_review(documents)["rules"]
        rule = next(item for item in rules if item["name"] == "敏感性分析")
        bullets = [item["id"] for item in rules if item["name"] == "主要疗效与应答" and item["text"].startswith("•")]
        self.assertEqual(len(bullets), 3)
        adsl = (
            "USUBJID,FASFL,IRCEVFL,COHORT\n"
            "SYN-001,Y,Y,C1\nSYN-002,Y,Y,C1\nSYN-003,Y,N,C1\nSYN-004,Y,N,C1\n"
        )
        adrs_rows = []
        for subject, bor07, orr07, bor14, orr14 in (
            ("SYN-001", "CR", "是", "PR", "是"),
            ("SYN-002", "SD", "否", "CR", "是"),
            ("SYN-003", "PR", "是", "PD", "否"),
        ):
            for parameter, response in (
                ("BESTOR07", bor07), ("ORR07", orr07),
                ("BESTOR14", bor14), ("ORR14", orr14),
            ):
                adrs_rows.append(f"{subject},{parameter},{response},独立评估者,肿瘤学家,派生")
        adrs = "USUBJID,PARAMCD,AVALC,RSEVAL,RSEVALID,DTYPE\n" + "\n".join(adrs_rows) + "\n"

        def upload(filename, content):
            return {"filename": filename, "content_base64": base64.b64encode(content.encode("utf-8")).decode("ascii")}

        payload = {
            "confirmed_rule_ids": [rule["id"], *bullets], "sensitivity_rule_id": rule["id"],
            "sap_variants_confirmed": True, "synthetic_data_confirmed": True,
            "cohort_value": "C1", "assessor_value": "独立评估者", "assessor_id_value": "肿瘤学家",
            "derived_type_value": "派生", "response_yes_value": "是",
            "synthetic_adsl": upload("ADSL_demo.csv", adsl), "synthetic_adrs": upload("ADRS_demo.csv", adrs),
        }
        result = run_study_orr_synthetic_demo(documents, payload)
        self.assertTrue(result["synthetic_only"])
        self.assertEqual([(row["responders"], row["denominator"]) for row in result["analyses"]], [(2, 4), (2, 4), (1, 2), (2, 2)])
        self.assertEqual(len(result["sensitivity_programs"]), 3)
        self.assertIn("未运行 SAS", result["execution"])

        payload["synthetic_adsl"] = upload("ADSL_demo.csv", adsl.replace("SYN-001", "REAL-001"))
        with self.assertRaisesRegex(ValueError, "以 SYN- 开头"):
            run_study_orr_synthetic_demo(documents, payload)

    def test_server_removed_dedicated_synthetic_routes(self):
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        from poc.server import Handler

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for route in ("sensitivity-demo", "study-orr-synthetic-demo"):
                    request = Request(
                        f"http://127.0.0.1:{server.server_address[1]}/api/sdtm/{route}",
                        data=b"{}", headers={"Content-Type": "application/json"}, method="POST",
                    )
                    with self.assertRaises(HTTPError) as error:
                        urlopen(request, timeout=5)
                    self.assertEqual(error.exception.code, 404)
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_model_call_history_is_sorted_by_timestamp(self):
        import json
        import tempfile
        from poc.ai_traceability import AITraceabilityManager

        def manifest(invocation_id, timestamp, task_type):
            return {
                "invocation_id": invocation_id,
                "timestamp": timestamp,
                "task_type": task_type,
                "model": {"name": "test-model"},
                "execution": {"success": True, "provider_status_code": 200},
                "input_materials": [],
                "output": {"result": {"candidate_count": 1, "source_quote_match_count": 1}},
                "review": {"reviewed": False},
            }

        with tempfile.TemporaryDirectory() as directory:
            records = {
                "sas_explanation_older.json": manifest(
                    "sas-explanation-older", "2026-12-09T21:00:00", "sas_explanation"
                ),
                "rule_comparison_newer.json": manifest(
                    "rule-comparison-newer", "2026-12-10T11:17:00", "rule_comparison"
                ),
            }
            for filename, record in records.items():
                (Path(directory) / filename).write_text(json.dumps(record), encoding="utf-8")

            listed = AITraceabilityManager(directory).list_manifests(limit=2)

        self.assertEqual(
            [item["invocation_id"] for item in listed],
            ["rule-comparison-newer", "sas-explanation-older"],
        )

    def test_sdtm_workflow_builds_explicit_lineage_and_keeps_hardcode_as_risk(self):
        result = analyze_sdtm_review(self._sdtm_documents())
        self.assertEqual(len(result["lineage"]["edges"]), 1)
        self.assertEqual(result["lineage"]["edges"][0]["status"], "define.xml 明示来源")
        self.assertRegex(result["lineage"]["edges"][0]["from"], r"^SDTM@[0-9a-f]{12}\.DM\.AGE$")
        self.assertTrue(result["applicant_program"]["risks"])
        self.assertEqual(result["applicant_program"]["risks"][0]["line"], 3)
        self.assertEqual(result["rules"][0]["status"], "待审评员确认")
        self.assertTrue(result["rule_comparisons"])
        self.assertEqual(result["agent"]["name"], "SDTM→ADaM 受控流程编排 Agent")
        self.assertTrue(result["agent"]["human_approval_required"])
        self.assertFalse(result["agent"]["can_auto_approve_rules"])
        self.assertEqual(result["tool_trace"][-1]["status"], "待审评员确认")

    def test_sdtm_workflow_accepts_multiple_define_files_per_role(self):
        sdtm_extra = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3"><Study><MetaDataVersion>
          <ItemDef OID="IT.DOSE" Name="EXDOSE" DataType="float"><Description><TranslatedText>Dose</TranslatedText></Description></ItemDef>
          <ItemGroupDef OID="IG.EX" Name="EX"><ItemRef ItemOID="IT.DOSE"/></ItemGroupDef>
        </MetaDataVersion></Study></ODM>'''
        adam_extra = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3"><Study><MetaDataVersion>
          <ItemDef OID="IT.DOSE.A" Name="EXDOSE" DataType="float"><Description><TranslatedText>Analysis dose</TranslatedText></Description>
            <Origin Type="Predecessor"><Description><TranslatedText>EX.EXDOSE</TranslatedText></Description></Origin>
          </ItemDef>
          <ItemGroupDef OID="IG.ADEX" Name="ADEX"><ItemRef ItemOID="IT.DOSE.A"/></ItemGroupDef>
        </MetaDataVersion></Study></ODM>'''
        documents = self._sdtm_documents()
        documents.extend([
            {"filename": "sdtm_ex.xml", "kind": "xml", "role": "sdtm_define", "text": sdtm_extra},
            {"filename": "adam_ex.xml", "kind": "xml", "role": "adam_define", "text": adam_extra},
        ])

        result = analyze_sdtm_review(documents)

        self.assertEqual(len(result["metadata"]["sdtm"]), 2)
        self.assertEqual(len(result["metadata"]["adam"]), 2)
        self.assertEqual(len(result["lineage"]["edges"]), 2)
        self.assertIn("识别 2 份 SDTM、2 份 ADaM", result["tool_trace"][1]["result"])

    def test_sas_range_comparison_is_flagged_for_review(self):
        documents = self._sdtm_documents()
        documents[3]["text"] = "data x; set sdtm.dm; if 1 <= age <= 65 then agegr='A'; run;"
        result = analyze_sdtm_review(documents)
        chained = [risk for risk in result["applicant_program"]["risks"] if risk["title"] == "连续比较表达式需核实 SAS 逻辑"]
        self.assertEqual(len(chained), 1)
        self.assertIn("1 <= age <= 65", chained[0]["condition"])

    def test_sdtm_lineage_never_joins_variables_by_name_only(self):
        documents = self._sdtm_documents()
        documents[1] = {"filename": "adam_define.xml", "kind": "xml", "role": "adam_define", "text": self.ADAM_DEFINE.replace('<Origin Type="Predecessor"><ItemGroupOID>IG.DM</ItemGroupOID><ItemOID>IT.AGE</ItemOID><Description><TranslatedText>DM.AGE</TranslatedText></Description></Origin>', '')}
        result = analyze_sdtm_review(documents)
        self.assertEqual(result["lineage"]["edges"], [])
        self.assertEqual(result["lineage"]["unresolved"][0]["status"], "缺少可定位的 SDTM/ADaM 来源关系，待核")

    def test_sdtm_lineage_includes_explicit_adam_to_adam_reference(self):
        documents = self._sdtm_documents()
        documents[1]["text"] = self.ADAM_DEFINE.replace(
            '<ItemDef OID="IT.AGE.A" Name="AGE" DataType="integer"><Description><TranslatedText>Analysis age</TranslatedText></Description>\n        <Origin Type="Predecessor"><ItemGroupOID>IG.DM</ItemGroupOID><ItemOID>IT.AGE</ItemOID><Description><TranslatedText>DM.AGE</TranslatedText></Description></Origin>\n      </ItemDef>',
            '<ItemDef OID="IT.AGE.A" Name="AGE" DataType="integer"><Description><TranslatedText>Analysis age</TranslatedText></Description>\n        <Origin Type="Predecessor"><ItemGroupOID>IG.DM</ItemGroupOID><ItemOID>IT.AGE</ItemOID><Description><TranslatedText>DM.AGE</TranslatedText></Description></Origin>\n      </ItemDef>\n      <ItemDef OID="IT.AGE.COPY" Name="AGECOPY" DataType="integer"><Description><TranslatedText>Copied analysis age</TranslatedText></Description>\n        <Origin Type="Predecessor"><Description><TranslatedText>ADSL.AGE</TranslatedText></Description></Origin>\n      </ItemDef>'
        ).replace('<ItemGroupDef OID="IG.ADSL" Name="ADSL"><ItemRef ItemOID="IT.AGE.A"/></ItemGroupDef>', '<ItemGroupDef OID="IG.ADSL" Name="ADSL"><ItemRef ItemOID="IT.AGE.A"/><ItemRef ItemOID="IT.AGE.COPY"/></ItemGroupDef>')
        result = analyze_sdtm_review(documents)
        self.assertTrue(any(edge["from"].endswith(".ADSL.AGE") and edge["to"].endswith(".ADSL.AGECOPY") for edge in result["lineage"]["edges"]))

    def test_sdtm_program_allows_define_origin_direct_mapping_without_unrelated_rule(self):
        documents = self._sdtm_documents()
        analysis = analyze_sdtm_review(documents)
        mapping = [{"source_dataset": "DM", "source_variable": "AGE", "target_dataset": "ADSL", "target_variable": "AGE", "expression": "AGE", "rule_ids": [analysis["rules"][0]["id"]]}]
        payload = {"confirmed_rule_ids": [analysis["rules"][0]["id"]], "mappings": mapping}
        generated = generate_sdtm_program(documents, payload)
        self.assertIn("data adam.ADSL;", generated["program"])
        self.assertIn("set sdtm.DM;", generated["program"])
        self.assertIn("Rules: " + analysis["rules"][0]["id"], generated["program"])
        self.assertIn("TODO: Add the SAP-specified primary statistical analysis", generated["program"])
        self.assertTrue(generated["static_issues"])
        with self.assertRaises(ValueError):
            generate_sdtm_program(documents, {"confirmed_rule_ids": [], "mappings": mapping})
        with self.assertRaises(ValueError):
            generate_sdtm_program(documents, {"confirmed_rule_ids": payload["confirmed_rule_ids"], "mappings": [{**mapping[0], "source_variable": "NOT_IN_DEFINE"}]})

        direct_mapping = [{**mapping[0], "rule_ids": []}]
        direct_program = generate_sdtm_program(documents, {"confirmed_rule_ids": payload["confirmed_rule_ids"], "mappings": direct_mapping})
        self.assertIn("Source: define.xml explicit origin, direct transfer", direct_program["program"])

        with self.assertRaisesRegex(ValueError, "仅当 define.xml 明示"):
            generate_sdtm_program(documents, {
                "confirmed_rule_ids": payload["confirmed_rule_ids"],
                "mappings": [{**direct_mapping[0], "expression": "AGE + 1"}],
            })

        without_origin = [*documents]
        without_origin[1] = {
            **without_origin[1],
            "text": without_origin[1]["text"].replace(
                '<Origin Type="Predecessor"><ItemGroupOID>IG.DM</ItemGroupOID><ItemOID>IT.AGE</ItemOID><Description><TranslatedText>DM.AGE</TranslatedText></Description></Origin>',
                "",
            ),
        }
        with self.assertRaisesRegex(ValueError, "仅当 define.xml 明示"):
            generate_sdtm_program(without_origin, {
                "confirmed_rule_ids": payload["confirmed_rule_ids"],
                "mappings": direct_mapping,
            })

        wrong_role_analysis = analyze_sdtm_review(documents)
        wrong_role_analysis["lineage"]["edges"][0]["from"] = "ADaM@fake.DM.AGE"
        _, errors = _checked_mappings({
            "confirmed_rule_ids": payload["confirmed_rule_ids"],
            "mappings": direct_mapping,
        }, wrong_role_analysis)
        self.assertTrue(any("仅当 define.xml 明示" in error for error in errors))

    def test_sdtm_sensitivity_requires_complete_primary_analysis(self):
        documents = self._sdtm_documents()
        analysis = analyze_sdtm_review(documents)
        mapping = [{"source_dataset": "DM", "source_variable": "AGE", "target_dataset": "ADSL", "target_variable": "AGE", "expression": "AGE", "rule_ids": [analysis["rules"][0]["id"]]}]
        primary = generate_sdtm_program(documents, {"confirmed_rule_ids": [analysis["rules"][0]["id"]], "mappings": mapping})
        with self.assertRaisesRegex(ValueError, "尚无完整的主要统计分析程序"):
            generate_sensitivity_program(documents, {"confirmed_rule_ids": [analysis["rules"][0]["id"]], "mappings": mapping, "base_program_sha256": primary["program_sha256"]})

    def test_sdtm_sensitivity_rejects_multi_variant_lugano_rule_with_generic_expression_api(self):
        documents = self._sdtm_documents()
        documents.append({
            "filename": "screened_sap.txt",
            "kind": "txt",
            "role": "screened_rules",
            "text": (
                "Primary ORR evaluated by IRC (Cheson 2007). "
                "Sensitivity analysis includes IRC Lugano 2014 on FAS and IRC efficacy evaluable set."
            ),
        })

        with self.assertRaisesRegex(ValueError, "多个敏感性分析组合"):
            generate_sensitivity_program(documents, {})

    def test_sensitivity_readiness_does_not_block_on_sap_page_count(self):
        adam_define = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" Version="1.3.2"><Study><MetaDataVersion>
          <ItemDef OID="IT.ADSL.USUBJID" Name="USUBJID" DataType="text"/><ItemDef OID="IT.ADSL.FASFL" Name="FASFL" DataType="text"/><ItemDef OID="IT.ADSL.IRCEVFL" Name="IRCEVFL" DataType="text"/>
          <ItemDef OID="IT.ADRS.USUBJID" Name="USUBJID" DataType="text"/><ItemDef OID="IT.ADRS.PARAMCD" Name="PARAMCD" DataType="text"/><ItemDef OID="IT.ADRS.RSEVAL" Name="RSEVAL" DataType="text"/><ItemDef OID="IT.ADRS.AVALC" Name="AVALC" DataType="text"/>
          <ItemGroupDef OID="IG.ADSL" Name="ADSL"><ItemRef ItemOID="IT.ADSL.USUBJID"/><ItemRef ItemOID="IT.ADSL.FASFL"/><ItemRef ItemOID="IT.ADSL.IRCEVFL"/></ItemGroupDef>
          <ItemGroupDef OID="IG.ADRS" Name="ADRS"><ItemRef ItemOID="IT.ADRS.USUBJID"/><ItemRef ItemOID="IT.ADRS.PARAMCD"/><ItemRef ItemOID="IT.ADRS.RSEVAL"/><ItemRef ItemOID="IT.ADRS.AVALC"/></ItemGroupDef>
        </MetaDataVersion></Study></ODM>'''
        documents = [
            {
                "filename": "SAP_excerpt.pdf",
                "kind": "pdf",
                "role": "screened_rules",
                "text": (
                    "[PDF 第 1 页]\nConfidential Page 15 of 59\n"
                    "Primary ORR based on IRC Cheson 2007. The ORR based on Lugano 2014 criteria "
                    "will be used as the sensitivity analysis of primary endpoint. "
                    "IRC efficacy evaluable set is also used in sensitivity analysis."
                ),
            },
            {"filename": "adam_define.xml", "kind": "xml", "role": "adam_define", "text": adam_define},
        ]

        result = assess_sensitivity_readiness(documents)

        checks = {check["key"]: check for check in result["checks"]}
        self.assertEqual(result["status"], "blocked_missing_inputs")
        self.assertFalse(result["can_generate_study_program"])
        self.assertFalse(result["can_execute_or_validate_results"])
        self.assertTrue(checks["sap"]["ready"])
        self.assertNotIn("缺少文件页码", checks["sap"]["detail"])
        self.assertTrue(any("程序复核" in blocker for blocker in result["blockers"]))
        self.assertTrue(checks["adam_definitions"]["ready"])
        self.assertFalse(checks["variants"]["ready"])
        self.assertEqual(result["sensitivity_variants"], [])

    def test_sensitivity_readiness_does_not_combine_unrelated_adam_define_files(self):
        adsl_define = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3"><Study><MetaDataVersion>
          <ItemDef OID="IT.USUBJID" Name="USUBJID" DataType="text"/><ItemDef OID="IT.FASFL" Name="FASFL" DataType="text"/><ItemDef OID="IT.IRCEVFL" Name="IRCEVFL" DataType="text"/>
          <ItemGroupDef OID="IG.ADSL" Name="ADSL"><ItemRef ItemOID="IT.USUBJID"/><ItemRef ItemOID="IT.FASFL"/><ItemRef ItemOID="IT.IRCEVFL"/></ItemGroupDef>
        </MetaDataVersion></Study></ODM>'''
        adrs_define = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3"><Study><MetaDataVersion>
          <ItemDef OID="IT.USUBJID" Name="USUBJID" DataType="text"/><ItemDef OID="IT.PARAMCD" Name="PARAMCD" DataType="text"/><ItemDef OID="IT.RSEVAL" Name="RSEVAL" DataType="text"/><ItemDef OID="IT.AVALC" Name="AVALC" DataType="text"/>
          <ItemGroupDef OID="IG.ADRS" Name="ADRS"><ItemRef ItemOID="IT.USUBJID"/><ItemRef ItemOID="IT.PARAMCD"/><ItemRef ItemOID="IT.RSEVAL"/><ItemRef ItemOID="IT.AVALC"/></ItemGroupDef>
        </MetaDataVersion></Study></ODM>'''
        documents = [
            {"filename": "adam_v1.xml", "kind": "xml", "role": "adam_define", "text": adsl_define},
            {"filename": "adam_v2.xml", "kind": "xml", "role": "adam_define", "text": adrs_define},
        ]

        result = assess_sensitivity_readiness(documents)

        adam_check = next(check for check in result["checks"] if check["key"] == "adam_definitions")
        self.assertFalse(adam_check["ready"])
        self.assertIn("分散在不同 ADaM define.xml 文件", adam_check["detail"])

    def test_study_sensitivity_generator_creates_three_traceable_candidates(self):
        docs=self._study_sensitivity_documents()
        result=generate_study_sensitivity_programs(docs,self._study_sensitivity_payload(docs))
        self.assertEqual(len(result["programs"]),3)
        self.assertEqual(result["status"],"generated_with_blockers")
        self.assertIn("独立候选程序",result["primary_program_relationship"])
        self.assertEqual(
            [(p["population_flag"],p["bor_paramcd"],p["orr_paramcd"]) for p in result["programs"]],
            [("FASFL","BESTOR14","ORR14"),("IRCEVFL","BESTOR07","ORR07"),("IRCEVFL","BESTOR14","ORR14")],
        )
        for program in result["programs"]:
            self.assertIn("if responders=0 then lower95=0;",program["program"])
            self.assertIn("if responders=denominator then upper95=1;",program["program"])
            self.assertIn("quantile('BETA',0.025,responders,denominator-responders+1)",program["program"])
            self.assertIn("quantile('BETA',0.975,responders+1,denominator-responders)",program["program"])
            self.assertIn("work._sens_population",program["program"])
            self.assertIn("Missing",program["program"])
            self.assertIn("未运行",program["execution"])
            self.assertIn("未验证",program["validation"])
        self.assertTrue(result["programs"][0]["blockers"])
        self.assertEqual(result["programs"][0]["outputs"], ["ORR", "BOR"])
        self.assertIn("waterfall 图", result["programs"][0]["pending_outputs"])
        self.assertFalse(result["programs"][1]["blockers"])
        self.assertFalse(result["programs"][2]["blockers"])

    def test_sensitivity_readiness_allows_source_generation_without_tfl(self):
        result=assess_sensitivity_readiness(self._study_sensitivity_documents())
        self.assertTrue(result["can_generate_study_program"])
        self.assertFalse(result["can_execute_or_validate_results"])
        checks={item["key"]:item for item in result["checks"]}
        self.assertFalse(checks["tfl"]["ready"])
        self.assertFalse(checks["tfl"]["required_for_generation"])

    def test_sensitivity_readiness_accepts_previous_stage_primary_snapshot(self):
        docs=[item for item in self._study_sensitivity_documents() if item["role"]!="main_analysis_sas"]
        result=assess_sensitivity_readiness(docs, primary_program_ready=True)
        checks={item["key"]:item for item in result["checks"]}
        self.assertTrue(checks["primary_program"]["ready"])
        self.assertTrue(result["can_generate_study_program"])

    def test_sensitivity_readiness_does_not_treat_explicit_poc_template_as_primary(self):
        docs=self._study_sensitivity_documents()
        docs[-1]["text"]='/* Auto-generated PoC template. 此程序为模板，需根据实际研究调整。 */\n'
        result=assess_sensitivity_readiness(docs, primary_program_ready=True)
        check=next(item for item in result["checks"] if item["key"]=="primary_program")
        self.assertFalse(check["ready"])
        self.assertIn("PoC 模板",check["detail"])
        self.assertFalse(result["can_generate_study_program"])

    def test_standard_upload_applies_identical_checks_to_any_named_source(self):
        from poc.documents import extract_document
        from poc.sensitivity import snapshot_uploaded_primary
        docs = self._study_sensitivity_documents()
        fixture = ROOT / "examples/standard_upload_sensitivity_demo/SAMPLE_PRIMARY_ORR_CHESON_FAS.sas"
        data = fixture.read_bytes() + b"\n/* local edit */\n"
        docs[-1] = {**extract_document("renamed.sas", data), "role": "main_analysis_sas"}
        ready = assess_sensitivity_readiness(docs)
        self.assertTrue(ready["can_generate_study_program"])
        self.assertTrue(ready["test_source"])
        snapshot = snapshot_uploaded_primary(docs[-1])
        self.assertTrue(snapshot["test_source"])
        self.assertFalse(snapshot["review"]["blockers"])
        payload = self._study_sensitivity_payload(docs)
        result = generate_study_sensitivity_programs(docs, payload)
        self.assertTrue(result["test_source"])
        self.assertEqual(result["primary_program_reference"], "renamed.sas")
        self.assertEqual(len(result["programs"]), 3)
        self.assertTrue(all("SOFTWARE TEST ONLY" in item["program"] for item in result["programs"]))
        for item in result["programs"]:
            self.assertIn("strip(r.PARCAT1)='IRC肿瘤评估结果'", item["program"])
            self.assertIn(f"strip(r.PARCAT2)='{item['criterion']}'", item["program"])
            self.assertIn("ADRS.PARCAT1 沿用主分析的取值 IRC肿瘤评估结果。", item["diff_summary"])
            expected = ("ADRS.PARCAT2 从主分析的 Cheson 2007 改为 Lugano 2014。"
                        if item["criterion"] == "Lugano 2014" else
                        "ADRS.PARCAT2 沿用主分析的取值 Cheson 2007。")
            self.assertEqual([s for s in item["diff_summary"] if "ADRS.PARCAT2" in s], [expected])

        for source in (data, b"proc freq data=adam.adrs; run;"):
            docs[-1] = {**extract_document("check.sas", source + b"\n%abort cancel;"), "role": "main_analysis_sas"}
            self.assertFalse(assess_sensitivity_readiness(docs)["can_generate_study_program"])
            with self.assertRaisesRegex(ValueError, "中止"):
                generate_study_sensitivity_programs(docs, self._study_sensitivity_payload(docs))

    def test_primary_program_conditional_input_guard_is_allowed_but_no_proc_or_data_is_not(self):
        from poc.sdtm_review import primary_source_issues
        self.assertFalse(primary_source_issues(
            "/* %abort cancel; */ %if &n=0 %then %do; %abort cancel; %end; "
            "proc freq data=adam.adrs; tables orr; run;"
        ))
        self.assertTrue(primary_source_issues("libname adam '&adam_path'; options mprint;"))

    def test_orr_rejects_lugano_only_baseline_and_does_not_merge_define_versions(self):
        docs = self._study_sensitivity_documents()
        docs[-1]["text"] = "proc sql; select * from adam.adrs where paramcd='ORR14'; quit;"
        self.assertFalse(assess_sensitivity_readiness(docs)["can_generate_study_program"])
        with self.assertRaisesRegex(ValueError, "Cheson 2007"):
            generate_study_sensitivity_programs(docs,self._study_sensitivity_payload(docs))
        docs[-1]["text"] = "%let domain=adrs; data final; set sdtm.rs; paramcd='ORR07'; run; %ADaM_final(inds=final);"
        with self.assertRaisesRegex(ValueError, "用于生成 ADRS"):
            generate_study_sensitivity_programs(docs,self._study_sensitivity_payload(docs))
        docs = self._study_sensitivity_documents()
        define = docs[0]
        docs[:1] = [
            {**define, "filename":"v1.xml", "text":define["text"].replace('Name="ADSL"', 'Name="IGNORED"')},
            {**define, "filename":"v2.xml", "text":define["text"].replace('Name="ADRS"', 'Name="IGNORED"')},
        ]
        with self.assertRaisesRegex(ValueError, "同一份 ADaM"):
            generate_study_sensitivity_programs(docs,self._study_sensitivity_payload(docs))

    def test_study_requires_confirmed_specific_rule_and_exact_quote_for_each_variant(self):
        docs = self._study_sensitivity_documents()
        payload = self._study_sensitivity_payload(docs)
        headline = next(r for r in analyze_sdtm_review(docs)["rules"] if r["name"] == "敏感性分析")
        payload["confirmed_rule_ids"] = [headline["id"]]
        payload["variant_rule_ids"] = dict.fromkeys(payload["variant_rule_ids"], headline["id"])
        with self.assertRaisesRegex(ValueError, "具体条款"):
            generate_study_sensitivity_programs(docs, payload)
        specific = self._study_sensitivity_payload(docs)
        payload["confirmed_rule_ids"] += specific["confirmed_rule_ids"]
        result = generate_study_sensitivity_programs(docs, payload)
        self.assertEqual(result["confirmed_rule_ids"], sorted(specific["confirmed_rule_ids"]))
        payload = self._study_sensitivity_payload(docs)
        del payload["variant_evidence_quotes"]["cheson_ircev"]
        with self.assertRaisesRegex(ValueError, "引文"):
            generate_study_sensitivity_programs(docs, payload)
        payload = self._study_sensitivity_payload(docs)
        payload["variant_rule_ids"]["lugano_fas"] = payload["variant_rule_ids"]["lugano_ircev"]
        with self.assertRaisesRegex(ValueError, "回查"):
            generate_study_sensitivity_programs(docs, payload)

    def test_study_evidence_handles_pdf_wrapping_and_binds_all_three_quotes(self):
        docs = self._study_sensitivity_documents()
        docs[1]["kind"] = "pdf"
        docs[1]["text"] = docs[1]["text"].replace("on FAS.", "on FAS .").replace("evaluable set.", "evaluable\nset .")
        payload = self._study_sensitivity_payload(docs)
        result = generate_study_sensitivity_programs(docs, payload)
        self.assertEqual(len(result["confirmed_rule_ids"]), 3)
        for key in payload["variant_evidence_quotes"]:
            updated = self._study_sensitivity_payload(docs)
            updated["variant_evidence_quotes"][key] = updated["variant_evidence_quotes"][key].split(".")[0]
            self.assertNotEqual(result["snapshot_id"], generate_study_sensitivity_programs(docs, updated)["snapshot_id"])

    def test_standard_upload_test_source_uses_normal_readiness_route(self):
        import base64, json
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from urllib.request import Request, urlopen
        from poc.server import Handler

        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            docs=self._study_sensitivity_documents()
            fixture_path=ROOT/"examples/standard_upload_sensitivity_demo/SAMPLE_PRIMARY_ORR_CHESON_FAS.sas"
            encoded=[]
            for item in docs:
                if item["role"]=="main_analysis_sas":
                    filename=fixture_path.name
                    raw=fixture_path.read_bytes()
                    role="main_analysis_sas"
                else:
                    filename=item["filename"]
                    raw=item["text"].encode("utf-8")
                    role=item["role"]
                encoded.append({"filename":filename,"role":role,"content_base64":base64.b64encode(raw).decode("ascii")})
            body={"documents":encoded,"no_clinical_data_attested":True}
            request=Request(
                f"http://127.0.0.1:{server.server_address[1]}/api/sdtm/sensitivity-readiness",
                data=json.dumps(body).encode(),headers={"Content-Type":"application/json"},method="POST")
            with urlopen(request,timeout=5) as response:
                readiness=json.loads(response.read().decode("utf-8"))
            self.assertTrue(readiness["can_generate_study_program"])
            self.assertTrue(readiness["test_source"])
        finally:
            server.shutdown();server.server_close();thread.join(timeout=2)

    def test_study_sensitivity_uses_previous_stage_program_snapshot_without_reupload(self):
        import hashlib
        docs=[item for item in self._study_sensitivity_documents() if item["role"]!="main_analysis_sas"]
        payload=self._study_sensitivity_payload(self._study_sensitivity_documents())
        source="/* reviewed primary analysis snapshot */\nproc freq data=adam.adrs; run;\n"
        digest=hashlib.sha256(source.encode("utf-8")).hexdigest()
        payload["primary_program"]={"text":source,"snapshot_id":"primary-snapshot-1","sha256":digest}
        payload["base_program_sha256"]=digest
        result=generate_study_sensitivity_programs(docs,payload)
        self.assertEqual(result["primary_program_reference"],"primary-snapshot-1")
        self.assertEqual(result["base_program_sha256"],digest)

    def test_sensitivity_readiness_locates_each_full_sap_variant_bullet(self):
        text=(
            "[PDF 第 29 页]\n5.2.8.2. Sensitivity Analysis for Primary Efficacy Endpoint\n"
            "• ORR evaluated by IRC (Lugano 2014 criteria) on FAS. ORR, BOR, maximum\n"
            "percent tumor reduction from baseline in target lesions will be summarized\n"
            "using the same methods as described in Section 5.2.8.1;\n"
            "• ORR evaluated by IRC (Cheson 2007 criteria) on IRC efficacy evaluable set. ORR\n"
            "and BOR will be summarized using the same methods as described in Section 5.2.8.1;\n"
            "• ORR evaluated by IRC (Lugano 2014 criteria) on IRC efficacy evaluable set. ORR\n"
            "and BOR will be summarized using the same methods as described in Section 5.2.8.1.\n"
            "5.2.8.3. Secondary Efficacy Endpoints\n"
        )
        documents=[{"filename":"sap.pdf","kind":"pdf","role":"screened_rules","text":text}]
        result=assess_sensitivity_readiness(documents)
        evidence=result["variant_evidence_candidates"]
        self.assertIn("lugano_fas",evidence)
        self.assertIn("cheson_ircev",evidence)
        self.assertIn("lugano_ircev",evidence)
        self.assertIn("percent tumor reduction from baseline in target lesions will be summarized using the same methods as described in Section 5.2.8.1",evidence["lugano_fas"]["quote"])
        self.assertEqual(evidence["cheson_ircev"]["location"],"PDF 第 29 页")
        rules=analyze_sdtm_review(documents)["rules"]
        complete_bullets=[rule["text"] for rule in rules if rule["name"]=="主要疗效与应答" and rule["location"]=="PDF 物理第 29 页"]
        self.assertEqual(len(complete_bullets),3)
        self.assertTrue(all("same methods as described in Section 5.2.8.1" in rule for rule in complete_bullets))
        self.assertFalse(any("5.2.8.3. Secondary Efficacy Endpoints" in rule for rule in complete_bullets))
        for phrase in (
            "ORR evaluated by IRC (Lugano 2014 criteria) on FAS",
            "ORR evaluated by IRC (Cheson 2007 criteria) on IRC efficacy evaluable set",
            "ORR evaluated by IRC (Lugano 2014 criteria) on IRC efficacy evaluable set",
        ):
            matching=[rule for rule in rules if phrase.casefold() in rule["text"].casefold()]
            self.assertEqual(len(matching),1)
            self.assertEqual(matching[0]["name"],"主要疗效与应答")

    def test_study_sensitivity_generator_adds_tumor_outputs_only_with_full_confirmed_mapping(self):
        docs=self._study_sensitivity_documents()
        payload=self._study_sensitivity_payload(docs)
        payload["tumor_reduction"]={
            "confirmed":True,"dataset":"ADTR","parameter_variable":"PARAMCD","parameter_value":"SUMPPD",
            "percent_change_variable":"PCHG","visit_variable":"AVISIT","date_variable":"ADT",
            "assessor_variable":"TREVAL","assessor_value":"独立评估者",
            "assessor_id_variable":"TREVALID","assessor_id_value":"肿瘤学家",
            "target_group_variable":"TRGRPID","target_group_value":"靶病灶",
            "window_end_variable":"ANLENDDT",
        }
        result=generate_study_sensitivity_programs(docs,payload)
        first=result["programs"][0]
        self.assertEqual(first["status"],"候选源码已生成，待独立审阅")
        self.assertIn("work._sens_tumor",first["program"])
        self.assertIn("proc sgplot",first["program"].lower())
        self.assertIn("ANLENDDT",first["program"])
        self.assertFalse(first["blockers"])

    def test_study_sensitivity_generator_blocks_unconfirmed_or_stale_inputs(self):
        docs=self._study_sensitivity_documents()
        payload=self._study_sensitivity_payload(docs)
        payload["common"]["response_confirmed"]=False
        with self.assertRaisesRegex(ValueError,"ORR、BOR"):
            generate_study_sensitivity_programs(docs,payload)
        payload=self._study_sensitivity_payload(docs)
        payload["base_program_sha256"]="0"*64
        with self.assertRaisesRegex(ValueError,"SHA-256"):
            generate_study_sensitivity_programs(docs,payload)
        payload=self._study_sensitivity_payload(docs)
        payload["confirmed_rule_ids"]=[]
        with self.assertRaisesRegex(ValueError,"确认本研究的敏感性分析"):
            generate_study_sensitivity_programs(docs,payload)
        payload=self._study_sensitivity_payload(docs)
        payload["variant_evidence_quotes"]["lugano_fas"]=payload["variant_evidence_quotes"]["cheson_ircev"]
        with self.assertRaisesRegex(ValueError,"必须同时明确包含"):
            generate_study_sensitivity_programs(docs,payload)

    def test_study_sensitivity_generator_blocks_missing_primary_or_define_fields(self):
        docs=self._study_sensitivity_documents()
        docs=[doc for doc in docs if doc["role"]!="main_analysis_sas"]
        with self.assertRaisesRegex(ValueError,"程序复核"):
            generate_study_sensitivity_programs(docs,self._study_sensitivity_payload(self._study_sensitivity_documents()))

        docs=self._study_sensitivity_documents()
        define=docs[0]["text"].replace('Name="IRCEVFL"','Name="IRCEVFL_missing"')
        docs[0]["text"]=define
        with self.assertRaisesRegex(ValueError,"ADSL.IRCEVFL"):
            generate_study_sensitivity_programs(docs,self._study_sensitivity_payload(self._study_sensitivity_documents()))

    def test_server_study_sensitivity_route_requires_attestation_and_returns_three_candidates(self):
        import base64, hashlib, json
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from urllib.error import HTTPError
        from urllib.request import Request, urlopen
        from poc.server import Handler

        server=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            docs=self._study_sensitivity_documents()
            body=self._study_sensitivity_payload(docs)
            body["no_clinical_data_attested"]=True
            encoded=[]
            for item in docs:
                raw=item["text"].encode("utf-8")
                encoded.append({"filename":item["filename"],"role":item["role"],"content_base64":base64.b64encode(raw).decode("ascii")})
                if item["role"]=="main_analysis_sas":
                    body["base_program_sha256"]=hashlib.sha256(raw).hexdigest()
            body["documents"]=encoded
            request=Request(f"http://127.0.0.1:{server.server_address[1]}/api/sdtm/generate-study-sensitivity",data=json.dumps(body).encode(),headers={"Content-Type":"application/json"},method="POST")
            with urlopen(request,timeout=5) as response:
                result=json.loads(response.read().decode("utf-8"))
            self.assertEqual(len(result["programs"]),3)
            self.assertEqual(result["execution"],"所有程序均未运行。")

            body["no_clinical_data_attested"]=False
            blocked=Request(f"http://127.0.0.1:{server.server_address[1]}/api/sdtm/generate-study-sensitivity",data=json.dumps(body).encode(),headers={"Content-Type":"application/json"},method="POST")
            with self.assertRaises(HTTPError) as error:
                urlopen(blocked,timeout=5)
            self.assertEqual(error.exception.code,400)
        finally:
            server.shutdown();server.server_close();thread.join(timeout=2)

    def test_sdtm_poc_rejects_clinical_csv_and_embedded_sas_records(self):
        with self.assertRaisesRegex(ValueError, "不接收临床数据"):
            analyze_sdtm_review([{"filename": "adam.csv", "kind": "csv", "text": "USUBJID,AGE\nP001,39", "role": "adam_define"}])
        docs = self._sdtm_documents()
        docs[3]["text"] += "\ndatalines;\nP001,39;\n"
        with self.assertRaisesRegex(ValueError, "内嵌临床记录"):
            analyze_sdtm_review(docs)

    def test_sdtm_poc_allows_symbolic_inline_lookup_but_rejects_subject_rows(self):
        docs = self._sdtm_documents()
        docs[3]["kind"] = "txt"
        result = analyze_sdtm_review(docs)
        self.assertTrue(result["applicant_program"]["steps"])

        docs = self._sdtm_documents()
        docs[3]["text"] = '''data lookup;\n  input paramcd $ out_paramcd $;\n  cards;\nHGB HGBL\nWBC WBCH\n;\nrun;'''
        result = analyze_sdtm_review(docs)
        self.assertTrue(result["applicant_program"]["steps"])

        docs[3]["text"] = '''data records;\n  input usubjid $ aval;\n  datalines;\nSUBJ-001 12.4\n;\nrun;'''
        with self.assertRaisesRegex(ValueError, "内嵌临床记录"):
            analyze_sdtm_review(docs)

        docs[3]["kind"] = "txt"
        with self.assertRaisesRegex(ValueError, "内嵌临床记录"):
            analyze_sdtm_review(docs)

    def test_define_xml_parses_dataset_and_variables(self):
        xml = (ROOT / "examples/synthetic/define_adam.xml").read_text()
        parsed = parse_define_xml(xml)
        self.assertEqual(parsed["datasets"][0]["name"], "ADSL")
        self.assertIn("USUBJID", parsed["datasets"][0]["variables"])
        self.assertEqual(parsed["variable_count"], 5)

    def test_define_xml_reads_prefixed_def_origin_text(self):
        xml = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3" xmlns:def="http://www.cdisc.org/ns/def/v2.1">
          <Study><MetaDataVersion>
            <ItemDef OID="I.AGE" Name="AGE" DataType="integer"/>
            <ItemDef OID="I.AGE.A" Name="AGE" DataType="integer">
              <def:Origin Type="Predecessor"><def:Description><TranslatedText>DM.AGE</TranslatedText></def:Description></def:Origin>
            </ItemDef>
            <ItemGroupDef OID="G.DM" Name="DM"><ItemRef ItemOID="I.AGE"/></ItemGroupDef>
            <ItemGroupDef OID="G.ADSL" Name="ADSL"><ItemRef ItemOID="I.AGE.A"/></ItemGroupDef>
          </MetaDataVersion></Study></ODM>'''
        parsed = parse_define_xml(xml, role="adam_define")
        target = next(item for item in parsed["variables"] if item["dataset"] == "ADSL")
        self.assertEqual(target["origin_text"], "DM.AGE")
        self.assertEqual(target["explicit_source_refs"], [{"dataset": "DM", "variable": "AGE", "basis": "DM.AGE"}])

    def test_rules_remain_unapproved(self):
        rules = propose_rules([{"text": "SAP：全分析集包括所有随机受试者。"}])
        self.assertTrue(any(r["id"] == "analysis_population" and "全分析集" in r["evidence"] for r in rules))
        self.assertTrue(all(r["status"] == "待人工确认" for r in rules))

    def test_rule_candidate_keeps_its_source_file(self):
        from poc.documents import extract_document
        path = ROOT / "examples/synthetic/sap_excerpt.txt"
        document = extract_document(path.name, path.read_bytes())
        rules = propose_rules([document])
        population = next(rule for rule in rules if rule["id"] == "analysis_population")
        baseline = next(rule for rule in rules if rule["id"] == "baseline")
        self.assertEqual(population["source"], path.name)
        self.assertIn("FAS", population["evidence"])
        self.assertEqual(baseline["source"], path.name)

    def test_sdtm_rule_candidates_filter_noise_and_keep_pdf_page(self):
        result = analyze_sdtm_review([
            {"filename": "sdtm.xml", "kind": "xml", "role": "sdtm_define", "text": self.SDTM_DEFINE},
            {"filename": "adam.xml", "kind": "xml", "role": "adam_define", "text": self.ADAM_DEFINE},
            {"filename": "study.pdf", "kind": "pdf", "role": "screened_rules", "text": "[PDF 第 7 页]\nConfidential Page 21 of 59\nordinary page footer\nBaseline is the last non-missing assessment before first dose.\n[PDF 第 8 页]\nOnly TEAE will be summarized by SOC and PT."},
            {"filename": "applicant.sas", "kind": "sas", "role": "applicant_sas", "text": "data x; set sdtm.dm; run;"},
        ])
        self.assertEqual(len(result["rules"]), 4)
        self.assertIn("PDF 物理第 7 页", result["rules"][0]["location"])
        self.assertEqual(result["rules"][0]["name"], "基线与访视")
        self.assertEqual(result["rules"][3]["name"], "安全性与不良事件")

    def test_generation_requires_confirmation_and_valid_mapping(self):
        mapping = {"population_flag": "FASFL", "population_value": "Y", "treatment": "TRTAN", "subject": "USUBJID", "age": "AGE", "sex": "SEX"}
        with self.assertRaises(ValueError):
            generate_sas("baseline", "ADSL", mapping, False)
        code = generate_sas("baseline", "ADSL", mapping, True)
        self.assertIn("NOT VALIDATED", code)
        self.assertIn("proc means", code.lower())
        self.assertIn("FASFL", code)
        self.assertIn("_duplicate_subjects", code)
        with self.assertRaises(ValueError):
            generate_sas("baseline", "ADSL; proc delete", mapping, True)
        with self.assertRaises(ValueError):
            generate_sas("baseline", "ADAM.ADSL;proc delete", mapping, True)

    def test_xml_upload_preserves_markup_for_define_parser(self):
        from poc.documents import extract_document
        xml = (ROOT / "examples/synthetic/define_adam.xml").read_bytes()
        extracted = extract_document("define_adam.xml", xml)
        parsed = parse_define_xml(extracted["text"])
        self.assertEqual(parsed["variable_count"], 5)

    def test_large_define_xml_is_not_truncated_before_parsing(self):
        from poc.documents import extract_document
        padding = "x" * 500_100
        xml = f'''<ODM><Study><MetaDataVersion>
          <ItemDef OID="I.USUBJID" Name="USUBJID" DataType="text"><Description><TranslatedText>{padding}</TranslatedText></Description></ItemDef>
          <ItemGroupDef OID="G.ADSL" Name="ADSL"><ItemRef ItemOID="I.USUBJID"/></ItemGroupDef>
        </MetaDataVersion></Study></ODM>'''.encode()
        extracted = extract_document("large_define.xml", xml)
        parsed = parse_define_xml(extracted["text"])
        self.assertEqual(parsed["variable_count"], 1)
        self.assertNotIn("文本已截断", extracted["text"])

    def test_csv_comparison_uses_keys_not_row_order(self):
        ref = "PARAM,MEAN\nA,1.0\nB,2.0\n"
        candidate = "PARAM,MEAN\nB,2.0\nA,1.000000001\n"
        result = compare_csv(ref, candidate, ["PARAM"], ["MEAN"], 1e-8)
        self.assertTrue(result["passed"])
        candidate = "PARAM,MEAN\nA,1.1\nB,2.0\n"
        result = compare_csv(ref, candidate, ["PARAM"], ["MEAN"], 1e-8)
        self.assertFalse(result["passed"])

    def test_duplicate_keys_and_log_errors_are_detected(self):
        with self.assertRaises(ValueError):
            compare_csv("ID,X\n1,2\n1,3\n", "ID,X\n1,2\n", ["ID"], ["X"])
        result = inspect_sas_log("NOTE: step complete\nERROR: variable X not found.\nWARNING: missing values")
        self.assertEqual(result["error_count"], 1)
        self.assertFalse(result["passed"])

    def test_sas_risk_scan_is_explicitly_advisory(self):
        risks = parse_sas_risks("if A=1 then B=7;\n%include 'macros.sas';")
        self.assertGreaterEqual(len(risks), 2)

    def test_review_agent_runs_tools_and_keeps_human_approval_gate(self):
        from poc.documents import extract_document
        define_path = ROOT / "examples/synthetic/define_adam.xml"
        sap_path = ROOT / "examples/synthetic/sap_excerpt.txt"
        documents = [
            extract_document(define_path.name, define_path.read_bytes()),
            extract_document(sap_path.name, sap_path.read_bytes()),
            extract_document("applicant.sas", b"data work.check; set ADSL; if AGE=18 then AGEGR1=1; run;"),
        ]
        result = run_review_agent(documents, "baseline")
        tools = {entry["tool"] for entry in result["tool_trace"]}
        expected = {"extract_rule_evidence", "inspect_define_xml", "scan_applicant_sas", "trace_candidate_dependencies", "suggest_variable_mapping", "evaluate_readiness"}
        self.assertEqual(result["status"], "ready_for_human_review")
        self.assertTrue(expected.issubset(tools))
        self.assertTrue(result["sas_risks"])
        self.assertTrue(all(rule["status"] == "待人工确认" for rule in result["rules"]))
        self.assertTrue(result["human_review_required"])
        self.assertFalse(result["sas_generation_allowed"])
        self.assertEqual(result["analysis"]["define"]["variable_count"], 5)

    def test_review_agent_blocks_missing_define_and_missing_sas(self):
        from poc.documents import extract_document
        sap_path = ROOT / "examples/synthetic/sap_excerpt.txt"
        result = run_review_agent([extract_document(sap_path.name, sap_path.read_bytes())], "baseline")
        self.assertEqual(result["status"], "blocked")
        self.assertTrue(any("define.xml" in blocker for blocker in result["blockers"]))
        self.assertTrue(any("申请人 SAS" in blocker for blocker in result["blockers"]))
        self.assertTrue(all(item["candidate"] is None for item in result["mapping_suggestions"]))

    def test_review_agent_does_not_confuse_censoring_and_event_flags(self):
        define = {"variables": [
            {"dataset": "ADTTE", "variable": "CNSR", "label": "Censoring indicator"},
            {"dataset": "ADTTE", "variable": "AVAL", "label": "Analysis value"},
        ]}
        by_role = {item["role"]: item for item in ReviewAgent._mapping_suggestions(define, "km")}
        self.assertIsNone(by_role["event"]["candidate"])
        self.assertEqual(by_role["time"]["candidate"], "AVAL")

    def test_variable_trace_without_evidence_is_not_reported_as_consistent(self):
        from poc.variable_tracer import VariableTracer

        result = VariableTracer().trace_variable(
            target_variable="AVALC",
            target_dataset="ADRS",
            steps=[],
            lineage={"nodes": [], "edges": [], "unresolved": []},
            rules=[],
        )

        self.assertEqual(result["consistency"]["overall_status"], "insufficient_evidence")
        self.assertEqual(result["consistency"]["consistent_count"], 0)
        self.assertEqual(result["consistency"]["unknown_count"], 1)

    def test_variable_trace_uses_only_assignments_for_the_selected_target(self):
        from poc.variable_tracer import VariableTracer

        result = VariableTracer().trace_variable(
            target_variable="AVAL",
            target_dataset="ADTR",
            steps=[{
                "reads": ["TR"],
                "writes": ["ADTR"],
                "source": "data ADTR; set TR; AVALC = TRSTRESC; AVAL = TRSTRESN; run;",
            }],
            lineage={"nodes": [], "edges": [
                {
                    "from": "SDTM@v1.TR.TRSTRESN",
                    "to": "ADaM@v1.ADTR.AVAL",
                },
                {
                    "from": "SDTM@v1.TR.TRSTRESC",
                    "to": "ADaM@v1.ADTR.AVALC",
                },
            ], "unresolved": []},
            rules=[],
        )

        self.assertEqual(result["sdtm_sources"], ["TR.TRSTRESN"])
        target = result["trace_chain"][0]["variables"][0]
        self.assertEqual(target["consistency_with_define"], "consistent")

    def test_model_rule_quote_must_match_uploaded_source(self):
        import tempfile
        from unittest.mock import patch
        from poc.documents import extract_document
        from poc.ai_traceability import AITraceabilityManager
        sap_path = ROOT / "examples/synthetic/sap_excerpt.txt"
        define_path = ROOT / "examples/synthetic/define_adam.xml"
        documents = [
            extract_document(define_path.name, define_path.read_bytes()),
            extract_document(sap_path.name, sap_path.read_bytes()),
            extract_document("applicant.sas", b"data x; set ADSL; run;"),
        ]
        answer = {"model": "test-model", "request_id": "synthetic-provider-id", "provider_status_code": 200, "candidates": [
            {"name": "可定位规则", "source": sap_path.name, "evidence": "全分析集（FAS）定义为随机后至少接受一次研究治疗的受试者。", "question": "确认"},
            {"name": "无效引文", "source": sap_path.name, "evidence": "SAP 中并不存在的规则。", "question": "确认"},
        ]}
        with tempfile.TemporaryDirectory() as directory:
            tracer = AITraceabilityManager(directory)
            with patch.dict("os.environ", {"LLM_MODEL": "test-model", "LLM_API_KEY": "test-key"}), patch("poc.agent.get_tracer", return_value=tracer), patch("poc.agent.review_with_model", return_value=answer) as review:
                result = run_review_agent(documents, "baseline", use_model=True, model_source_indices=[1])
        self.assertEqual([doc["filename"] for doc in review.call_args.args[0]], [sap_path.name])
        self.assertTrue(result["model_candidates"][0]["evidence_verified"])
        self.assertFalse(result["model_candidates"][1]["evidence_verified"])
        self.assertIn("未能在所列原文件", result["model_candidates"][1]["evidence"])
        self.assertTrue(result["model_invocation_id"])
        manifest = tracer.get_manifest(result["model_invocation_id"]).to_dict()
        self.assertTrue(manifest["execution"]["success"])
        self.assertEqual(manifest["task_type"], "rule_extraction")
        self.assertEqual(manifest["output"]["result"]["candidates"], result["model_candidates"])
        self.assertEqual(manifest["prompt"]["full_prompt_sha256"], result["model_prompt_sha256"])
        self.assertEqual(manifest["input_materials"][0]["sha256"], documents[1]["sha256"])
        self.assertEqual(manifest["execution"]["provider_status_code"], 200)
        self.assertEqual(manifest["execution"]["provider_request_id"], "synthetic-provider-id")

    def test_model_task_inputs_include_only_allowed_materials(self):
        from unittest.mock import patch
        from poc.llm import _prepare_request

        documents = [
            {"filename": "rules.txt", "kind": "txt", "role": "screened_rules", "text": "按安全集计算分母。"},
            {"filename": "analysis.sas", "kind": "sas", "role": "applicant_sas", "text": "data x; set adsl; run;"},
            {"filename": "define.xml", "kind": "xml", "role": "adam_define", "text": "<ODM />"},
        ]
        with patch.dict("os.environ", {"LLM_MODEL": "test-model", "LLM_API_KEY": "test-key"}):
            rules_payload, _ = _prepare_request(documents, "rule_candidates")
            sas_payload, _ = _prepare_request(documents, "sas_explanation")
            comparison_payload, _ = _prepare_request(documents, "rule_code_comparison")

        rules_user_text = rules_payload["messages"][1]["content"]
        sas_user_text = sas_payload["messages"][1]["content"]
        comparison_user_text = comparison_payload["messages"][1]["content"]
        self.assertIn("rules.txt", rules_user_text)
        self.assertNotIn("analysis.sas", rules_user_text)
        self.assertNotIn("define.xml", rules_user_text)
        self.assertIn("analysis.sas", sas_user_text)
        self.assertNotIn("rules.txt", sas_user_text)
        self.assertNotIn("define.xml", sas_user_text)
        self.assertIn("rules.txt", comparison_user_text)
        self.assertIn("analysis.sas", comparison_user_text)
        self.assertNotIn("define.xml", comparison_user_text)
        self.assertEqual(rules_payload["max_tokens"], 2048)
        self.assertEqual(sas_payload["max_tokens"], 1024)
        self.assertEqual(comparison_payload["max_tokens"], 3072)

    def test_model_client_does_not_repeat_ambiguous_timeout_requests(self):
        from unittest.mock import patch
        import socket
        import urllib.error
        from poc.llm import ModelServiceError, review_with_model

        document = {"filename": "rules.txt", "kind": "txt", "role": "screened_rules", "text": "合成测试规则。"}
        timeout_errors = [
            TimeoutError("test timeout"),
            urllib.error.URLError(socket.timeout("test read timeout")),
        ]
        for timeout_error in timeout_errors:
            with self.subTest(error=type(timeout_error).__name__), \
                    patch.dict("os.environ", {"LLM_MODEL": "test-model", "LLM_API_KEY": "test-key"}), \
                    patch("poc.llm.urllib.request.urlopen", side_effect=timeout_error) as request:
                with self.assertRaisesRegex(ModelServiceError, "模型服务超时"):
                    review_with_model([document], task="rule_candidates")
                self.assertEqual(request.call_count, 1)

    def test_agent_model_sas_explanation_and_rule_code_comparison(self):
        import tempfile
        from unittest.mock import patch
        from poc.ai_traceability import AITraceabilityManager
        from poc.documents import extract_document

        rule_path = ROOT / "examples/synthetic/sap_excerpt.txt"
        sas_path = ROOT / "examples/synthetic/applicant_baseline.sas"
        define_path = ROOT / "examples/synthetic/define_adam.xml"
        documents = [
            extract_document(define_path.name, define_path.read_bytes()),
            extract_document(rule_path.name, rule_path.read_bytes()),
            extract_document(sas_path.name, sas_path.read_bytes()),
        ]
        with tempfile.TemporaryDirectory() as directory:
            tracer = AITraceabilityManager(directory)
            with patch.dict("os.environ", {"LLM_MODEL": "test-model", "LLM_API_KEY": "test-key"}), \
                    patch("poc.agent.get_tracer", return_value=tracer), \
                    patch("poc.agent.review_with_model", return_value={"explanations": [{
                        "source": sas_path.name,
                        "quote": "where FASFL = 'Y';",
                        "operation": "按 FASFL 筛选",
                        "interpretation": "只保留全分析集标志为 Y 的记录",
                        "question": "核对 SAP 对分析集的定义",
                    }]}) as review:
                explanation = run_review_agent(
                    documents, "baseline", use_model=True,
                    model_source_indices=[2], model_task="sas_explanation",
                )
            self.assertIn("where FASFL = 'Y';", review.call_args.args[0][0]["text"])
            self.assertEqual(explanation["model_status"], "succeeded")
            self.assertTrue(explanation["model_explanations"][0]["evidence_verified"])
            explanation_manifest = tracer.get_manifest(explanation["model_invocation_id"]).to_dict()
            self.assertEqual(explanation_manifest["task_type"], "sas_explanation")
            self.assertEqual(explanation_manifest["input_materials"][0]["role"], "applicant_sas")

            with patch.dict("os.environ", {"LLM_MODEL": "test-model", "LLM_API_KEY": "test-key"}), \
                    patch("poc.agent.get_tracer", return_value=tracer), patch("poc.agent.review_with_model", return_value={"comparisons": [{
                "rule_source": rule_path.name,
                "rule_quote": "主要疗效按随机分组进行分析",
                "sas_source": sas_path.name,
                "sas_quote": "class TRTAN;",
                "candidate_assessment": "insufficient_evidence",
                "question": "核对实际分析集与分组规则",
            }]}) as review:
                comparison = run_review_agent(
                    documents, "baseline", use_model=True,
                    model_source_indices=[1, 2], model_task="rule_code_comparison",
                )
            sent_names = {item["filename"] for item in review.call_args.args[0]}
            self.assertEqual(sent_names, {rule_path.name, sas_path.name})
            self.assertEqual(comparison["model_status"], "succeeded")
            self.assertTrue(comparison["model_comparisons"][0]["evidence_verified"])
            comparison_manifest = tracer.get_manifest(comparison["model_invocation_id"]).to_dict()
            self.assertEqual(comparison_manifest["task_type"], "rule_comparison")
            self.assertEqual(len(comparison_manifest["input_materials"]), 2)

    def test_model_is_not_called_without_explicit_source_selection(self):
        from unittest.mock import patch
        from poc.documents import extract_document
        sap_path = ROOT / "examples/synthetic/sap_excerpt.txt"
        define_path = ROOT / "examples/synthetic/define_adam.xml"
        documents = [extract_document(define_path.name, define_path.read_bytes()), extract_document(sap_path.name, sap_path.read_bytes()), extract_document("applicant.sas", b"data x; set ADSL; run;")]
        with patch("poc.agent.review_with_model") as review:
            result = run_review_agent(documents, "baseline", use_model=True)
        review.assert_not_called()
        self.assertEqual(result["model_status"], "selection_required")
        self.assertFalse(result["model_request_attempted"])
        self.assertIn("尚未选择允许发送的材料", result["model_errors"][0])
        self.assertIn("未向外部模型发送材料", result["analysis"]["privacy"])
        self.assertFalse(any("模型辅助不可用" in blocker for blocker in result["blockers"]))

    def test_rule_code_comparison_requires_both_material_roles_without_calling_model(self):
        from unittest.mock import patch
        from poc.documents import extract_document

        sap_path = ROOT / "examples/synthetic/sap_excerpt.txt"
        define_path = ROOT / "examples/synthetic/define_adam.xml"
        sas_path = ROOT / "examples/synthetic/applicant_baseline.sas"
        documents = [
            extract_document(define_path.name, define_path.read_bytes()),
            extract_document(sap_path.name, sap_path.read_bytes()),
            extract_document(sas_path.name, sas_path.read_bytes()),
        ]

        for selected_indices, missing_role in (([1], "SAS 源码"), ([2], "SAP / 规则材料")):
            with self.subTest(missing_role=missing_role), patch("poc.agent.review_with_model") as review:
                result = run_review_agent(
                    documents,
                    "baseline",
                    use_model=True,
                    model_source_indices=selected_indices,
                    model_task="rule_code_comparison",
                )

            review.assert_not_called()
            self.assertEqual(result["model_status"], "selection_required")
            self.assertFalse(result["model_request_attempted"])
            self.assertIsNone(result["model_invocation_id"])
            self.assertIn(missing_role, result["model_errors"][0])
            model_trace = next(item for item in result["tool_trace"] if item["tool"] == "optional_model_rule_review")
            self.assertEqual(model_trace["status"], "skipped")
            self.assertIn("未向模型服务发送材料", model_trace["summary"])
            self.assertIn("未向外部模型发送材料", result["analysis"]["privacy"])
            self.assertFalse(any("模型辅助不可用" in blocker for blocker in result["blockers"]))

    def test_invalid_model_selection_is_not_reported_as_provider_failure(self):
        from unittest.mock import patch
        from poc.documents import extract_document

        sap_path = ROOT / "examples/synthetic/sap_excerpt.txt"
        sas_path = ROOT / "examples/synthetic/applicant_baseline.sas"
        documents = [
            extract_document(sap_path.name, sap_path.read_bytes()),
            extract_document(sas_path.name, sas_path.read_bytes()),
        ]
        documents[0]["role"] = "screened_rules"
        documents[1]["role"] = "applicant_sas"

        with patch("poc.agent.review_with_model") as review:
            result = run_review_agent(
                documents,
                "baseline",
                use_model=True,
                model_source_indices=[1],
                model_task="rule_candidates",
            )

        review.assert_not_called()
        self.assertEqual(result["model_status"], "invalid_selection")
        self.assertFalse(result["model_request_attempted"])
        self.assertIsNone(result["model_invocation_id"])
        self.assertIn("未向模型服务发送材料", result["model_errors"][0])

    def test_actual_provider_failure_is_labeled_as_a_model_request_failure(self):
        import tempfile
        from unittest.mock import patch
        from poc.ai_traceability import AITraceabilityManager
        from poc.documents import extract_document
        from poc.llm import ModelServiceError

        sap_path = ROOT / "examples/synthetic/sap_excerpt.txt"
        define_path = ROOT / "examples/synthetic/define_adam.xml"
        documents = [
            extract_document(define_path.name, define_path.read_bytes()),
            extract_document(sap_path.name, sap_path.read_bytes()),
        ]
        documents[1]["role"] = "screened_rules"
        with tempfile.TemporaryDirectory() as directory:
            tracer = AITraceabilityManager(directory)
            with patch.dict("os.environ", {"LLM_MODEL": "test-model", "LLM_API_KEY": "test-key"}), \
                    patch("poc.agent.get_tracer", return_value=tracer), \
                    patch("poc.agent.review_with_model", side_effect=ModelServiceError("模型服务超时；未采纳模型结果")):
                result = run_review_agent(
                    documents,
                    "baseline",
                    use_model=True,
                    model_source_indices=[1],
                    model_task="rule_candidates",
                )

            manifest = tracer.get_manifest(result["model_invocation_id"]).to_dict()

        self.assertEqual(result["model_status"], "failed")
        self.assertTrue(result["model_request_attempted"])
        self.assertIn("已尝试连接模型服务", result["analysis"]["privacy"])
        self.assertEqual(manifest["execution"]["success"], False)
        self.assertIn("模型请求失败", next(item["summary"] for item in result["tool_trace"] if item["tool"] == "optional_model_rule_review"))

    def test_review_agent_uses_adam_define_and_scans_txt_sas_by_role(self):
        documents = self._sdtm_documents()
        documents[-1]["kind"] = "txt"

        result = run_review_agent(documents, "baseline")

        self.assertEqual({item["dataset"] for item in result["analysis"]["define"]["variables"]}, {"ADSL"})
        self.assertTrue(result["sas_risks"])
        age_mapping = next(item for item in result["mapping_suggestions"] if item["role"] == "age")
        self.assertEqual(age_mapping["candidate"], "AGE")

    def test_model_cannot_receive_sas_txt_as_rule_material(self):
        from unittest.mock import patch

        documents = self._sdtm_documents()
        documents[-1]["kind"] = "txt"
        with patch("poc.agent.review_with_model") as review:
            result = run_review_agent(documents, "baseline", use_model=True, model_source_indices=[3])

        review.assert_not_called()
        self.assertEqual(result["model_status"], "invalid_selection")
        self.assertFalse(result["model_request_attempted"])
        self.assertIn("未向模型服务发送材料", result["model_errors"][0])

    def test_server_unifies_legacy_page_route_and_requires_agent_attestation(self):
        import base64
        import json
        from http.server import ThreadingHTTPServer
        from threading import Thread
        from urllib.error import HTTPError
        from urllib.request import HTTPRedirectHandler, Request, build_opener
        from poc.server import Handler

        class NoRedirectHandler(HTTPRedirectHandler):
            def redirect_request(self, request, response, code, message, headers, new_url):
                return None

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            opener = build_opener(NoRedirectHandler())
            try:
                opener.open(base_url + "/index.html", timeout=2)
                self.fail("legacy page should redirect to the unified Zhihang page")
            except HTTPError as response:
                self.assertEqual(response.code, 302)
                self.assertEqual(response.headers.get("Location"), "/")

            request = Request(
                base_url + "/api/agent-review",
                data=json.dumps({"documents": [], "task": "baseline"}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as context:
                opener.open(request, timeout=2)
            self.assertEqual(context.exception.code, 400)
            self.assertIn("请确认", context.exception.read().decode("utf-8"))

            materials = [
                ("define_adam.xml", "adam_define"),
                ("sap_excerpt.txt", "screened_rules"),
                ("applicant_sdtm_adam.sas", "applicant_sas"),
            ]
            documents = []
            for filename, role in materials:
                contents = (ROOT / "examples/synthetic" / filename).read_bytes()
                documents.append({
                    "filename": filename,
                    "role": role,
                    "content_base64": base64.b64encode(contents).decode("ascii"),
                })
            request = Request(
                base_url + "/api/agent-review",
                data=json.dumps({
                    "documents": documents,
                    "task": "baseline",
                    "use_model": False,
                    "model_source_indices": [],
                    "no_clinical_data_attested": True,
                }).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(request, timeout=5) as response:
                result = json.loads(response.read().decode("utf-8"))
            self.assertEqual(result["agent"], "统计审评编排 Agent")
            self.assertTrue(result["human_review_required"])
            self.assertFalse(result["sas_generation_allowed"])

            with opener.open(base_url + "/api/experiment/lineage", timeout=5) as response:
                lineage_snapshot = json.loads(response.read().decode("utf-8"))
            self.assertEqual(len(lineage_snapshot["lineage"]["edges"]), 926)
            self.assertEqual(len(lineage_snapshot["lineage"]["unresolved"]), 407)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_completed_lineage_snapshot_matches_saved_experiment_counts(self):
        from poc.server import _completed_lineage_snapshot

        snapshot = _completed_lineage_snapshot()

        self.assertEqual(snapshot["run_id"], "20261127")
        self.assertEqual(snapshot["summary"]["lineage_edges"], 926)
        self.assertEqual(snapshot["summary"]["lineage_unresolved"], 407)
        self.assertEqual(len(snapshot["lineage"]["edges"]), 926)
        self.assertEqual(len(snapshot["lineage"]["unresolved"]), 407)
        self.assertEqual(snapshot["lineage"]["edges"][0]["status"], "define.xml 明示来源")

    def test_baseline_demographic_task_requires_population_and_age_definition(self):
        from poc.sdtm_review import _analysis_program

        fields = ["FASFL", "TRT01P", "USUBJID", "AGE", "SEX"]
        mappings = [
            {"target_dataset": "ADSL", "target_variable": variable}
            for variable in fields
        ]
        payload = {
            "analysis_task": "baseline",
            "analysis_rule_ids": ["RULE-POP", "RULE-AGE"],
            "confirmed_rule_ids": ["RULE-POP", "RULE-AGE"],
            "analysis_mapping": {
                "dataset": "ADSL",
                "population_flag": "FASFL",
                "population_value": "Y",
                "treatment": "TRT01P",
                "subject": "USUBJID",
                "age": "AGE",
                "sex": "SEX",
            },
        }
        code, issues = _analysis_program(
            payload,
            mappings,
            [
                {"id": "RULE-POP", "name": "分析集"},
                {"id": "RULE-AGE", "name": "人口学变量定义"},
            ],
        )

        self.assertIn("proc means", code.lower())
        self.assertIn("proc freq", code.lower())
        self.assertEqual(issues, [])
        with self.assertRaisesRegex(ValueError, "人口学变量定义"):
            _analysis_program(
                {
                    **payload,
                    "analysis_rule_ids": ["RULE-POP", "RULE-DOSE"],
                    "confirmed_rule_ids": ["RULE-POP", "RULE-DOSE"],
                },
                mappings,
                [
                    {"id": "RULE-POP", "name": "分析集"},
                    {"id": "RULE-DOSE", "name": "治疗与给药日期"},
                ],
            )

    def test_rule_candidates_extract_age_formula_as_demographic_rule(self):
        from poc.sdtm_review import _rule_candidates

        rules = _rule_candidates([{
            "filename": "SAP.pdf",
            "kind": "pdf",
            "role": "screened_rules",
            "text": "[PDF 第 22 页]\nAge = (Date of Informed Consent (YYYY-MM) - Date of Birth (YYYY-MM))/12 (rounded down).",
        }])

        self.assertEqual(len(rules), 1)
        self.assertEqual(rules[0]["name"], "人口学变量定义")
        self.assertEqual(rules[0]["location"], "PDF 物理第 22 页")

    def test_existing_adam_analysis_does_not_require_derived_flags_to_be_sdtm_mapped(self):
        adam_xml = '''<ODM xmlns="http://www.cdisc.org/ns/odm/v1.3"><Study><MetaDataVersion>
          <ItemDef OID="I.FASFL" Name="FASFL" DataType="text"><Description><TranslatedText>Full analysis set flag</TranslatedText></Description></ItemDef>
          <ItemDef OID="I.TRT01P" Name="TRT01P" DataType="text"><Description><TranslatedText>Planned treatment</TranslatedText></Description></ItemDef>
          <ItemDef OID="I.USUBJID" Name="USUBJID" DataType="text"><Description><TranslatedText>Unique subject identifier</TranslatedText></Description></ItemDef>
          <ItemDef OID="I.AGE" Name="AGE" DataType="integer"><Description><TranslatedText>Age</TranslatedText></Description></ItemDef>
          <ItemDef OID="I.SEX" Name="SEX" DataType="text"><Description><TranslatedText>Sex</TranslatedText></Description></ItemDef>
          <ItemGroupDef OID="G.ADSL" Name="ADSL"><ItemRef ItemOID="I.FASFL"/><ItemRef ItemOID="I.TRT01P"/><ItemRef ItemOID="I.USUBJID"/><ItemRef ItemOID="I.AGE"/><ItemRef ItemOID="I.SEX"/></ItemGroupDef>
        </MetaDataVersion></Study></ODM>'''
        documents = [
            {"filename": "adam_define.xml", "kind": "xml", "role": "adam_define", "text": adam_xml},
            {"filename": "sap.txt", "kind": "txt", "role": "screened_rules", "text": "Full analysis set (FAS) is used.\nAge = (Date of Informed Consent (YYYY-MM) - Date of Birth (YYYY-MM))/12 (rounded down)."},
        ]
        analysis = analyze_sdtm_review(documents)
        rule_ids = [rule["id"] for rule in analysis["rules"]]
        payload = {
            "analysis_task": "baseline",
            "confirmed_rule_ids": rule_ids,
            "analysis_rule_ids": rule_ids,
            "analysis_mapping": {
                "dataset": "ADSL",
                "population_flag": "FASFL",
                "population_value": "Y",
                "treatment": "TRT01P",
                "subject": "USUBJID",
                "age": "AGE",
                "sex": "SEX",
            },
        }

        result = generate_existing_adam_analysis_program(documents, payload)

        self.assertEqual(result["generation_mode"], "existing_adam_analysis_only")
        self.assertIn("set adam.ADSL", result["program"])
        self.assertNotIn("data adam.ADSL;", result["program"])
        self.assertIn("FASFL", result["program"])
        self.assertIn("no SDTM-to-ADaM derivation is generated", result["program"])
        self.assertIn("FASFL/SAFFL", result["scope_note"])
        with self.assertRaisesRegex(ValueError, "未定义这些分析字段"):
            generate_existing_adam_analysis_program(
                documents,
                {**payload, "analysis_mapping": {**payload["analysis_mapping"], "population_flag": "FASNRES"}},
            )

    def test_teae_analysis_template_uses_independent_population_denominator(self):
        from poc.sdtm_review import _analysis_program

        mappings = [
            {"target_dataset": "ADSL", "target_variable": variable}
            for variable in ["SAFFL", "TRTA", "USUBJID"]
        ] + [
            {"target_dataset": "ADAE", "target_variable": variable}
            for variable in ["TRTEMFL", "AESOC", "AEDECOD"]
        ]
        payload = {
            "analysis_task": "teae",
            "analysis_rule_ids": ["RULE-AE"],
            "confirmed_rule_ids": ["RULE-AE"],
            "analysis_mapping": {
                "safety_dataset": "ADSL",
                "event_dataset": "ADAE",
                "population_flag": "SAFFL",
                "treatment": "TRTA",
                "subject": "USUBJID",
                "treatment_emergent": "TRTEMFL",
                "soc": "AESOC",
                "pt": "AEDECOD",
                "population_value": "Y",
                "treatment_emergent_value": "Y",
            },
        }
        available_rules=[
            {"id":"RULE-POP","name":"分析集"},
            {"id":"RULE-AE","name":"安全性与不良事件"},
        ]
        payload["analysis_rule_ids"]=["RULE-POP","RULE-AE"]
        payload["confirmed_rule_ids"]=["RULE-POP","RULE-AE"]
        code, issues = _analysis_program(payload, mappings, available_rules)

        self.assertIn("set adam.ADSL", code)
        self.assertIn("set adam.ADAE", code)
        self.assertIn("count(distinct USUBJID) as N", code)
        self.assertIn("as n", code)
        self.assertIn("as e", code)
        self.assertIn("as percent", code)
        self.assertEqual(len(issues), 1)
        with self.assertRaisesRegex(ValueError, "不同的 ADaM 数据集"):
            _analysis_program({**payload, "analysis_mapping": {**payload["analysis_mapping"], "event_dataset": "ADSL"}}, mappings, available_rules)

    def test_sdtm_primary_and_sensitivity_candidates_include_confirmed_analysis(self):
        source_variables = ["SAFFL", "TRTAN", "USUBJID", "CHG", "BASE"]
        source_items = "".join(
            f'<ItemDef OID="I.{variable}" Name="{variable}" DataType="text"><Description><TranslatedText>{variable}</TranslatedText></Description></ItemDef>'
            for variable in source_variables
        )
        source_refs = "".join(f'<ItemRef ItemOID="I.{variable}"/>' for variable in source_variables)
        sdtm_xml = f'<ODM><Study><MetaDataVersion>{source_items}<ItemGroupDef OID="G.DM" Name="DM">{source_refs}</ItemGroupDef></MetaDataVersion></Study></ODM>'
        adam_items = "".join(
            f'<ItemDef OID="A.{variable}" Name="{variable}" DataType="text"><Description><TranslatedText>{variable}</TranslatedText></Description><Origin Type="Predecessor"><Description><TranslatedText>DM.{variable}</TranslatedText></Description></Origin></ItemDef>'
            for variable in source_variables
        )
        adam_refs = "".join(f'<ItemRef ItemOID="A.{variable}"/>' for variable in source_variables)
        adam_xml = f'<ODM><Study><MetaDataVersion>{adam_items}<ItemGroupDef OID="G.ADSL" Name="ADSL">{adam_refs}</ItemGroupDef></MetaDataVersion></Study></ODM>'
        documents = [
            {"filename":"sdtm.xml","kind":"xml","role":"sdtm_define","text":sdtm_xml},
            {"filename":"adam.xml","kind":"xml","role":"adam_define","text":adam_xml},
            {"filename":"sap.txt","kind":"txt","role":"screened_rules","text":"分析集：采用安全性分析集。\n基线：基线为首次给药前符合规则的测量。\n主要疗效：按基线校正后的变化值比较治疗组。\n缺失数据：按 SAP 指定策略处理。"},
            {"filename":"applicant.sas","kind":"sas","role":"applicant_sas","text":"data work.adsl; set dm; run;"},
        ]
        analysis=analyze_sdtm_review(documents)
        rule_ids=[rule["id"] for rule in analysis["rules"]]
        mapping_rule=rule_ids[0]
        mappings=[{
            "source_dataset":"DM","source_variable":variable,
            "target_dataset":"ADSL","target_variable":variable,
            "expression":variable,"rule_ids":[mapping_rule],
        } for variable in source_variables]
        payload={
            "confirmed_rule_ids":rule_ids,
            "mappings":mappings,
            "analysis_task":"continuous",
            "analysis_rule_ids":rule_ids,
            "analysis_scope_confirmed":True,
            "analysis_mapping":{
                "dataset":"ADSL","population_flag":"SAFFL","population_value":"Y",
                "treatment":"TRTAN","subject":"USUBJID","change":"CHG","baseline":"BASE",
            },
        }

        primary=generate_sdtm_program(documents,payload)
        self.assertIn("proc glm data=work._efficacy",primary["program"].lower())
        self.assertNotIn("TODO: Add the SAP-specified",primary["program"])
        self.assertEqual(primary["structural_issues"],[])
        self.assertEqual(primary["static_issues"],[])

        sensitivity=generate_sensitivity_program(documents,{
            **payload,
            "base_program_sha256":primary["program_sha256"],
            "adjustment_rule_id":next(rule["id"] for rule in analysis["rules"] if rule["text"].startswith("主要疗效")),
            "adjustment_evidence_quote":"主要疗效：按基线校正后的变化值比较治疗组。",
            "target_variable":"CHG",
            "adjusted_expression":"CHG + 1",
            "change_reason":"合成例中展示经确认调整表达式如何影响同一主要分析模板。",
        })
        self.assertIn("CHG = CHG + 1",sensitivity["program"])
        self.assertIn("proc glm data=work._efficacy",sensitivity["program"].lower())
        self.assertEqual(sensitivity["base_program_sha256"],primary["program_sha256"])

    def test_enhanced_analysis_scans_applicant_source_and_labels_comparison_as_candidate(self):
        from poc.integration import analyze_sdtm_review_enhanced

        documents=self._sdtm_documents()
        documents[-1]["text"] += "\n%include 'review_macro.sas';"
        result=analyze_sdtm_review_enhanced(documents)

        self.assertTrue(result["enhanced_risks"])
        self.assertIn("review_label",result["enhanced_rule_comparisons"][0])
        self.assertIn("人工确认",result["enhanced_rule_comparisons"][0]["method_note"])

    def test_material_change_records_are_idempotent_and_revalidation_persists(self):
        import tempfile
        from poc.impact_analysis import ImpactAnalyzer

        with tempfile.TemporaryDirectory() as directory:
            analyzer = ImpactAnalyzer(str(Path(directory) / "changes.json"))
            context = {
                "rules": [{"id":"R1","source_sha256":"old-hash"}],
                "mappings": [],
                "programs": [{"program_sha256":"program-hash","confirmed_rule_ids":["R1"]}],
                "lineage": {},
            }
            record = analyzer.analyze_material_change("sap.pdf","screened_rules","old-hash","new-hash",context)
            repeated = analyzer.analyze_material_change("sap.pdf","screened_rules","old-hash","new-hash",context)
            self.assertEqual(record.to_dict(), repeated.to_dict())
            checklist = analyzer.get_revalidation_checklist("sap.pdf")
            self.assertTrue(checklist["has_pending"])
            analyzer.mark_items_revalidated("sap.pdf","rules",["R1"])
            updated = analyzer.get_revalidation_checklist("sap.pdf")
            self.assertFalse(any(item["category"]=="确认规则" for item in updated["checklist"]))
            with self.assertRaisesRegex(ValueError,"不属于"):
                analyzer.mark_items_revalidated("sap.pdf","rules",["unknown"])


if __name__ == "__main__":
    unittest.main()
