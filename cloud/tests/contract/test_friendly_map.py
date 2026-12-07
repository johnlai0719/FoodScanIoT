"""Pure checks plus optional isolated PostgreSQL integration.

Set MAP_TEST_DATABASE_URL for integration. A temporary schema is created and removed;
the public product/store tables are never used or changed by these fixtures.
"""
import base64
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
import psycopg2
from psycopg2 import sql
from PIL import Image

import friendly_map as M

GTIN = '4006381333931'
VISION = {'is_food_label': True, 'name': '隔離測試商品', 'manufacturer': '測試廠商',
          'ingredients_list': ['鹽', '糖'], 'ingredients_raw': '鹽、糖', 'allergy_warning': None,
          'nutrition': {'calories': 100, 'protein': 0, 'fat': 0, 'saturated_fat': 0, 'sugar': 0, 'sodium': 0},
          '_meta': {'reader': 'fixture'}}


def image():
    out = io.BytesIO()
    Image.new('RGB', (32, 32), 'white').save(out, 'JPEG')
    return base64.b64encode(out.getvalue()).decode()


class PureMapTests(unittest.TestCase):
    def test_fog_forwards_only_nonidentifying_map_options(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('map_test_fog_transforms', Path(__file__).resolve().parents[3] / 'fog/transforms.py')
        transforms = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(transforms)
        result = transforms.mask_sensitive_data({'location': {'latitude': 25}, 'user_conditions': {'group': 'private'},
            'map_context': {'store_id': 'public-store', 'share_store_observation': True,
                            'latitude': 25, 'device_id': 'private', 'user_conditions': {'group': 'private'}}})
        self.assertNotIn('location', result)
        self.assertNotIn('user_conditions', result)
        self.assertEqual(result['map_context'], {'store_id': 'public-store', 'share_store_observation': True})

    def test_gtin_checksum_and_test_identifiers(self):
        self.assertTrue(M.valid_gtin(GTIN))
        for value in ('TEST', 'IMG_123', '4006381333932', '４００６３８１３３３９３１', '', None):
            self.assertFalse(M.valid_gtin(value))

    def test_low_samples_suppress_statistics_and_never_invent_scores(self):
        stats = M.public_statistics({'total_valid_scans': 9, 'observation_days': 5, 'cache_hit_count': 9})
        self.assertIsNone(stats['cache_hit_rate'])
        self.assertIsNone(stats['total_valid_scans'])
        self.assertIsNone(stats['friendliness']['score'])
        self.assertIsNone(stats['friendliness']['prediction'])

    def test_sample_threshold_also_requires_multiple_days(self):
        stats = M.public_statistics({'total_valid_scans': 100, 'observation_days': 1})
        self.assertEqual(stats['publication_status'], 'collecting')

    def test_cache_hits_do_not_become_environment_successes(self):
        stats = M.public_statistics({'total_valid_scans': 10, 'observation_days': 3,
            'cache_hit_count': 8, 'environment_samples': 2, 'environment_days': 1,
            'recognition_success_count': 2})
        self.assertEqual(stats['cache_hit_rate'], .8)
        self.assertIsNone(stats['friendliness']['recognition_success_rate'])

    def test_measured_environment_rate_without_score_or_prediction(self):
        stats = M.public_statistics({'total_valid_scans': 20, 'observation_days': 3,
            'cache_hit_count': 10, 'environment_samples': 10, 'environment_days': 3,
            'recognition_success_count': 8, 'last_updated': datetime.now(timezone.utc)})
        self.assertEqual(stats['friendliness']['recognition_success_rate'], .8)
        self.assertEqual(stats['friendliness']['status'], 'uncalibrated')
        self.assertIsNone(stats['friendliness']['score'])

    def test_quality_proxies_are_measurements_not_scores(self):
        metrics = M.quality_metrics([image()])
        self.assertEqual(metrics['luminance_mean'], 255)
        self.assertEqual(metrics['bright_pixel_fraction'], 1)
        self.assertEqual(metrics['edge_variance'], 0)
        self.assertEqual(M.quality_metrics(['invalid']), {})

    def test_discovery_failure_is_cached_with_warning(self):
        import requests
        service = M.MapService()
        query = M.Nearby(latitude=25, longitude=121, discover=True)
        with patch.object(M.requests, 'post', side_effect=requests.ConnectionError) as post:
            first = service.discover(query)
            self.assertIsNotNone(first)
            self.assertEqual(service.discover(query), first)
            self.assertEqual(post.call_count, 1)

    def test_thumbnail_removes_metadata(self):
        out = io.BytesIO()
        exif = Image.Exif(); exif[315] = 'private fixture metadata'
        Image.new('RGB', (800, 600)).save(out, 'JPEG', exif=exif)
        thumb = M.MapService.thumbnail(base64.b64encode(out.getvalue()).decode())
        self.assertNotIn(b'private fixture metadata', thumb)
        with Image.open(io.BytesIO(thumb)) as small:
            self.assertLessEqual(max(small.size), 240)
            self.assertFalse(small.getexif())


@unittest.skipUnless(os.getenv('MAP_TEST_DATABASE_URL'), 'Requires a dedicated temporary PostgreSQL schema')
class MapDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schema = 'map_test_' + uuid4().hex
        admin = psycopg2.connect(os.environ['MAP_TEST_DATABASE_URL'])
        admin.autocommit = True
        with admin.cursor() as cur:
            cur.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(cls.schema)))
        admin.close()
        def connect():
            db = psycopg2.connect(os.environ['MAP_TEST_DATABASE_URL'])
            with db.cursor() as cur:
                cur.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(cls.schema)))
            return db
        cls.connect = staticmethod(connect)
        db = connect()
        with db, db.cursor() as cur:
            cur.execute('''CREATE TABLE products(barcode varchar(50) PRIMARY KEY,name text,manufacturer text,
                ingredients_list json,calories float,protein float,fat float,saturated_fat float,
                carbohydrates float,sugar float,fiber float,sodium float)''')
        db.close()
        app = FastAPI()
        def auth(request: Request):
            if request.headers.get('X-API-Key') != 'fixture-key':
                raise HTTPException(401)
        M.install(app, connect, auth)
        cls.provider_calls = 0
        @app.post('/api/analyze', dependencies=[Depends(auth)])
        @M.service.scan_endpoint
        async def analyze(request: Request, background_tasks: BackgroundTasks):
            body = await request.json()
            raw = M.cached_vision()
            if raw is None:
                cls.provider_calls += 1
                raw = json.loads(json.dumps(VISION))
            M.capture_vision(raw)
            return {'status': 'success', 'health_score': 0, 'cached': False}
        cls.client_context = TestClient(app)
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        assert cls.schema.startswith('map_test_') and len(cls.schema) == 41
        db = psycopg2.connect(os.environ['MAP_TEST_DATABASE_URL']); db.autocommit = True
        with db.cursor() as cur:
            cur.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(cls.schema)))
        db.close()

    def setUp(self):
        db = self.connect()
        with db, db.cursor() as cur:
            cur.execute('TRUNCATE map_scan_events,shared_recognition_cache,map_stores,products CASCADE')
            cur.execute('INSERT INTO products(barcode,name,ingredients_list,calories,protein,fat,saturated_fat,sugar,sodium) VALUES(%s,%s,%s,100,0,0,0,0,0)',
                        (GTIN, '隔離測試商品', json.dumps(['鹽', '糖'])))
        db.close()
        self.headers = {'X-API-Key': 'fixture-key', 'X-Map-Scan': '1'}
        self.store = self.client.post('/api/map/stores', headers=self.headers, json={
            'name': '僅存在測試schema的商店', 'latitude': 25, 'longitude': 121,
            'public_place_confirmed': True}).json()

    def scan(self, options, headers=None):
        return self.client.post('/api/analyze', headers=headers or self.headers, json={
            'barcode': GTIN, 'label_images': [image()], 'map_context': options})

    def count(self, table):
        self.assertIn(table, ('map_scan_events', 'shared_recognition_cache'))
        db = self.connect()
        try:
            with db.cursor() as cur:
                cur.execute(sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(table)))
                return cur.fetchone()[0]
        finally: db.close()

    def test_authentication_is_required_for_maps(self):
        self.assertEqual(self.client.post('/api/map/stores/nearby', json={'latitude': 25, 'longitude': 121}).status_code, 401)

    def test_opt_out_does_not_write_store_observation(self):
        self.assertEqual(self.scan({'use_shared_cache': True}).status_code, 200)
        self.assertEqual(self.count('map_scan_events'), 0)
        self.assertEqual(self.count('shared_recognition_cache'), 1)

    def test_nearby_uses_registered_stores_without_automatic_discovery(self):
        with patch.object(M.requests, 'post') as post:
            response = self.client.post('/api/map/stores/nearby', headers=self.headers,
                json={'latitude': 25, 'longitude': 121, 'discover': False})
            self.assertEqual(response.status_code, 200)
            stores = response.json()['stores']
            self.assertEqual(len(stores), 1)
            self.assertEqual(stores[0]['store_id'], self.store['store_id'])
            self.assertEqual(stores[0]['distance_m'], 0)
            self.assertIsNone(stores[0]['statistics']['cache_hit_rate'])
            post.assert_not_called()

    def test_consent_required_and_server_rejects_client_cache_data(self):
        self.assertEqual(self.scan({'share_store_observation': True, 'store_id': self.store['store_id']}).status_code, 422)
        bad = self.client.post('/api/analyze', headers=self.headers, json={
            'barcode': GTIN, 'cached_result': {'cache_hit': True}, 'map_context': {'use_shared_cache': True}})
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(self.count('map_scan_events'), 0)

    def test_deduplicate_repeated_store_product_scans(self):
        options = {'store_id': self.store['store_id'], 'share_store_observation': True, 'consent_version': 'store-share-v1'}
        self.scan(options); self.scan(options)
        self.assertEqual(self.count('map_scan_events'), 1)
        details = self.client.get('/api/map/stores/'+self.store['store_id'], headers=self.headers).json()
        self.assertIsNone(details['statistics']['total_valid_scans'])
        self.assertEqual(details['products'], [])

    def test_version_expiry_and_confirmation_guard_shared_cache(self):
        self.scan({'use_shared_cache': True})
        cache = self.client.get('/api/map/cache/'+GTIN, headers=self.headers).json()
        self.assertTrue(cache['available'])
        calls = self.provider_calls
        result = self.scan({'use_shared_cache': True, 'package_confirmed': True, 'package_token': cache['package_token']})
        self.assertTrue(result.json()['cached'])
        self.assertEqual(self.provider_calls, calls)
        self.scan({'use_shared_cache': True, 'package_token': cache['package_token']})
        self.assertEqual(self.provider_calls, calls+1)
        with patch.object(M.service, 'version', 'changed-data-version'):
            self.assertFalse(self.client.get('/api/map/cache/'+GTIN, headers=self.headers).json()['available'])
        db = self.connect()
        with db, db.cursor() as cur:
            cur.execute("UPDATE shared_recognition_cache SET expires_at=now()-interval '1 second'")
        db.close()
        self.assertFalse(self.client.get('/api/map/cache/'+GTIN, headers=self.headers).json()['available'])

    def test_bypass_cache_really_calls_recognition(self):
        self.scan({'use_shared_cache': True})
        cache = self.client.get('/api/map/cache/'+GTIN, headers=self.headers).json()
        calls = self.provider_calls
        result = self.scan({'use_shared_cache': True, 'package_confirmed': True, 'package_token': cache['package_token']},
                           {**self.headers, 'X-Bypass-Cache': '1'})
        self.assertFalse(result.json()['cached'])
        self.assertEqual(self.provider_calls, calls+1)

    def test_barcode_only_requires_confirmed_current_cache(self):
        response = self.client.post('/api/analyze', headers=self.headers, json={
            'barcode': GTIN, 'map_context': {'use_shared_cache': True}})
        self.assertEqual(response.json()['status'], 'not_found')
        self.scan({'use_shared_cache': True})
        cache = self.client.get('/api/map/cache/'+GTIN, headers=self.headers).json()
        calls = self.provider_calls
        response = self.client.post('/api/analyze', headers=self.headers, json={
            'barcode': GTIN, 'map_context': {'use_shared_cache': True,
                'package_token': cache['package_token'], 'package_confirmed': True}})
        self.assertTrue(response.json()['cached'])
        self.assertEqual(self.provider_calls, calls)

    def test_thumbnail_requires_separate_consent(self):
        options = {'use_shared_cache': True, 'store_id': self.store['store_id'],
                   'share_store_observation': True, 'consent_version': 'store-share-v1'}
        self.scan(options)
        self.assertIsNone(M.service.cache_row(GTIN)['thumbnail'])
        self.scan({**options, 'share_product_thumbnail': True})
        self.assertIsNotNone(M.service.cache_row(GTIN)['thumbnail'])

    def test_global_cache_does_not_depend_on_store(self):
        self.scan({'use_shared_cache': True})
        cache = self.client.get('/api/map/cache/'+GTIN, headers=self.headers).json()
        other = self.client.post('/api/map/stores', headers=self.headers, json={
            'name': '另一間隔離測試商店', 'latitude': 26, 'longitude': 120, 'public_place_confirmed': True}).json()
        result = self.scan({'use_shared_cache': True, 'package_confirmed': True, 'package_token': cache['package_token'],
            'store_id': other['store_id'], 'share_store_observation': True, 'consent_version': 'store-share-v1'})
        self.assertTrue(result.json()['cached'])
        db = self.connect()
        with db.cursor() as cur:
            cur.execute('SELECT cache_hit,image_attempted FROM map_scan_events')
            self.assertEqual(cur.fetchone(), (True, False))
        db.close()

    def test_testers_do_not_seed_real_shared_statistics(self):
        self.scan({'use_shared_cache': True, 'store_id': self.store['store_id'], 'share_store_observation': True,
                   'consent_version': 'store-share-v1'}, {**self.headers, 'X-Tester-Id': 'fixture'})
        self.assertEqual(self.count('map_scan_events'), 0)
        self.assertEqual(self.count('shared_recognition_cache'), 0)

    def test_no_identity_images_or_personalized_result_in_cache(self):
        self.scan({'use_shared_cache': True})
        row = M.service.cache_row(GTIN)
        self.assertIsNone(row['thumbnail'])
        for key in ('health_score','user_conditions','label_images','store_id','latitude','longitude'):
            self.assertNotIn(key, row['vision'])

    def test_published_thresholds_and_null_score(self):
        db = self.connect()
        with db, db.cursor() as cur:
            for n in range(12):
                cur.execute('''INSERT INTO map_scan_events(event_id,store_id,product_barcode,cache_hit,
                    recognition_success,image_attempted,created_at,dedupe_key)
                    VALUES(%s,%s,%s,false,true,true,now()-(%s*interval '1 day'),%s)''',
                    (str(uuid4()), self.store['store_id'], GTIN, n%3, uuid4().hex))
        db.close()
        details = self.client.get('/api/map/stores/'+self.store['store_id'], headers=self.headers).json()
        self.assertEqual(details['statistics']['total_valid_scans'], 12)
        self.assertEqual(details['statistics']['friendliness']['recognition_success_rate'], 1)
        self.assertIsNone(details['statistics']['friendliness']['score'])
        self.assertEqual(len(details['products']), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
