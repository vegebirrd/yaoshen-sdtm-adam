"""Cross-study checks for the shared sensitivity program generator."""
import hashlib
import unittest

from poc.sdtm_review import _rule_candidates, analyze_sdtm_review
from poc.sensitivity import generate_sensitivity_candidate, sas_inventory


class CandidateIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.source = (
            "data work.clean; set adam.followup; run;\n"
            "data subset;\n"
            "  set clean;\n"
            "  where AVISITN=12;\n"
            "run;\n"
            "proc sql; create table result as select * from work.subset; quit;\n"
            "proc means data=result; var score; run;\n"
        )
        self.docs = [
            {"filename": "protocol.txt", "kind": "txt", "role": "screened_rules",
             "text": "敏感性分析采用第8周访视作为替代分析时点。"},
            {"filename": "source.sas", "kind": "sas", "role": "main_analysis_sas",
             "text": self.source.replace("\n", "\r\n")},
        ]
        rule = _rule_candidates(self.docs)[0]
        self.change = {"rule_id": rule["id"], "evidence_quote": rule["text"],
                       "affected_step": "分析时点筛选", "rationale": "切换至替代访视",
                       "before": "where AVISITN=12;", "after": "where AVISITN=8;"}
        self.payload = {
            "primary_program": {"text": self.source, "snapshot_id": "S1",
                                "sha256": hashlib.sha256(self.source.encode()).hexdigest()},
            "confirmed_rule_ids": [rule["id"]],
            "primary_program_reviewed": True,
            "adjustment": {"attribute": "访视", "primary_definition": "第12周",
                           "sensitivity_definition": "第8周", "specification_confirmed": True},
            "patches": [self.change],
        }

    def generate(self):
        return generate_sensitivity_candidate(self.docs, self.payload)

    def test_internal_sql_tables_and_multiple_data_outputs_are_not_external_inputs(self):
        sql, split, summary = sas_inventory("""
            proc sql;
              create table work.first as select * from input.source;
              create table next as select * from first;
              select count(*) from work.next;
            quit;
            data work.out1(keep=ID) work.out2(keep=VALUE);
              set work.next;
            run;
            proc print data=out2; run;
        """)
        self.assertEqual(sql["reads"], {"INPUT.SOURCE"})
        self.assertEqual(sql["writes"], {"FIRST", "NEXT"})
        self.assertEqual(split["writes"], {"OUT1", "OUT2"})
        self.assertEqual(summary["reads"], {"OUT2"})

    def test_selected_file_matches_snapshot_and_rules_without_full_analysis(self):
        self.assertEqual(analyze_sdtm_review(self.docs)["rules"], _rule_candidates(self.docs))
        self.assertIn("AVISITN=8", self.generate()["program"])
        self.docs[-1]["text"] = self.source.replace("score", "new_score")
        with self.assertRaisesRegex(ValueError, "快照不一致"):
            self.generate()
        self.docs[-1]["text"] = self.source
        self.docs.append(self.docs[-1].copy())
        with self.assertRaisesRegex(ValueError, "快照不一致"):
            self.generate()

    def test_reverse_order_edits_and_transitive_table_dependencies(self):
        self.change["after"] = "where\n    AVISITN=8;"
        self.payload["patches"].insert(0, {**self.change, "before": "var score;", "after": "var value;"})
        proc, visit = self.generate()["patches"]
        self.assertEqual((visit["line_start"], visit["new_line_start"], visit["new_line_end"]), (4, 4, 5))
        self.assertEqual((proc["line_start"], proc["new_line_start"], proc["new_line_end"]), (7, 8, 8))
        self.assertEqual(visit["upstream"], ["ADAM.FOLLOWUP", "L1 · data work.clean"])
        self.assertEqual(visit["downstream"], ["L6 · proc sql", "L7 · proc means"])
        self.assertIn("L2 · data subset", proc["upstream"])

    def test_overlapping_changes_are_not_applied(self):
        self.payload["patches"].append({**self.change, "before": "AVISITN=12", "after": "AVISITN=9"})
        with self.assertRaisesRegex(ValueError, "重叠"):
            self.generate()

    def test_comments_and_formatting_do_not_count_as_an_adjustment(self):
        for replacement in (" WHERE  avisitn = 12 ; ", "/* Week 8 */ where AVISITN=12;",
                            "where AVISITN=12; * visit 8;", "where AVISITN=12; %* alternative;"):
            with self.subTest(replacement=replacement):
                self.change["after"] = replacement
                with self.assertRaisesRegex(ValueError, "可执行"):
                    self.generate()
        self.change["after"] = "where PARAM='/*literal*/ ; * ;';"
        self.assertIn("'/*literal*/ ; * ;'", self.generate()["program"])

    def test_new_macro_and_input_are_flagged_but_old_inputs_are_not(self):
        self.change.update(before="set clean;", after="set work.clean adam.other; %impute(score);")
        delta = self.generate()["impact"]
        self.assertEqual({d["reference"] for d in delta["new_dependencies"]}, {"ADAM.OTHER", "%IMPUTE"})
        self.assertTrue(delta["warnings"])

    def test_statement_comment_does_not_consume_following_code(self):
        source = "* subject's followup; data x; set y z; where name='; %call()'; run;"
        steps = sas_inventory(source)
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["reads"], {"Y", "Z"})
        self.assertEqual(len(steps[0]["statements"]), 4)

    def test_in_place_sort_and_data_options_preserve_actual_table_flow(self):
        source = ("proc sort data=m; by id; run;\n"
                  "data x; merge m(in=a where=(visit=12)) other(in=b) end=last; by id; run;")
        sort, merged = sas_inventory(source)
        self.assertEqual(sort["writes"], {"M"})
        self.assertEqual(merged["reads"], {"M", "OTHER"})

    def test_macro_line_in_quoted_path_is_distinct_from_literal_text(self):
        self.change["after"] = """where AVISITN=8;
    label score="&resolved";
    label visit='&literal';"""
        added = self.generate()["impact"]["new_dependencies"]
        self.assertEqual(added, [{"reference": "&RESOLVED", "line": 5}])
