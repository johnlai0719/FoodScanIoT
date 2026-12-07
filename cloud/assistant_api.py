"""Authenticated Cloud entry point for the existing, host-local cat agent."""
import os
import threading
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
import requests


class ProductIngredient(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    name: str = Field(min_length=1, max_length=160)
    is_additive: bool
    categories: list[Annotated[str, Field(max_length=50)]] = Field(max_length=8)


NutritionValue = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class ProductNutrition(BaseModel):
    model_config = ConfigDict(extra='forbid')
    calories: NutritionValue | None = None
    protein: NutritionValue | None = None
    fat: NutritionValue | None = None
    saturated_fat: NutritionValue | None = None
    sugar: NutritionValue | None = None
    sodium: NutritionValue | None = None


class ProductContext(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    name: str | None = Field(default=None, max_length=120)
    ingredients: list[ProductIngredient] = Field(max_length=80)
    ingredients_truncated: bool = False
    nutrition: ProductNutrition | None = None
    demo: bool = False


class Question(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra='forbid')
    question: str = Field(min_length=1, max_length=120)
    product: ProductContext | None = None


class AgentAnswer(BaseModel):
    model_config = ConfigDict(extra='allow')
    answer: str = Field(min_length=1, max_length=16000)


def create_router(require_api_key, agent_url=None):
    router = APIRouter(prefix='/api/assistant', dependencies=[Depends(require_api_key)])
    url = (agent_url or os.getenv('ASSISTANT_AGENT_URL', 'http://host.docker.internal:8092')).rstrip('/') + '/ask'
    # The existing agent serves requests sequentially. Reject extra callers instead
    # of making them wait in a hidden queue behind another model request.
    slots = threading.BoundedSemaphore(1)

    @router.post('/ask')
    def ask(value: Question, response: Response):
        response.headers['Cache-Control'] = 'no-store'
        if not slots.acquire(blocking=False):
            raise HTTPException(503, '白貓正在回答另一個問題，請稍後再試。', headers={'Retry-After': '2'})
        try:
            upstream = requests.post(url, json=value.model_dump(exclude_none=True), timeout=(2, 18))
            if upstream.status_code != 200:
                raise HTTPException(503 if upstream.status_code == 503 else 502, '白貓助理暫時無法回應，請稍後再試。')
            payload = upstream.json()
            AgentAnswer.model_validate(payload)
            # Preserve the agent's original answer, evidence and citations.
            return payload
        except requests.Timeout as error:
            raise HTTPException(504, '白貓回答逾時，請稍後再試。') from error
        except requests.ConnectionError as error:
            raise HTTPException(503, '目前無法連到白貓助理，請稍後再試。') from error
        except (requests.RequestException, ValueError, ValidationError) as error:
            raise HTTPException(502, '白貓助理的回應格式異常，請稍後再試。') from error
        finally:
            slots.release()

    return router
