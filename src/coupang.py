"""쿠팡 파트너스 API로 상품 후보를 검색한다."""

import hashlib
import hmac
import os
import time
from urllib.parse import urlencode

import requests

DOMAIN = "https://api-gateway.coupang.com"
SEARCH_PATH = "/v2/providers/affiliate_open_api/apis/openapi/v1/products/search"


def _authorization(method, path, query):
    access_key = os.environ["COUPANG_ACCESS_KEY"]
    secret_key = os.environ["COUPANG_SECRET_KEY"]
    signed_date = time.strftime("%y%m%dT%H%M%SZ", time.gmtime())
    message = signed_date + method + path + query
    signature = hmac.new(secret_key.encode(), message.encode(), hashlib.sha256).hexdigest()
    return (f"CEA algorithm=HmacSHA256, access-key={access_key}, "
            f"signed-date={signed_date}, signature={signature}")


BEST_PATH = "/v2/providers/affiliate_open_api/apis/openapi/v1/products/bestcategories/{cid}"
# 쿠팡 파트너스 카테고리 번호 (살림 계정에 맞는 것만)
# 가전디지털(1016)은 폰·이어폰이 많아 살림 계정 주제와 안 맞아서 뺌 (gil 결정 2026-12-04)
BEST_CATEGORIES = {1013: "주방용품", 1014: "생활용품", 1015: "홈인테리어"}


def _get(path, params):
    query = urlencode(params)
    resp = requests.get(
        f"{DOMAIN}{path}?{query}",
        headers={"Authorization": _authorization("GET", path, query),
                 "Content-Type": "application/json;charset=UTF-8"},
        timeout=20,
    )
    resp.raise_for_status()
    body = resp.json()
    if str(body.get("rCode")) != "0":
        raise RuntimeError(f"쿠팡 API 오류: {body.get('rMessage')}")
    return body.get("data")


def best_products(category_id, limit=20):
    """카테고리 베스트 상품 (많이 팔리는 순). [{name, price, url, image, rank, category, rocket}, ...]"""
    data = _get(BEST_PATH.format(cid=category_id), {"limit": limit}) or []
    if isinstance(data, dict):  # 응답 모양이 바뀌어도 상품 목록을 찾게
        data = data.get("productData") or data.get("products") or []
    return [
        {"name": p.get("productName", ""), "price": p.get("productPrice"), "url": p.get("productUrl", ""),
         "image": p.get("productImage"), "rank": p.get("rank", i + 1),
         "category": BEST_CATEGORIES.get(category_id, p.get("categoryName", "")), "rocket": p.get("isRocket")}
        for i, p in enumerate(data) if p.get("productUrl")
    ]


def download_image(url):
    resp = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0 (threads-auto)"})
    resp.raise_for_status()
    return resp.content


def search_products(keyword, limit=3):
    """[{name, price, url, image}, ...] 최대 limit개."""
    query = urlencode({"keyword": keyword, "limit": limit})
    resp = requests.get(
        f"{DOMAIN}{SEARCH_PATH}?{query}",
        headers={"Authorization": _authorization("GET", SEARCH_PATH, query),
                 "Content-Type": "application/json;charset=UTF-8"},
        timeout=20,
    )
    resp.raise_for_status()
    body = resp.json()
    if str(body.get("rCode")) != "0":
        raise RuntimeError(f"쿠팡 API 오류: {body.get('rMessage')}")
    products = body.get("data", {}).get("productData", [])[:limit]
    return [
        {"name": p["productName"], "price": p.get("productPrice"),
         "url": p["productUrl"], "image": p.get("productImage")}
        for p in products
    ]
