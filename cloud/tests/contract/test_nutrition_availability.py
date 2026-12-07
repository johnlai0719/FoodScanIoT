import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from module_d.nutrition_availability import build_unscored_response


class NutritionAvailabilityTests(unittest.TestCase):
    def test_absent_observation_preserves_recognition_without_claiming_label_absent(self):
        ingredients = [{'name': '檸檬酸', 'isAdditive': True, 'source': 'database'}]
        value = build_unscored_response({'barcode': 'TEST', 'name': '商品', 'allergens': '["牛奶"]'}, ingredients)
        self.assertEqual(value['status'], 'success')
        self.assertEqual(value['recognition_status'], 'completed')
        self.assertEqual(value['nutrition_assessment']['reason'], 'not_observed')
        self.assertEqual(value['ingredients_detail'], ingredients)
        self.assertEqual(value['allergen_warnings'], ['牛奶'])
        self.assertIsNone(value['health_score'])
        self.assertIsNone(value['nutri_grade'])
        self.assertEqual(value['risk_level'], 'unknown')
        self.assertTrue(all(v is None for v in value['data']['nutrition_facts'].values()))
        self.assertIn('可能', value['nutrition_assessment']['message'])
        self.assertNotIn('重新拍攝', value['nutrition_assessment']['message'])

    def test_incomplete_nutrition_keeps_measured_zero(self):
        value = build_unscored_response({'name': '商品'}, [], {'sugar': 0, 'calories': 12}, missing=['sodium'])
        self.assertEqual(value['nutrition_assessment']['reason'], 'incomplete')
        self.assertEqual(value['data']['nutrition_facts']['sugar'], 0)
        self.assertIsNone(value['data']['nutrition_facts']['sodium'])
        self.assertEqual(value['nutrition_assessment']['missing_fields'], ['sodium'])

    def test_per_serving_only_is_not_claimed_absent_or_converted(self):
        value = build_unscored_response({'name': '商品'}, [], vision_data={'nutrition_per_serving': {'calories': 20, 'sugar': 0}})
        self.assertEqual(value['nutrition_assessment']['reason'], 'incomplete')
        self.assertEqual(value['data']['nutrition_per_serving']['sugar'], 0)
        self.assertIsNone(value['data']['nutrition_facts']['calories'])


if __name__ == '__main__':
    unittest.main()
