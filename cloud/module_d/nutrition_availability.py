"""Keep completed recognition usable when only nutrition scoring is unavailable."""
import json
from datetime import datetime, timezone


def build_unscored_response(product, ingredients, nutrition=None, *, reason='incomplete', missing=None, vision_data=None):
    per_serving = (vision_data or {}).get('nutrition_per_serving') or {}
    facts = {key: (nutrition or {}).get(key, product.get(key)) for key in (
        'calories', 'protein', 'fat', 'saturated_fat', 'carbohydrates', 'sugar', 'sodium', 'fiber')}
    if reason != 'conflicting' and all(value is None for value in facts.values()) and all(value is None for value in per_serving.values()):
        reason = 'not_observed'
    notices = {
        'not_observed': '本次影像未取得營養標示資料，可能是包裝未提供或影像未涵蓋。成分與添加物辨識結果仍可查看。',
        'incomplete': '本次取得的營養資料不足以計算 Nutri-Score；已讀到的數值與成分、添加物結果仍可查看。若包裝另有營養標示，可補拍該區域。',
        'conflicting': '本次營養數值有不一致之處，暫不計算 Nutri-Score。成分與添加物結果仍可查看；可對照包裝確認營養數值。',
    }
    raw = product.get('allergens') or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = [raw]
    allergens = raw if isinstance(raw, list) else [str(raw)]
    info = {key: product.get(key) for key in ('name', 'brand', 'manufacturer')}
    info['barcode'] = product.get('barcode')
    message = notices[reason]
    return {
        'status': 'success', 'recognition_status': 'completed', 'barcode': product.get('barcode'),
        'health_score': None, 'nutri_grade': None, 'risk_level': 'unknown', 'score_breakdown': [],
        'nutrition_assessment': {'status': 'unavailable', 'reason': reason, 'missing_fields': list(missing or []), 'message': message},
        'product_info': info, 'ingredients_detail': ingredients, 'allergen_warnings': allergens,
        'food_safety_events': [], 'daily_reference': None, 'score_fully_measured': False,
        'overall_summary': message, 'additives_summary': '添加物配對結果可於下方查看。',
        'processed_at': datetime.now(timezone.utc).isoformat(),
        'data': {'product_info': info, 'ingredients_detail': ingredients, 'nutrition_facts': facts,
                 'nutrition_per_serving': per_serving},
    }
