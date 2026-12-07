"""Opt-in store aggregates and a versioned, location-independent recognition cache.

No user IDs, device locations, original images or health settings are stored here.
All observation writes run after the scan response, using server-observed outcomes.
"""
import base64
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import wraps
import hashlib
import io
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
from uuid import UUID, uuid4, uuid5, NAMESPACE_URL

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import Response
import numpy as np
from PIL import Image, ImageOps
from psycopg2.extras import Json, RealDictCursor
from pydantic import BaseModel, Field, FiniteFloat, ValidationError
import requests
from starlette.concurrency import run_in_threadpool

log = logging.getLogger(__name__)
MIN_SAMPLES = 10
MIN_DAYS = 3
PRODUCT_SAMPLES = 3
PRODUCT_DAYS = 2
CACHE_VERSION = os.getenv('RECOGNITION_CACHE_VERSION', 'label-v1:gemma4-stage2:list-prompt-v2')
CACHE_TTL = 86400
OVERPASS_URL = os.getenv('MAP_OVERPASS_URL', 'https://overpass.private.coffee/api/interpreter')
SCAN_CONTEXT = ContextVar('friendly_map_scan', default=None)


def valid_gtin(value):
    if not isinstance(value, str) or len(value) not in (8, 12, 13, 14) or not value.isascii() or not value.isdigit():
        return False
    return (sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(value[:-1]))) + int(value[-1])) % 10 == 0


def distance_m(lat1, lon1, lat2, lon2):
    a, b = math.radians(lat1), math.radians(lat2)
    h = math.sin((b-a)/2)**2 + math.cos(a)*math.cos(b)*math.sin(math.radians(lon2-lon1)/2)**2
    return 12742000 * math.asin(min(1, math.sqrt(h)))


def quality_metrics(images):
    """Uncalibrated image proxies, not measured shop illumination or glare."""
    values = []
    for encoded in images[:8]:
        try:
            raw = base64.b64decode(encoded.split(',', 1)[-1], validate=True)
            if len(raw) > 15 * 1024**2:
                continue
            with Image.open(io.BytesIO(raw)) as image:
                if image.width * image.height > 40_000_000:
                    continue
                image = ImageOps.exif_transpose(image).convert('L')
                image.thumbnail((256, 256))
                a = np.asarray(image, dtype=np.float32)
            if min(a.shape) < 3:
                continue
            lap = a[:-2,1:-1]+a[2:,1:-1]+a[1:-1,:-2]+a[1:-1,2:]-4*a[1:-1,1:-1]
            values.append((float(a.mean()), float((a >= 250).mean()), float(lap.var())))
        except (ValueError, OSError, Image.DecompressionBombError):
            continue
    if not values:
        return {}
    return dict(zip(('luminance_mean', 'bright_pixel_fraction', 'edge_variance'),
                    [round(float(x), 4) for x in np.mean(values, axis=0)]))


def public_statistics(row):
    row = row or {}
    n, days = int(row.get('total_valid_scans') or 0), int(row.get('observation_days') or 0)
    visible = n >= MIN_SAMPLES and days >= MIN_DAYS
    env = int(row.get('environment_samples') or 0)
    env_visible = visible and env >= MIN_SAMPLES and int(row.get('environment_days') or 0) >= MIN_DAYS
    updated = row.get('last_updated')
    return {
        'publication_status': 'published' if visible else 'collecting',
        'total_valid_scans': n if visible else None,
        'unique_product_count': int(row.get('unique_product_count') or 0) if visible else None,
        'cache_hit_rate': round(int(row.get('cache_hit_count') or 0) / n, 4) if visible else None,
        'last_updated': updated.date().isoformat() if visible and updated else None,
        'minimum_samples': MIN_SAMPLES, 'minimum_days': MIN_DAYS,
        'friendliness': {
            'status': 'uncalibrated' if env_visible else 'collecting',
            'score': None, 'score_confidence': None, 'prediction': None,
            'evidence_type': 'measured_statistics' if env_visible else 'insufficient_samples',
            'sample_count': env if env_visible else None,
            'recognition_success_rate': round(int(row.get('recognition_success_count') or 0) / env, 4) if env_visible else None,
            'quality_metrics': {k: float(row[k]) if env_visible and row.get(k) is not None else None
                                for k in ('luminance_mean', 'bright_pixel_fraction', 'edge_variance')},
            'curvature': None,
        },
    }


class Nearby(BaseModel):
    latitude: FiniteFloat = Field(ge=-90, le=90)
    longitude: FiniteFloat = Field(ge=-180, le=180)
    radius_m: int = Field(default=1500, ge=100, le=3000)
    discover: bool = False


class NewStore(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    address: str = Field(default='', max_length=300)
    latitude: FiniteFloat = Field(ge=-90, le=90)
    longitude: FiniteFloat = Field(ge=-180, le=180)
    public_place_confirmed: bool = False


class ScanOptions(BaseModel):
    use_shared_cache: bool = False
    package_token: str | None = Field(default=None, max_length=128)
    package_confirmed: bool = False
    store_id: UUID | None = None
    share_store_observation: bool = False
    consent_version: str | None = None
    share_product_thumbnail: bool = False


@dataclass
class ScanContext:
    options: ScanOptions
    barcode: str
    images: list
    cache_hit: bool = False
    cached_vision: dict | None = None
    vision: dict | None = None
    test_mode: bool = False


class MapService:
    def __init__(self):
        self.connect = None
        self.version = CACHE_VERSION
        self.discovery_cache = {}
        self.discovery_lock = threading.Lock()
        self.discovery_slots = threading.BoundedSemaphore(1)

    def initialize(self):
        db = self.connect()
        try:
            with db, db.cursor() as cur:
                cur.execute((Path(__file__).parent / 'database_scripts/20261124_friendly_map.sql').read_text(encoding='utf-8'))
        finally:
            db.close()

    def cache_row(self, barcode):
        if not valid_gtin(barcode):
            return None
        db = self.connect()
        try:
            with db.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('SELECT * FROM shared_recognition_cache WHERE barcode=%s AND data_version=%s AND expires_at>now()',
                            (barcode, self.version))
                return cur.fetchone()
        finally:
            db.close()

    def prepare(self, data, request):
        if data.get('cached_result') is not None:
            raise HTTPException(422, '共享快取只能由伺服器查詢，不能由用戶端提供辨識結果。')
        options = ScanOptions.model_validate(data.get('map_context') or {})
        if options.share_store_observation and (not options.store_id or options.consent_version != 'store-share-v1'):
            raise HTTPException(422, '分享商店紀錄需要選定商店並同意授權。')
        barcode = data.get('barcode') or ''
        images = data.get('label_images') or []
        if not isinstance(images, list) or len(images) > 8 or any(not isinstance(i, str) for i in images):
            raise HTTPException(422, '圖片格式不正確。')
        ctx = ScanContext(options, barcode, images,
                          test_mode=barcode == 'TEST' or bool(request.headers.get('X-Tester-Id')))
        if (options.use_shared_cache and options.package_confirmed and options.package_token
                and not ctx.test_mode and request.headers.get('X-Bypass-Cache') != '1'):
            row = self.cache_row(barcode)
            if row and row['package_token'] == options.package_token:
                ctx.cache_hit, ctx.cached_vision = True, row['vision']
        return ctx

    def scan_endpoint(self, handler):
        @wraps(handler)
        async def wrapped(request: Request, background_tasks: BackgroundTasks):
            # Legacy and Fog requests retain their original path unless opted in.
            if request.headers.get('X-Map-Scan') != '1':
                return await handler(request, background_tasks)
            try:
                data = await request.json()
                if not isinstance(data, dict):
                    raise HTTPException(422, '請求格式不正確。')
                ctx = await run_in_threadpool(self.prepare, data, request)
            except ValidationError as error:
                raise HTTPException(422, '地圖授權或選項格式不正確。') from error
            except HTTPException:
                raise
            except Exception:
                # Map availability never blocks normal recognition.
                log.exception('Map cache unavailable; continuing recognition')
                return await handler(request, background_tasks)
            token = SCAN_CONTEXT.set(ctx)
            try:
                if ctx.options.use_shared_cache and not ctx.images and not ctx.cache_hit:
                    request.state.map_cache_status = 'SHARED-MISS'
                    return {'status': 'not_found', 'message': '沒有已核對且有效的共享資料，請拍攝包裝標示後再分析。'}
                result = await handler(request, background_tasks)
                request.state.map_cache_status = 'SHARED-HIT' if ctx.cache_hit else 'SHARED-MISS'
                if isinstance(result, dict):
                    if ctx.cache_hit and result.get('status') == 'success':
                        result['cached'] = True
                    background_tasks.add_task(self.finalize, ctx, result)
                return result
            finally:
                SCAN_CONTEXT.reset(token)
        return wrapped

    def finalize(self, ctx, result):
        if ctx.test_mode:
            return
        succeeded = result.get('status') == 'success' and 'health_score' in result
        vision = ctx.vision
        # Service outages and non-food photos are not valid environmental trials.
        valid = succeeded or bool(vision and vision.get('is_food_label') and ctx.images)
        if not valid:
            return
        db = None
        try:
            db = self.connect()
            with db, db.cursor(cursor_factory=RealDictCursor) as cur:
                product = None
                if valid_gtin(ctx.barcode):
                    cur.execute('SELECT barcode FROM products WHERE barcode=%s', (ctx.barcode,))
                    product = cur.fetchone()
                reliable = bool(product and succeeded and vision and vision.get('is_food_label') and
                                isinstance(vision.get('ingredients_list'), list) and vision['ingredients_list'])
                if reliable and ctx.options.use_shared_cache and not ctx.cache_hit:
                    # Cache only product transcription, never personalized result JSON.
                    payload = {k: vision.get(k) for k in (
                        'is_food_label', 'name', 'brand', 'manufacturer', 'ingredients_raw', 'ingredients_list',
                        'allergy_warning', 'nutrition', 'nutrition_per_serving', 'serving_size', 'serving_unit',
                        'servings_per_container', 'certification_marks', 'reject_reason')}
                    payload['_meta'] = {k: vision.get('_meta', {}).get(k) for k in (
                        'reader', 'model', 'ingredients_mode', 'ingredients_raw_is_reconstructed')}
                    digest = hashlib.sha256((ctx.barcode + self.version + json.dumps(payload, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
                    thumbnail = None
                    if ctx.options.share_store_observation and ctx.options.share_product_thumbnail and ctx.images:
                        thumbnail = self.thumbnail(ctx.images[0])
                    cur.execute('''INSERT INTO shared_recognition_cache
                        (barcode,data_version,package_token,vision,thumbnail,expires_at)
                        VALUES(%s,%s,%s,%s,%s,now()+interval '24 hours')
                        ON CONFLICT(barcode) DO UPDATE SET data_version=EXCLUDED.data_version,
                        package_token=EXCLUDED.package_token,vision=EXCLUDED.vision,
                        thumbnail=CASE WHEN shared_recognition_cache.package_token=EXCLUDED.package_token
                            THEN COALESCE(EXCLUDED.thumbnail,shared_recognition_cache.thumbnail) ELSE EXCLUDED.thumbnail END,
                        created_at=now(),expires_at=EXCLUDED.expires_at''',
                        (ctx.barcode, self.version, digest, Json(payload), thumbnail))
                elif reliable and ctx.cache_hit and ctx.options.share_store_observation and ctx.options.share_product_thumbnail and ctx.images:
                    cur.execute('''UPDATE shared_recognition_cache SET thumbnail=%s
                        WHERE barcode=%s AND data_version=%s AND package_token=%s''',
                        (self.thumbnail(ctx.images[0]), ctx.barcode, self.version, ctx.options.package_token))
                if not ctx.options.share_store_observation or not ctx.options.store_id:
                    return
                cur.execute('SELECT store_id FROM map_stores WHERE store_id=%s', (str(ctx.options.store_id),))
                if not cur.fetchone():
                    return
                # One store/product (or exact unbarcoded image) per 15-minute bucket.
                identity = ctx.barcode if valid_gtin(ctx.barcode) else hashlib.sha256(''.join(ctx.images).encode()).hexdigest()
                key = hashlib.sha256(f'{ctx.options.store_id}:{identity}:{int(time.time())//900}'.encode()).hexdigest()
                image_attempted = bool(ctx.images and not ctx.cache_hit and vision)
                metrics = quality_metrics(ctx.images) if image_attempted else {}
                cur.execute('''INSERT INTO map_scan_events
                    (event_id,store_id,product_barcode,cache_hit,recognition_success,image_attempted,quality_metrics,dedupe_key)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(dedupe_key) DO NOTHING''',
                    (str(uuid4()), str(ctx.options.store_id), ctx.barcode if product else None,
                     ctx.cache_hit, succeeded, image_attempted, Json(metrics), key))
        except Exception:
            log.exception('Map observation/cache write failed; scan result retained')
        finally:
            if db:
                db.close()

    @staticmethod
    def thumbnail(encoded):
        raw = base64.b64decode(encoded.split(',', 1)[-1], validate=True)
        if len(raw) > 15*1024**2:
            return None
        with Image.open(io.BytesIO(raw)) as image:
            if image.width*image.height > 40_000_000:
                return None
            image = ImageOps.exif_transpose(image).convert('RGB')
            image.thumbnail((240, 240))
            out = io.BytesIO()
            image.save(out, 'JPEG', quality=80)  # No original metadata/EXIF.
            return out.getvalue()

    def discover(self, query):
        # No device coordinates are persisted. Only public OSM shop coordinates.
        key = (round(query.latitude, 3), round(query.longitude, 3), query.radius_m)
        with self.discovery_lock:
            previous = self.discovery_cache.get(key)
            if previous and previous['until'] > time.monotonic():
                return previous['warning']
            if len(self.discovery_cache) >= 256:
                self.discovery_cache = {k: v for k, v in self.discovery_cache.items() if v['until'] > time.monotonic()}
                if len(self.discovery_cache) >= 256:
                    self.discovery_cache.pop(next(iter(self.discovery_cache)))
        if not self.discovery_slots.acquire(blocking=False):
            return '附近商店來源處理中，仍可查看已有紀錄，請稍後再試。'
        q = (f'[out:json][timeout:8];nwr["shop"~"^(supermarket|convenience|grocery|organic|health_food)$"]'
             f'(around:{query.radius_m},{round(query.latitude,3)},{round(query.longitude,3)});out center tags 80;')
        try:
            r = requests.post(OVERPASS_URL, data={'data': q},
                              headers={'User-Agent': 'PackMeow/1.0 (FoodScanIoT nearby stores)'}, timeout=(3, 10))
            r.raise_for_status()
            elements = r.json().get('elements', [])
            db = self.connect()
            try:
                with db, db.cursor() as cur:
                    for element in elements[:80]:
                        tags = element.get('tags', {})
                        name = tags.get('name:zh') or tags.get('name') or tags.get('brand')
                        center = element.get('center') or element
                        lat, lon = center.get('lat'), center.get('lon')
                        if (not name or not isinstance(lat, (int,float)) or not isinstance(lon, (int,float))
                                or not math.isfinite(lat) or not math.isfinite(lon) or not -90 <= lat <= 90 or not -180 <= lon <= 180):
                            continue
                        external = f"osm:{element['type']}:{element['id']}"
                        address = ''.join(tags.get('addr:'+k, '') for k in ('city', 'district', 'suburb', 'street', 'housenumber'))
                        cur.execute('''INSERT INTO map_stores(store_id,external_place_id,name,latitude,longitude,address,source)
                            VALUES(%s,%s,%s,%s,%s,%s,'osm') ON CONFLICT(external_place_id) DO UPDATE
                            SET name=EXCLUDED.name,address=EXCLUDED.address,latitude=EXCLUDED.latitude,
                            longitude=EXCLUDED.longitude,last_updated=now()''',
                            (str(uuid5(NAMESPACE_URL, external)), external, name[:120], lat, lon, address[:300]))
                with self.discovery_lock:
                    self.discovery_cache[key] = {'until': time.monotonic()+3600, 'warning': None}
            finally:
                db.close()
            return None
        except (requests.RequestException, ValueError, KeyError):
            warning = '附近商店來源暫時無法連線，仍可查看已有商店或在地圖長按新增。'
            with self.discovery_lock:
                self.discovery_cache[key] = {'until': time.monotonic()+60, 'warning': warning}
            return warning
        finally:
            self.discovery_slots.release()

    def nearby(self, query):
        warning = self.discover(query) if query.discover else None
        delta = query.radius_m / 111000
        lon_delta = min(180, delta/max(.01, math.cos(math.radians(query.latitude))))
        db = self.connect()
        try:
            with db.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('''SELECT s.*,to_jsonb(t) AS statistics FROM map_stores s
                    LEFT JOIN map_store_statistics t USING(store_id)
                    WHERE latitude BETWEEN %s AND %s AND longitude BETWEEN %s AND %s LIMIT 300''',
                    (query.latitude-delta, query.latitude+delta, query.longitude-lon_delta, query.longitude+lon_delta))
                rows = cur.fetchall()
            stores = []
            for row in rows:
                distance = distance_m(query.latitude, query.longitude, row['latitude'], row['longitude'])
                if distance > query.radius_m:
                    continue
                stats = row.pop('statistics') or {}
                # jsonb timestamps are strings, normalize for publication helper.
                if isinstance(stats.get('last_updated'), str):
                    stats['last_updated'] = datetime.fromisoformat(stats['last_updated'])
                row.update(statistics=public_statistics(stats), distance_m=round(distance), store_id=str(row['store_id']))
                row['last_updated'] = row['last_updated'].date().isoformat()
                stores.append(dict(row))
            stores.sort(key=lambda s: s['distance_m'])
            return {'stores': stores[:80], 'warning': warning,
                    'attribution': '商店資料 © OpenStreetMap contributors (ODbL)',
                    'privacy': {'minimum_samples': MIN_SAMPLES, 'minimum_days': MIN_DAYS}}
        finally:
            db.close()

    def store_details(self, store_id):
        db = self.connect()
        try:
            with db.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('SELECT * FROM map_stores WHERE store_id=%s', (str(store_id),))
                store = cur.fetchone()
                if not store:
                    raise HTTPException(404, '找不到這間商店。')
                cur.execute('SELECT * FROM map_store_statistics WHERE store_id=%s', (str(store_id),))
                stats = public_statistics(cur.fetchone())
                products = []
                if stats['publication_status'] == 'published':
                    cur.execute('''SELECT p.barcode,p.name,p.manufacturer,r.observation_count,
                        (r.last_seen_at AT TIME ZONE 'UTC')::date AS last_seen_at,
                        (c.barcode IS NOT NULL) AS shared_cache_available,(c.thumbnail IS NOT NULL) AS has_thumbnail
                        FROM map_product_store_relations r JOIN products p ON p.barcode=r.product_barcode
                        LEFT JOIN shared_recognition_cache c ON c.barcode=p.barcode AND c.data_version=%s AND c.expires_at>now()
                        WHERE r.store_id=%s AND r.observation_count>=%s AND r.observation_days>=%s
                        ORDER BY r.last_seen_at DESC LIMIT 100''',
                        (self.version, str(store_id), PRODUCT_SAMPLES, PRODUCT_DAYS))
                    products = [dict(p) for p in cur.fetchall()]
                store['last_updated'] = store['last_updated'].date().isoformat()
                return {'store': dict(store), 'statistics': stats, 'products': products,
                        'product_publication_threshold': {'samples': PRODUCT_SAMPLES, 'days': PRODUCT_DAYS}}
        finally:
            db.close()


service = MapService()


def cached_vision():
    ctx = SCAN_CONTEXT.get()
    return ctx.cached_vision if ctx else None


def capture_vision(vision):
    ctx = SCAN_CONTEXT.get()
    if ctx:
        ctx.vision = vision


def install(app, connect, require_api_key):
    service.connect = connect
    router = APIRouter(prefix='/api/map', dependencies=[Depends(require_api_key)])

    @app.on_event('startup')
    def setup():
        try:
            service.initialize()
        except Exception:
            log.exception('Map migration unavailable; scan endpoints remain usable')

    @router.post('/stores/nearby')
    def nearby(query: Nearby):
        return service.nearby(query)

    @router.post('/stores')
    def create_store(value: NewStore):
        if not value.public_place_confirmed or not value.name.strip():
            raise HTTPException(422, '請確認這是公開商店並填寫名稱。')
        name = value.name.strip()
        store_id = uuid5(NAMESPACE_URL, f'packmeow:{name.casefold()}:{value.latitude:.5f}:{value.longitude:.5f}')
        db = connect()
        try:
            with db, db.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('''SELECT * FROM map_stores WHERE lower(name)=lower(%s)
                    AND abs(latitude-%s)<0.0001 AND abs(longitude-%s)<0.0001 LIMIT 1''',
                    (name, value.latitude, value.longitude))
                row = cur.fetchone()
                if row:
                    return dict(row)
                cur.execute('''INSERT INTO map_stores(store_id,name,latitude,longitude,address,source)
                    VALUES(%s,%s,%s,%s,%s,'community') ON CONFLICT(store_id) DO UPDATE SET name=EXCLUDED.name
                    RETURNING *''', (str(store_id), name, value.latitude, value.longitude, value.address.strip()))
                return dict(cur.fetchone())
        finally:
            db.close()

    @router.get('/stores/{store_id}')
    def details(store_id: UUID):
        return service.store_details(store_id)

    @router.get('/cache/{barcode}')
    def lookup_cache(barcode: str):
        row = service.cache_row(barcode)
        if not row:
            return {'available': False}
        vision = row['vision']
        return {'available': True, 'barcode': barcode, 'package_token': row['package_token'],
                'data_version': row['data_version'], 'expires_at': row['expires_at'],
                'product': {k: vision.get(k) for k in ('name', 'manufacturer', 'ingredients_list', 'nutrition')},
                'verification': 'machine_transcription_requires_package_confirmation'}

    @router.get('/cache/{barcode}/thumbnail')
    def thumbnail(barcode: str):
        row = service.cache_row(barcode)
        if not row or not row.get('thumbnail'):
            raise HTTPException(404, '沒有已授權的商品縮圖。')
        return Response(bytes(row['thumbnail']), media_type='image/jpeg', headers={'Cache-Control': 'private,max-age=300'})

    @router.get('/products/{barcode}')
    def product(barcode: str):
        if not valid_gtin(barcode):
            raise HTTPException(422, '商品條碼格式不正確。')
        db = connect()
        try:
            with db.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('''SELECT barcode,name,manufacturer,ingredients_list,
                    calories,protein,fat,saturated_fat,carbohydrates,sugar,fiber,sodium
                    FROM products WHERE barcode=%s''', (barcode,))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(404, '目前沒有這項商品資訊。')
                ingredients = row['ingredients_list']
                if isinstance(ingredients, str):
                    try:
                        ingredients = json.loads(ingredients)
                    except ValueError:
                        ingredients = []
                return {'barcode': row['barcode'], 'name': row['name'], 'manufacturer': row['manufacturer'],
                        'ingredients_list': ingredients if isinstance(ingredients, list) else [],
                        'nutrition': {k: row[k] for k in ('calories','protein','fat','saturated_fat','carbohydrates','sugar','fiber','sodium')}}
        finally:
            db.close()

    app.include_router(router)
