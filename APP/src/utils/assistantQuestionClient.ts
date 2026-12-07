import { ASSISTANT_URL, CLOUD_API_KEY } from '../constants/endpoints';
import type { NutritionFacts } from '../types';

export type AdditiveCitation = { name: string; ins: string; summary: string };
export type AssistantProduct = {
  name?: string;
  ingredients: { name: string; is_additive: boolean; categories: string[] }[];
  ingredients_truncated: boolean;
  nutrition?: NutritionFacts;
  demo: boolean;
};

export type AssistantAnswer = {
  answer: string;
  additive?: AdditiveCitation;
  source?: { title: string; url: string };
  sources?: { title: string; url: string }[];
  evidence_status?: string;
  evidence?: {
    id?: string;
    text: string;
    title?: string;
    publisher?: string;
    page?: number | null;
    section?: string | null;
    source_file?: string;
    source_url?: string;
  }[];
};

export async function sendAssistantQuestion(question: string, product?: AssistantProduct): Promise<AssistantAnswer> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 22000);
  try {
    const response = await fetch(ASSISTANT_URL, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(CLOUD_API_KEY ? { 'X-API-Key': CLOUD_API_KEY } : {}) },
      body: JSON.stringify({ question, product }),
      signal: controller.signal,
    });
    if (!response.ok) throw new Error('Local additive assistant unavailable');
    return await response.json();
  } finally {
    clearTimeout(timer);
  }
}
