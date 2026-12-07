import { AnalysisResponse, IngredientDetail } from '../types';
import { getScoreBreakdownList } from './scoring';

export const isMatchedAdditive = (item: IngredientDetail) =>
  item.isAdditive === true || item.isAdditive === 'true';

export function getAdditiveCategoryStats(ingredients: IngredientDetail[]) {
  const additives = ingredients.filter(isMatchedAdditive);
  const counts = new Map<string, number>();
  for (const item of additives) {
    // A matched additive may have several official functions. Count each once;
    // an absent category stays separate instead of inferring one from the name.
    const categories = [...new Set((item.category ?? []).map(value => value.trim()).filter(Boolean))];
    for (const category of categories.length ? categories : ['未分類']) {
      counts.set(category, (counts.get(category) ?? 0) + 1);
    }
  }
  const rows = [...counts].map(([name, count]) => ({ name, count }))
    .sort((a, b) => a.name === b.name ? 0 : a.name === '未分類' ? 1 : b.name === '未分類' ? -1
      : b.count - a.count || a.name.localeCompare(b.name, 'zh-TW'));
  return { additiveCount: additives.length, rows, totalAssignments: rows.reduce((sum, row) => sum + row.count, 0) };
}

// Display order is left to right. Classification comes from the server.
export const HEALTH_LEVELS = [
  { grade: 'E', color: '#D84B49', label: '營養負擔較高' },
  { grade: 'D', color: '#EB8A42', label: '營養負擔偏高' },
  { grade: 'C', color: '#EAC34F', label: '營養負擔適中' },
  { grade: 'B', color: '#90B94F', label: '營養表現良好' },
  { grade: 'A', color: '#2C9C64', label: '較健康' },
] as const;

export function getResultPresentation(result: AnalysisResponse) {
  const grade = result.nutri_grade?.trim().toUpperCase();
  const healthLevel = result.nutrition_assessment?.status === 'unavailable'
    ? undefined
    : HEALTH_LEVELS.find(level => level.grade === grade);
  const breakdown = getScoreBreakdownList(result);
  const penalties = breakdown.filter(item => Number.isFinite(item.points) && item.points < 0)
    .sort((a, b) => a.points - b.points);
  const ingredients = result.ingredients_detail ?? [];
  const additives = ingredients.filter(isMatchedAdditive);
  return {
    healthLevel,
    score: typeof result.health_score === 'number' && Number.isFinite(result.health_score)
      ? result.health_score : null,
    breakdown,
    penalties,
    leadingPenalty: penalties[0],
    ingredients,
    additives,
    unmatched: ingredients.filter(item => !isMatchedAdditive(item)),
    nutrition: result.data?.nutrition_facts ?? {},
  };
}

export function formatNutritionValue(value: number | null | undefined): string {
  return typeof value === 'number' && Number.isFinite(value)
    ? new Intl.NumberFormat('zh-TW', { maximumFractionDigits: 2 }).format(value)
    : '未標示';
}

export const PENALTY_COLORS: Record<string, string> = {
  energy: '#E89A14', sugars: '#397AD5', sfa: '#9270B8', salt: '#D54A37',
  sweeteners: '#C05A91',
};

export const getPenaltyColor = (key?: string) => PENALTY_COLORS[key ?? ''] ?? '#87929C';
