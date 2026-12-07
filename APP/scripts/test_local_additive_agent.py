import io
import json
import unittest
from unittest.mock import patch

from local_additive_agent import answer_product_question, assessment_facts, cloud_answer, explain_assessments, explain_iarc, format_assessment_fact, lookup_cloud, render_cloud_answer


RECORD = {
    "name_zh": "苯甲酸鈉", "ins_or_e_number": "INS 211",
    "category": ["防腐劑"], "adi": "unknown", "risks": [],
    "regulatory_status_tw": "允許使用",
    "description": "極為安全，正常飲食不需擔心，轉化為無害物質。",
    "description_sources": ["https://example.org/jecfa", "https://example.org/pubchem"],
}


class CloudAnswerTests(unittest.TestCase):
    def test_product_effects_are_scoped_to_matched_additives_and_preserve_sources(self):
        product = {"name": "示範商品", "ingredients": [
            {"name": "小蘇打", "is_additive": True},
            {"name": "麵粉", "is_additive": False},
        ]}
        item = {"record_id": "ADD-0073", "name_zh": "碳酸氫鈉"}
        source = {"topic": "safety", "record_ids": ["ADD-0073"], "text": "ADI: Not specified.",
                  "publisher": "JECFA", "source_url": "https://apps.who.int/example"}
        unrelated = {**source, "record_ids": ["ADD-0009"], "text": "ADI: 5 mg/kg."}
        retrieved = {
            "package": {"matched_additives": [item], "queried_record_ids": [item["record_id"]]},
            "results": [{"topic": "safety", "record_id": item["record_id"], "evidence": [source, unrelated]}],
        }
        with patch("local_additive_agent.urllib.request.urlopen",
                   return_value=io.BytesIO(json.dumps(retrieved).encode())) as request:
            reply = answer_product_question("此商品的添加物對普通人造成的影響", product, "http://localhost")
        self.assertEqual(reply["answer_mode"], "current_product_additive_effects")
        self.assertEqual(reply["evidence"], [source])
        self.assertIn("not specified", reply["answer"])
        self.assertIn("缺少實際添加量與食用份量", reply["answer"])
        self.assertEqual(json.loads(request.call_args.args[0].data)["package"]["ingredients_detail"],
                         [{"name": "小蘇打", "isAdditive": True}])

    def test_product_answer_uses_scan_data_for_selected_fields(self):
        product = {"name": "示範商品", "ingredients": [
            {"name": "小蘇打", "is_additive": True, "categories": ["膨脹劑"]},
            {"name": "麵粉", "is_additive": False, "categories": []},
        ], "nutrition": {"sugar": 0}}
        model = {"choices": [{"message": {"content": json.dumps({"fields": ["additives", "sugar", "sodium"]})}}]}
        with patch("local_additive_agent.urllib.request.urlopen",
                   return_value=io.BytesIO(json.dumps(model).encode())) as request:
            reply = answer_product_question("這項商品有什麼添加物、多少糖和鈉？", product, "http://localhost")
        self.assertEqual(reply["answer_mode"], "current_product")
        self.assertIn("小蘇打（膨脹劑）", reply["answer"])
        self.assertNotIn("麵粉", reply["answer"])
        self.assertIn("糖 0 g、鈉未取得", reply["answer"])
        self.assertIn("小蘇打", json.loads(request.call_args.args[0].data)["messages"][1]["content"])

    def test_explains_retrieved_use_and_preserves_the_citation(self):
        plan = {"query": "碳酸氫鈉", "topics": ["safety", "regulation"], "concern": "general"}
        item = {**RECORD, "record_id": "ADD-0073", "name_zh": "碳酸氫鈉",
                "aliases": ["小蘇打"], "category": ["膨脹劑"]}
        source = {"topic": "additive_info", "text": "食品加工用膨脹劑。",
                  "source_url": "https://example.org/food-additive"}
        for generated, expected_mode in [
            ("小蘇打就是碳酸氫鈉，在食品加工中可作為膨脹劑。", "grounded_additive_use"),
            ("碳酸氫鈉是膨脹劑，每天吃都安全。", None),
        ]:
            with self.subTest(generated=generated):
                responses = [
                    {"choices": [{"message": {"content": json.dumps(plan)}}]}, [item],
                    {"status": "ok", "results": [{"topic": "additive_info", "evidence": [source]}]},
                    {"choices": [{"message": {"content": json.dumps({"answer": generated})}}]},
                ]
                with patch("local_additive_agent.urllib.request.urlopen", side_effect=[
                    io.BytesIO(json.dumps(response).encode()) for response in responses
                ]) as request:
                    reply = cloud_answer("小蘇打", "http://localhost", "http://cloud")
                self.assertEqual(json.loads(request.call_args_list[2].args[0].data)["topics"], ["additive_info"])
                self.assertEqual(reply.get("answer_mode"), expected_mode)
                self.assertEqual(reply["evidence"], [source])
                self.assertIn(source["source_url"], [citation["url"] for citation in reply["sources"]])
                self.assertEqual(generated in reply["answer"], bool(expected_mode))

    def test_official_lookup_name_accepts_an_alias_in_the_question(self):
        plan = {"query": "碳酸氫鈉", "topics": ["additive_info"], "concern": "general"}
        item = {**RECORD, "record_id": "ADD-0073", "name_zh": "碳酸氫鈉",
                "name_en": "Sodium Bicarbonate", "aliases": ["小蘇打"], "category": ["膨脹劑"]}
        responses = [{"choices": [{"message": {"content": json.dumps(plan)}}]},
                     [item], {"status": "no_evidence", "results": []}]
        with patch("local_additive_agent.urllib.request.urlopen", side_effect=[
            io.BytesIO(json.dumps(response).encode()) for response in responses
        ]) as request:
            reply = cloud_answer("小蘇打是什麼？", "http://localhost", "http://cloud")
        self.assertIn("碳酸氫鈉", reply["answer"])
        self.assertEqual(json.loads(request.call_args.args[0].data)["record_id"], "ADD-0073")

    def test_model_omitted_name_is_checked_against_database_candidates(self):
        plan = {"query": "", "topics": ["additive_info"], "concern": "general"}
        candidates = [{"name_zh": "果膠", "record_id": "ADD-0662"},
                      {"name_zh": "果膠", "record_id": "ADD-0755"}]
        responses = [{"choices": [{"message": {"content": json.dumps(plan)}}]},
                     {"candidates": candidates}]
        with patch("local_additive_agent.urllib.request.urlopen", side_effect=[
            io.BytesIO(json.dumps(response).encode()) for response in responses
        ]):
            reply = cloud_answer("果膠是什麼功能？", "http://localhost", "http://cloud")
        self.assertEqual(reply["candidates"], candidates)
        self.assertIn("多筆", reply["answer"])

    def test_translated_lookup_name_still_resolves_original_chinese_question(self):
        item = {**RECORD, "record_id": "ADD-0789", "name_zh": "阿斯巴甜", "name_en": "Aspartame",
                "ins_or_e_number": "INS 951", "category": ["甜味劑"], "description_sources": []}
        passage = {"publisher": "IARC", "record_ids": ["ADD-0789"], "topic": "safety",
                   "title": "IARC 2023 assessment", "source_url": "https://www.iarc.who.int/news-events/aspartame/",
                   "text": "IARC classified aspartame as possibly carcinogenic to humans (Group 2B)."}
        responses = [
            {"choices": [{"message": {"content": json.dumps({"query": "Aspartame", "topics": ["safety"],
                                                              "concern": "carcinogenicity"})}}]},
            [item],
            {"status": "ok", "results": [{"topic": "safety", "evidence": [passage]}]},
        ]
        with patch("local_additive_agent.urllib.request.urlopen", side_effect=[
            io.BytesIO(json.dumps(response).encode()) for response in responses
        ]):
            reply = cloud_answer("阿斯巴甜的 IARC 致癌分類是什麼？", "http://localhost", "http://cloud")
        self.assertIn("2B", reply["answer"])
        self.assertEqual(reply["answer_mode"], "iarc_classification")

    def test_numeric_assessment_is_rendered_with_scope_and_body_weight(self):
        fact = {"publisher": "JECFA", "year": "1996", "group_adi": True,
                "quote": "ADI: 0-5 mg/kg bw. Group ADI expressed as benzoic acid equivalents."}
        text = format_assessment_fact(fact)
        self.assertIn("1996", text)
        self.assertIn("每日每公斤體重 0-5 毫克", text)
        self.assertIn("群組", text)
        self.assertIn("以苯甲酸當量計", text)
        self.assertIsNone(format_assessment_fact({**fact, "quote": "ADI: not specified"}))

    def test_nutrition_route_uses_words_outside_the_additive_name(self):
        for question, expected in [
            ("苯甲酸鈉既然合法，天天吃都沒差嗎？", ["safety"]),
            ("苯甲酸鈉的鈉會影響每天攝取的營養嗎？", ["safety", "nutrition"]),
        ]:
            with self.subTest(question=question):
                plan = {"query": "苯甲酸鈉", "topics": ["safety", "nutrition"], "concern": "repeated_intake"}
                responses = [{"choices": [{"message": {"content": json.dumps(plan)}}]},
                             [{**RECORD, "record_id": "ADD-0009"}], {"status": "no_evidence", "results": []}]
                with patch("local_additive_agent.urllib.request.urlopen", side_effect=[
                    io.BytesIO(json.dumps(response).encode()) for response in responses
                ]) as request:
                    cloud_answer(question, "http://localhost", "http://cloud")
                body = json.loads(request.call_args.args[0].data)
                self.assertEqual(body["topics"], expected)
                self.assertTrue(body["assessment_focus"])

    def test_iarc_classification_requires_matching_official_substance_evidence(self):
        item = {"record_id": "ADD-0789", "name_zh": "阿斯巴甜", "name_en": "Aspartame"}
        passage = {"publisher": "IARC", "record_ids": ["ADD-0789"], "title": "IARC 2023 assessment",
                   "source_url": "https://www.iarc.who.int/news-events/aspartame/",
                   "text": "IARC classified aspartame as possibly carcinogenic to humans (IARC Group 2B)."}
        answer = explain_iarc(item, [passage])
        self.assertIn("2023", answer)
        self.assertIn("2B", answer)
        self.assertIn("攝取量", answer)
        self.assertNotIn("ADI", answer)
        self.assertIn("未檢索到", explain_iarc(item, [{**passage, "publisher": "JECFA"}]))
        self.assertIn("未檢索到", explain_iarc(item, [{**passage, "record_ids": ["ADD-0009"]}]))
        self.assertIn("未檢索到", explain_iarc(item, [{**passage, "text": passage["text"].replace("aspartame", "isoeugenol")}]))
    def test_assessment_extraction_uses_established_value_instead_of_review_intro(self):
        item = {"record_id": "ADD-0002"}
        passage = {"topic": "safety", "record_ids": ["ADD-0002"], "publisher": "EFSA",
                   "title": "2019 assessment", "source_url": "https://doi.org/10.2903/j.efsa.2019.5625",
                   "text": "The Panel reconsidered an ADI established by another panel in 2015. "
                           "The Panel established a group ADI expressed as 11 mg sorbic acid/kg bw per day for sorbic acid and its potassium salt."}
        facts = assessment_facts(item, [passage])
        self.assertEqual(facts[0]["year"], "2019")
        self.assertIn("11 mg", facts[0]["quote"])
        self.assertNotIn("2015", facts[0]["quote"])
        self.assertEqual(assessment_facts({"record_id": "ADD-0009"}, [passage]), [])
        self.assertEqual(assessment_facts(item, [{**passage, "source_url": "https://example.org/unverified"}]), [])

    def test_generated_assessment_rejects_wrong_numbers_units_scope_and_chemical(self):
        fact = {"publisher": "EFSA", "year": "2019", "quote": "Group ADI: 11 mg sorbic acid/kg bw per day",
                "group_adi": True}
        candidates = [
            ("EFSA 2019 己二烯酸及其鉀鹽合計每日每公斤體重11毫克，以己二烯酸當量計。", True),
            ("EFSA 2019 己二烯酸及其鉀鹽合計每日每公斤體重110毫克，以己二烯酸當量計。", False),
            ("EFSA 2019 己二烯酸及其鉀鹽合計每日11毫克，以己二烯酸當量計。", False),
            ("EFSA 2019 己二酸及其鉀鹽合計每日每公斤體重11毫克，以己二酸當量計。", False),
            ("EFSA 2019 己二烯酸及其鉀鹽合計每日每公斤體重11毫克，以己二烯酸當量計，完全安全。", False),
        ]
        for text, accepted in candidates:
            with self.subTest(text=text):
                response = {"choices": [{"finish_reason": "stop", "message": {
                    "content": json.dumps({"explanations": [text]})}}]}
                with patch("local_additive_agent.urllib.request.urlopen", return_value=io.BytesIO(json.dumps(response).encode())):
                    self.assertEqual(explain_assessments({"name_zh": "己二烯酸鉀"}, [fact], "http://localhost") is not None, accepted)

    def test_unqualified_description_is_excluded_and_missing_data_is_explicit(self):
        reply = render_cloud_answer(RECORD, "苯甲酸鈉安全嗎？")
        self.assertNotIn("極為安全", reply["answer"])
        self.assertNotIn("無害", reply["answer"])
        self.assertIn("未提供每日允許攝取量", reply["answer"])
        self.assertIn("缺少商品實際添加量", reply["answer"])
        self.assertIn("風險資訊仍有缺口", reply["answer"])
        self.assertIn("仍須符合適用食品類別與使用限量", reply["answer"])
        self.assertEqual(reply["additive"]["ins"], "211")
        self.assertEqual([source["url"] for source in reply["sources"]], RECORD["description_sources"])

    def test_missing_adi_values(self):
        for value in (None, "", "unknown", " UNKNOWN ", "null", "N/A"):
            with self.subTest(value=value):
                row = {**RECORD, "adi": value}
                self.assertIn("未提供每日允許攝取量", render_cloud_answer(row, "有健康影響嗎？")["answer"])

    def test_actual_adi_is_attributed_without_personal_dose_recommendation(self):
        row = {**RECORD, "adi": "0–5 mg/kg bw/day"}
        reply = render_cloud_answer(row, "苯甲酸鈉安全嗎？")
        self.assertIn("資料庫記載", reply["answer"])
        self.assertIn(row["adi"], reply["answer"])
        self.assertIn("無法判定", reply["answer"])

    def test_purpose_question_does_not_copy_health_claims(self):
        reply = render_cloud_answer(RECORD, "苯甲酸鈉的用途是什麼？")
        self.assertEqual(reply["answer"], "苯甲酸鈉（INS 211），資料庫登錄的用途為防腐劑。")

    def test_e_number_lookup_rejects_partial_matches(self):
        row = {**RECORD, "name_en": "Sodium Benzoate", "aliases": ["安息香酸鈉"]}
        unrelated = {**row, "name_zh": "另一種添加物", "ins_or_e_number": "INS 2110", "aliases": []}
        response = io.BytesIO(json.dumps([row, unrelated]).encode())
        with patch("local_additive_agent.urllib.request.urlopen", return_value=response) as request:
            self.assertEqual(lookup_cloud("E211", "http://localhost:3003"), [row])
        self.assertIn("q=211", request.call_args.args[0])

    def test_unavailable_api_is_an_error(self):
        with patch("local_additive_agent.urllib.request.urlopen", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                lookup_cloud("苯甲酸鈉", "http://localhost:3003")


if __name__ == "__main__":
    unittest.main()
