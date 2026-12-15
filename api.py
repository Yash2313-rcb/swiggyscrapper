from __future__ import annotations

import hmac
import logging
import os
import re
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, Field, field_validator

from swiggy_test import search_swiggy_async


logger = logging.getLogger(__name__)


app = FastAPI(
    title="Swiggy Restaurant Search API",
    description=(
        "Search publicly accessible Swiggy dish results by city and food item. "
        "Requires a server-side API key and a configured browser."
    ),
    version="1.0.3",
)

origins = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", "*").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins or ["*"],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-API-Key"],
)


class SwiggySearchRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "city": "Ahmedabad",
                    "item": "Pizza",
                    "max_restaurants": 3,
                }
            ]
        }
    )

    city: str = Field(min_length=2, max_length=80, examples=["Ahmedabad"])
    item: str = Field(min_length=1, max_length=80, examples=["Pizza"])
    max_restaurants: int = Field(default=50, ge=1, le=50)
    match_regex: Optional[str] = Field(
        default=None,
        max_length=100,
        description="Optional regex that replaces normal item matching. Omit it for a normal search.",
    )

    @field_validator("city", "item")
    @classmethod
    def normalize_required_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("City and item cannot be blank")
        return value

    @field_validator("match_regex")
    @classmethod
    def validate_match_regex(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value.strip():
            return None
        value = value.strip()
        try:
            re.compile(value, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Invalid match_regex: {exc}") from exc
        return value


class SwiggyDishResult(BaseModel):
    city: str
    location: str
    restaurant: str
    restaurant_rating: str
    restaurant_ratings_count: str
    delivery_time: str
    dish: str
    price: float | str
    dish_category: str
    dish_rating: str
    dish_ratings_count: str
    open: str
    swiggy_url: str


class SwiggySearchResponse(BaseModel):
    success: bool
    source: str
    city: str
    item: str
    location: str
    max_restaurants: int
    total_restaurants: int
    total_dishes: int
    data: list[SwiggyDishResult]


api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def require_api_key(x_api_key: Optional[str] = Depends(api_key_header)) -> None:
    configured_key = os.getenv("API_KEY", "").strip()
    if not configured_key:
        raise HTTPException(
            status_code=503,
            detail="API_KEY is not configured on the server",
        )
    if not x_api_key or not hmac.compare_digest(x_api_key, configured_key):
        raise HTTPException(status_code=401, detail="Missing or invalid API key")


def safe_exception_detail(exc: Exception) -> str:
    message = str(exc).strip() or "No additional error details."
    endpoint = os.getenv("BROWSERLESS_WS_ENDPOINT", "").strip()
    token = os.getenv("BROWSERLESS_TOKEN", "").strip()
    if endpoint:
        message = message.replace(endpoint, "<redacted browser endpoint>")
    if token:
        message = message.replace(token, "[REDACTED]")
    message = re.sub(
        r"wss?://[^\s\"'<>]+",
        "<remote browser endpoint>",
        message,
    )
    message = re.sub(
        r"(?i)([?&](?:token|key|password|auth)=)[^&\s\"'<>]+",
        r"\1[REDACTED]",
        message,
    )
    return " ".join(message.split())[:300]


@app.get("/")
def root():
    return {
        "service": "Swiggy Restaurant Search API",
        "version": "1.0.3",
        "status": "online",
        "documentation": "/docs",
        "health": "/health",
        "search_endpoint": "/v1/swiggy/search",
    }


@app.get("/health")
def health():
    return {"status": "ok", "service": "Swiggy Restaurant Search API"}


@app.post(
    "/v1/swiggy/search",
    tags=["Swiggy"],
    response_model=SwiggySearchResponse,
)
async def swiggy_search(
    request: SwiggySearchRequest,
    _authorized: None = Depends(require_api_key),
):
    try:
        return await search_swiggy_async(
            request.item,
            request.city,
            max_restaurants=request.max_restaurants,
            match_regex=request.match_regex,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        detail = safe_exception_detail(exc)
        logger.error("Swiggy browser search failed (RuntimeError): %s", detail)
        raise HTTPException(status_code=502, detail=detail) from exc
    except Exception as exc:
        detail = safe_exception_detail(exc)
        logger.error("Swiggy browser search failed (%s): %s", type(exc).__name__, detail)
        raise HTTPException(
            status_code=502,
            detail=f"Swiggy browser search failed ({type(exc).__name__}): {detail}",
        ) from exc
