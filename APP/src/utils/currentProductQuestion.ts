import type { IngredientDetail, NutritionFacts } from '../types';
import type { AssistantAnswer, AssistantProduct } from './assistantQuestionClient';
import type { AdditiveRisk } from './personalization';
import { isMatchedAdditive } from './resultPresentation';

export interface CurrentProduct {
  name?: string;
  ingredients: IngredientDetail[];
  additiveRisks: AdditiveRisk[];
  demo?: boolean;
  partial?: boolean;
  nutrition?: NutritionFacts;
}

const PRODUCT_REFERENCE = /這(?:一)?(?:項|個|款|件)(?:商品|產品|食品|食物|裡面|裏面)|這(?:包|瓶|罐|盒|袋|上面|裡面|裏面)|(?:這|本|此|該)(?:項|款)?(?:商品|產品|食品|食物)|本次掃描|剛(?:剛)?掃(?:描|的)/;
const PRODUCT_FOLLOWUPS = [
  /^(?:裡面|裏面|包裝上)?(?:有沒有|有|哪些|哪一些)(?:我)?(?:(?:需要|要)?注意的?)?(?:什麼|哪些|哪一些)?(?:食品)?添加[物劑剂](?:(?:需要|要)注意)?(?:嗎|呢)?$/,
  /^(?:我)?(?:需要|要)注意(?:哪些|什麼|哪一些)?(?:食品)?添加[物劑剂](?:嗎|呢)?$/,
  /^(?:有)?(?:什麼|哪些)?(?:我)?(?:需要|要)注意(?:的)?(?:嗎|呢)?$/,
  /^(?:食品)?添加[物劑剂](?:有哪些|要注意哪些|需要注意嗎)$/,
];
const MAX_PREVIEW_ITEMS = 3;

export function isCurrentProductQuestion(question: string, productName?: string): boolean {
  const name = productName?.trim();
  const normalized = question.trim().replace(/[？?。！!]+$/, '');
  return PRODUCT_REFERENCE.test(normalized) || PRODUCT_FOLLOWUPS.some(pattern => pattern.test(normalized))
    || !!(name && name.length >= 2 && question.includes(name));
}

export const isProductAdditiveQuestion = (question: string) =>
  /添加[物劑剂]|注意/.test(question);

export function getAssistantProduct(product: CurrentProduct): AssistantProduct {
  const ingredients = product.ingredients.filter(item => item.name?.trim());
  const nutrition = product.nutrition;
  const values = nutrition && {
    calories: nutrition.calories, sugar: nutrition.sugar, sodium: nutrition.sodium,
    fat: nutrition.fat, saturated_fat: nutrition.saturated_fat, protein: nutrition.protein,
  };
  return {
    name: product.name?.trim().slice(0, 120) || undefined,
    ingredients: ingredients.slice(0, 80).map(item => ({
      name: item.name.trim().slice(0, 160),
      is_additive: isMatchedAdditive(item),
      categories: (Array.isArray(item.category) ? item.category : []).map(category => category.trim().slice(0, 50)).filter(Boolean).slice(0, 8),
    })),
    ingredients_truncated: ingredients.length > 80,
    nutrition: values && Object.fromEntries(Object.entries(values).filter(([, value]) =>
      typeof value === 'number' && Number.isFinite(value) && value >= 0)),
    demo: !!product.demo,
  };
}

export function answerCurrentProductQuestion(question: string, product: CurrentProduct | null, includeMatchedList = true): AssistantAnswer | undefined {
  if (!isProductAdditiveQuestion(question) || !isCurrentProductQuestion(question, product?.name)) return undefined;
  if (!product) return { answer: '請先掃描商品，或從「最近查過」開啟一筆結果。我就能依該筆結果查看添加物提醒。' };

  const name = product.name?.trim() || '這項商品';
  const prefix = product.demo ? '以下是示範資料。\n\n' : '';
  const scope = product.partial
    ? '目前只有部分辨識結果，請一併查看完整包裝標示。'
    : '提醒範圍限本次辨識及資料庫紀錄。';
  if (!product.ingredients.length) {
    return { answer: `${prefix}${name}目前沒有可供比對的成分資料。請重新拍攝成分表。\n\n${scope}` };
  }

  const { additiveRisks } = product;
  if (additiveRisks.length) {
    const items = additiveRisks.slice(0, MAX_PREVIEW_ITEMS).map(risk =>
      `• ${risk.name}：${risk.reason}${risk.reviewedByHuman === false ? '（未經人工複核）' : ''}`);
    const more = additiveRisks.length > items.length ? '\n其餘提醒請見分析結果頁。' : '';
    const urls = [...new Set(additiveRisks.slice(0, MAX_PREVIEW_ITEMS).flatMap(risk =>
      risk.sourceUrl && /^https?:\/\//i.test(risk.sourceUrl) ? [risk.sourceUrl] : []))];
    return {
      answer: `${prefix}${name}有符合你目前設定的添加物提醒：\n${items.join('\n')}${more}\n\n${scope}`,
      sources: urls.map((url, index) => ({ title: `添加物提醒來源 ${index + 1}`, url })),
    };
  }

  const noAlert = `${prefix}${name}目前沒有符合你設定的添加物提醒。`;
  if (!includeMatchedList) return { answer: `${noAlert}\n\n${scope}` };
  const names = [...new Set(product.ingredients.filter(isMatchedAdditive).map(item => item.name))];
  const preview = names.slice(0, MAX_PREVIEW_ITEMS).join('、');
  const list = names.length
    ? `本次比對到 ${names.length} 項添加物，包含${preview}${names.length > MAX_PREVIEW_ITEMS ? '等' : ''}。`
    : '本次未比對到添加物。';
  return { answer: `${noAlert}\n${list}\n\n${scope}` };
}
