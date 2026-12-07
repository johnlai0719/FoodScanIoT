import { answerCurrentProductQuestion, getAssistantProduct, isCurrentProductQuestion } from '../currentProductQuestion';

const question = '這項商品有我需要注意的添加物嗎？';
const product = {
  name: '掃描商品',
  ingredients: [
    { name: '小蘇打', isAdditive: true, description: '' },
    { name: '麵粉', isAdditive: false, description: '' },
  ],
  additiveRisks: [],
};

test('checks the current product and excludes unmatched ingredients from its additive list', () => {
  const reply = answerCurrentProductQuestion(question, product);
  expect(reply?.answer).toContain('掃描商品目前沒有符合你設定的添加物提醒');
  expect(reply?.answer).toContain('本次比對到 1 項添加物，包含小蘇打');
  expect(reply?.answer).not.toContain('麵粉');
});

test('uses local personalized warnings and keeps the source and review status', () => {
  const sources = 'https://example.org/assessment';
  const reply = answerCurrentProductQuestion(question, {
    ...product,
    additiveRisks: [{
      name: '小蘇打', reason: '本機比對的提醒', riskLevel: 1, group: 'adult',
      reviewedByHuman: false, sourceUrl: sources,
    }],
  });
  expect(reply?.answer).toContain('小蘇打：本機比對的提醒（未經人工複核）');
  expect(reply?.sources?.[0].url).toBe(sources);
});

test('asks for a scan when no current product is open', () => {
  expect(answerCurrentProductQuestion(question, null)?.answer).toContain('請先掃描商品');
  expect(answerCurrentProductQuestion(question, { ...product, partial: true })?.answer).toContain('只有部分辨識結果');
});

test('lets regular ingredient questions continue to the general assistant', () => {
  expect(answerCurrentProductQuestion('小蘇打是什麼？', product)).toBeUndefined();
  expect(answerCurrentProductQuestion('這個添加物的用途？', product)).toBeUndefined();
});

test.each([
  '有需要注意的添加物嗎？', '有哪些添加物需要注意？', '有哪些添加物？',
  '有什麼需要注意的嗎？', '這個裡面有什麼添加物？', '添加物有哪些',
  '此商品的添加物對普通人造成的影響',
])('routes short product question %s to the current scan', (input) => {
  expect(isCurrentProductQuestion(input)).toBe(true);
  expect(answerCurrentProductQuestion(input, product)?.answer).toContain('小蘇打');
});

test('recognizes the displayed product name without capturing questions about a named additive', () => {
  expect(isCurrentProductQuestion('掃描商品有多少糖？', product.name)).toBe(true);
  expect(isCurrentProductQuestion('小蘇打是什麼添加物？', product.name)).toBe(false);
});

test('sends only recognized product facts, including measured zero and excluding private warnings', () => {
  expect(isCurrentProductQuestion('這項商品的鈉是多少？')).toBe(true);
  const context = getAssistantProduct({ ...product, nutrition: { sugar: 0, sodium: null },
    additiveRisks: [{ name: '私人提醒', reason: '私人設定', group: 'adult', riskLevel: 1 }] });
  expect(context.nutrition).toEqual({ sugar: 0 });
  expect(context.ingredients[0]).toEqual({ name: '小蘇打', is_additive: true, categories: [] });
  expect(JSON.stringify(context)).not.toContain('私人');
});
