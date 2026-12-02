import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app


class ShowdownQuestRecommendationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ['MONKEY_BOT_DB'] = str(Path(self.temp.name) / 'test.sqlite3')
        os.environ['MONKEY_BOT_API_TOKEN'] = 'test-only-token'
        self.context = TestClient(app, headers={'Authorization': 'Bearer test-only-token'})
        self.client = self.context.__enter__()
        starts = datetime.now(timezone.utc)
        self.event = self.client.post('/api/showdown/events', json={
            'name': 'Quest test',
            'starts_at': starts.isoformat(),
            'ends_at': (starts + timedelta(days=7)).isoformat(),
        }).json()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop('MONKEY_BOT_DB', None)
        os.environ.pop('MONKEY_BOT_API_TOKEN', None)
        self.temp.cleanup()

    def test_recommends_smallest_offer_that_meets_remaining_target(self):
        event_id = self.event['id']
        observed = self.client.put(f'/api/showdown/events/{event_id}/quest-offers', json={
            'confirmed_by_operator': True, 'offers': [
                {'offer_id': 'small', 'quest_name': 'Small quest', 'points': 200},
                {'offer_id': 'fit', 'quest_name': 'Best fit', 'points': 400},
                {'offer_id': 'large', 'quest_name': 'Large quest', 'points': 900},
            ]
        })
        self.assertEqual(observed.status_code, 200)
        self.assertEqual(observed.json()['available_offers'], 3)
        progress = self.client.put(f'/api/showdown/events/{event_id}/nests/nest-1', json={
            'points': 2000
        })
        self.assertEqual(progress.status_code, 200)
        recommendation = self.client.get(
            f'/api/showdown/events/{event_id}/nests/nest-1/recommendation'
        ).json()
        self.assertEqual(recommendation['points_remaining'], 400)
        self.assertEqual(recommendation['recommendation']['offer_id'], 'fit')
        self.assertIn('does not accept', recommendation['action_required'])

    def test_unavailable_offer_is_not_recommended_and_target_met_needs_no_offer(self):
        event_id = self.event['id']
        self.client.put(f'/api/showdown/events/{event_id}/quest-offers', json={
            'offers': [{'offer_id': 'blocked', 'quest_name': 'Unavailable', 'points': 500,
                        'available': False}]
        })
        no_offer = self.client.get(
            f'/api/showdown/events/{event_id}/nests/nest-2/recommendation'
        ).json()
        self.assertIsNone(no_offer['recommendation'])
        self.client.put(f'/api/showdown/events/{event_id}/nests/nest-2', json={'points': 2400})
        complete = self.client.get(
            f'/api/showdown/events/{event_id}/nests/nest-2/recommendation'
        ).json()
        self.assertTrue(complete['target_met'])
        self.assertIsNone(complete['recommendation'])


    def test_latest_board_snapshot_retires_omitted_offers(self):
        event_id = self.event['id']
        url = f'/api/showdown/events/{event_id}/quest-offers'
        self.client.put(url, json={'confirmed_by_operator': True, 'offers': [
            {'offer_id': 'old', 'quest_name': 'Old offer', 'points': 500},
            {'offer_id': 'keep', 'quest_name': 'Keep offer', 'points': 700},
        ]})
        self.client.put(url, json={'offers': [
            {'offer_id': 'keep', 'quest_name': 'Keep offer', 'points': 700},
        ]})
        with __import__('app.database', fromlist=['connect']).connect() as db:
            old = db.execute(
                'SELECT available FROM showdown_quest_offers WHERE event_id=? AND offer_id=?',
                (event_id, 'old')
            ).fetchone()
        self.assertEqual(old['available'], 0)


    def test_unconfirmed_offer_snapshot_is_rejected(self):
        response = self.client.put(
            f"/api/showdown/events/{self.event['id']}/quest-offers",
            json={'confirmed_by_operator': False, 'offers': [
                {'offer_id': 'guess', 'quest_name': 'OCR guess', 'points': 500}
            ]},
        )
        self.assertEqual(response.status_code, 422)

    def test_missing_confirmation_is_rejected(self):
        response = self.client.put(
            f"/api/showdown/events/{self.event['id']}/quest-offers",
            json={'offers': [
                {'offer_id': 'guess', 'quest_name': 'OCR guess', 'points': 500}
            ]},
        )
        self.assertEqual(response.status_code, 422)

    def test_duplicate_offer_ids_rejected(self):
        response = self.client.put(f"/api/showdown/events/{self.event['id']}/quest-offers", json={
            'offers': [
                {'offer_id': 'same', 'quest_name': 'A', 'points': 100},
                {'offer_id': 'same', 'quest_name': 'B', 'points': 200},
            ]
        })
        self.assertEqual(response.status_code, 422)


if __name__ == '__main__':
    unittest.main()
