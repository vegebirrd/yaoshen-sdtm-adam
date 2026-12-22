"""Study-independent sensitivity plans, using only definitions, rule text and SAS."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import unittest

from poc.documents import extract_document
from poc.sdtm_review import _rule_candidates
from poc.sensitivity_plan import prepare_plan, generate_plan


class SensitivityPlanTests(unittest.TestCase):
    def make_inputs(self, study="ADLB", transform=None):
        root = Path(__file__).resolve().parents[1] / "examples" / "general_sensitivity" / study
        documents = []
        for name, role in (("define.xml", "adam_define"), ("sap.txt", "screened_rules"),
                           ("primary.sas", "main_analysis_sas")):
            text = (root / name).read_text(encoding="utf-8")
            if transform:
                text = transform(name, text)
            documents.append(dict(extract_document(name, text.encode()), role=role))
        ids = list({r["text"]: r["id"] for r in _rule_candidates(documents)}.values())
        program = documents[-1]["text"]
        return documents, {
            "primary_program": dict(text=program, sha256=sha256(program.encode()).hexdigest(), snapshot_id="baseline"),
            "confirmed_rule_ids": ids, "primary_rule_id": ids[0], "variant_rule_ids": ids[1:],
        }

    def confirmed(self, docs, body):
        response = prepare_plan(docs, body)
        rows = [dict(row, confirmed=True) for row in response["scenarios"]]
        return dict(body, plan_id=response["plan_id"], scenarios=rows, primary_program_reviewed=True)

    def test_two_adjustments_always_start_from_same_unchanged_program(self):
        docs, body = self.make_inputs()
        submitted = self.confirmed(docs, body)
        result = generate_plan(docs, submitted)
        self.assertEqual(len(result["programs"]), 2)
        for visit, program in zip((8, 16), result["programs"]):
            before, after = "where AVISITN=12;", f"where AVISITN={visit};"
            self.assertEqual(program["program"], docs[-1]["text"].replace(before, after))
            self.assertTrue(program["test_source"])
            self.assertEqual(program["confirmed_rule_ids"], sorted([body["primary_rule_id"], program["rule_id"]]))
            patch = program["patches"][0]
            self.assertEqual(patch["line_start"], patch["new_line_start"])
            self.assertIn("ADAM.ADLB", patch["upstream"])
            self.assertIn("proc means", " ".join(patch["downstream"]).lower())
        submitted["scenarios"].pop(0)
        only_second = generate_plan(docs, submitted)["programs"]
        self.assertEqual(only_second, result["programs"][1:])

    def test_time_analysis_substitutes_field_without_changing_censor_value(self):
        docs, body = self.make_inputs("ADTTE")
        before, after = "time AVAL*CNSR(1);", "time AVAL*CNSR_ALT(1);"
        result = generate_plan(docs, self.confirmed(docs, body))
        self.assertEqual(len(result["programs"]), 1)
        self.assertEqual(result["programs"][0]["program"], docs[-1]["text"].replace(before, after))

    def test_population_change_preserves_other_filters_and_missing_value_rule(self):
        def custom(name, text):
            return (text.replace('<ItemRef ItemOID="IT.ADLB.SAFFL"',
                                 '<ItemRef ItemOID="IT.ADLB.POP2"/><ItemRef ItemOID="IT.ADLB.SAFFL"')
                    .replace('<ItemDef OID="IT.ADLB.SAFFL"',
                             '<ItemDef OID="IT.ADLB.POP2" Name="POP2" DataType="text"/><ItemDef OID="IT.ADLB.SAFFL"')
                    .replace("改用第 8 周 AVISITN=8", "将 SAFFL='Y' 改为 POP2='I'"))
        docs, body = self.make_inputs(transform=custom)
        submitted = self.confirmed(docs, body)
        result = generate_plan(docs, submitted)["programs"]
        self.assertEqual(result[0]["program"], docs[-1]["text"].replace("SAFFL='Y'", "POP2='I'"))
        self.assertEqual(result[1]["program"], docs[-1]["text"].replace("AVISITN=12", "AVISITN=16"))

    def test_explicit_replacements_must_match_source_and_not_negate_filter(self):
        for old, new in (("AVISITN=8", "将 AVISITN=13 改为 AVISITN=8"),
                         ("AVISITN=8", "不得将 AVISITN=12 改为 AVISITN=8"),
                         ("where AVISITN=12;", "where not (AVISITN=12);"),
                         ("where AVISITN=12;", "where BASE + AVISITN=12;"),
                         ("where AVISITN=12;", "where AVISITN=12; run; data more; set other.adlb;")):
            docs, body = self.make_inputs(transform=lambda name, t: t.replace(old, new))
            with self.subTest(condition=new):
                self.assertFalse(prepare_plan(docs, body)["scenarios"][0]["patches"])

    def test_arbitrary_dataset_field_and_string_literals_are_not_hard_coded(self):
        def rename(name, text):
            text = text.replace("ADLB", "XTEST").replace("adlb", "xtest").replace("AVISITN", "PERIOD")
            text = text.replace("integer", "text").replace("PERIOD=12", "PERIOD='Start'")
            text = text.replace("PERIOD=8", "PERIOD='A;B'").replace("PERIOD=16", "PERIOD='X''Y'")
            if name == "primary.sas":
                text = text.replace("where ", '/* if PERIOD=12; */ label AVAL="PERIOD=12;"; where ')
            return text
        docs, body = self.make_inputs(transform=rename)
        response = prepare_plan(docs, body)
        self.assertEqual(response["datasets"][0]["name"], "XTEST")
        for value, row in zip(("'A;B'", "'X''Y'"), response["scenarios"]):
            self.assertEqual(row["patches"][0]["after"], f"where PERIOD={value};")

    def test_no_guess_on_unknown_field_mismatched_metadata_or_ambiguous_evidence(self):
        for old, new in [
            ('Name="AVISITN"', 'Name="NOTUSED"'), ('DataType="integer"', 'DataType="text"'),
            ("AVISITN=8", "AVISITN=8 或 6"), ("AVISITN=8", "AVISITN=8+4"),
            ("AVISITN=8", "AVISITN=8，PARAMCD='TEST'"),
            ("where AVISITN=12;", "where AVISITN=12; if AVISITN=12;"),
            ("where AVISITN=12;", "/* where AVISITN=12; */"),
            ("where AVISITN=12;", 'label AVAL="where AVISITN=12;";'),
        ]:
            with self.subTest(condition=new):
                docs, body = self.make_inputs(transform=lambda name, t: t.replace(old, new))
                first = prepare_plan(docs, body)["scenarios"][0]
                self.assertFalse(first["patches"])
                self.assertTrue(first["warnings"])

    def test_no_cross_version_merging(self):
        docs, body = self.make_inputs()
        submitted = self.confirmed(docs, body)
        with self.assertRaises(ValueError):
            prepare_plan([*docs, dict(docs[0], filename="other_define.xml")], body)
        for index in (0, 1, 2):
            changed = deepcopy(docs)
            changed[index]["text"] += "\n"
            with self.subTest(file=index), self.assertRaises(ValueError):
                generate_plan(changed, submitted)

    def test_proposals_cannot_be_approved_without_confirmation_or_mixed_across_rules(self):
        docs, body = self.make_inputs()
        submitted = self.confirmed(docs, body)
        with self.assertRaises(ValueError):
            prepare_plan(docs, dict(body, confirmed_rule_ids=body["confirmed_rule_ids"][:1]))
        for mutate in (
            lambda row: row.update(confirmed=False),
            lambda row: row.update(patches=[]),
            lambda row: row.update(sensitivity_definition="another study"),
            lambda row: row["patches"][0].update(rule_id=body["variant_rule_ids"][1]),
            lambda row: row["patches"][0].update(after="where AVISITN=16;"),
            lambda row: row["patches"][0].update(evidence_quote="made up"),
        ):
            changed = deepcopy(submitted)
            mutate(changed["scenarios"][0])
            with self.assertRaises(ValueError):
                generate_plan(docs, changed)
        with self.assertRaises(ValueError):
            generate_plan(docs, dict(submitted, primary_program_reviewed=False))

    def test_unstructured_rule_can_still_take_explicit_reviewed_edits(self):
        docs, body = self.make_inputs(transform=lambda n, t: t.replace("AVISITN=8", "访视"))
        data = self.confirmed(docs, body)
        data["scenarios"] = data["scenarios"][:1]
        row = data["scenarios"][0]
        self.assertFalse(row["patches"])
        row.update(attribute="访视", patches=[dict(
            rule_id=row["rule_id"], evidence_quote=row["sensitivity_definition"],
            affected_step="第一个 DATA 步骤", rationale="按已核对的 SAP 改用第 8 周访视",
            before="where AVISITN=12;", after="where AVISITN=8;",
        )])
        result = generate_plan(docs, data)
        self.assertIn("where AVISITN=8;", result["programs"][0]["program"])
        for invalid in ("where UNKNOWNFIELD=8;", "where AVISITN='eight';"):
            row["patches"][0]["after"] = invalid
            with self.subTest(after=invalid), self.assertRaises(ValueError):
                generate_plan(docs, data)

    def test_candidate_check_understands_sas_case_whitespace_comments(self):
        docs, body = self.make_inputs()
        data = self.confirmed(docs, body)
        patch = data["scenarios"][0]["patches"][0]
        patch["after"] = "WHERE avisitn = 8;"
        self.assertEqual(len(generate_plan(docs, data)["programs"]), 2)
        patch["after"] = "/* where AVISITN=8; */ where AVISITN=25;"
        with self.assertRaises(ValueError):
            generate_plan(docs, data)

    def test_mismatch_and_ambiguity_stop_automatic_field_replacement(self):
        for name, old, new in [
            ("define.xml", 'Name="CNSR_ALT"', 'Name="OTHER"'),
            ("define.xml", 'Name="CNSR_ALT" DataType="integer"', 'Name="CNSR_ALT" DataType="text"'),
            ("primary.sas", "strata TRT01P;", "strata TRT01P CNSR;"),
            ("sap.txt", "改用 CNSR_ALT", "不得使用 CNSR_ALT"),
        ]:
            with self.subTest(new=new):
                docs, body = self.make_inputs("ADTTE", lambda n, t: t.replace(old, new) if n==name else t)
                self.assertEqual(prepare_plan(docs, body)["scenarios"][0]["patches"], [])


if __name__ == "__main__":
    unittest.main()
