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
            'confirmed_by_operator': True, 'offers': [{'offer_id': 'blocked', 'quest_name': 'Unavailable', 'points': 500,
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
        self.client.put(url, json={'confirmed_by_operator': True, 'offers': [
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


    def test_bulk_recommendations_cover_multiple_nests_and_target_met(self):
        event_id = self.event['id']
        observed = self.client.put(
            f'/api/showdown/events/{event_id}/quest-offers',
            json={'confirmed_by_operator': True, 'offers': [
                {'offer_id': 'fit', 'quest_name': 'Fit', 'points': 400},
                {'offer_id': 'large', 'quest_name': 'Large', 'points': 900},
                {'offer_id': 'full', 'quest_name': 'Full target', 'points': 2400},
            ]},
        )
        self.assertEqual(observed.status_code, 200)
        self.client.put(f'/api/showdown/events/{event_id}/nests/almost-done',
                        json={'points': 2000})
        self.client.put(f'/api/showdown/events/{event_id}/nests/done',
                        json={'points': 2400})
        response = self.client.post(
            f'/api/showdown/events/{event_id}/recommendations',
            json={'nest_ids': ['fresh', 'almost-done', 'done']},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['requested_nests'], 3)
        by_id = {item['nest_id']: item for item in data['recommendations']}
        self.assertEqual(by_id['fresh']['recommendation']['offer_id'], 'full')
        self.assertEqual(by_id['almost-done']['recommendation']['offer_id'], 'fit')
        self.assertTrue(by_id['done']['target_met'])
        self.assertIsNone(by_id['done']['recommendation'])
        self.assertIn('no quest acceptance', data['board_control'])

    def test_bulk_recommendations_reject_duplicate_and_empty_nest_ids(self):
        url = f'/api/showdown/events/{self.event["id"]}/recommendations'
        duplicate = self.client.post(url, json={'nest_ids': ['same', 'same']})
        empty = self.client.post(url, json={'nest_ids': ['  ']})
        self.assertEqual(duplicate.status_code, 422)
        self.assertEqual(empty.status_code, 422)

    def test_bulk_recommendations_reject_more_than_fleet_limit(self):
        response = self.client.post(
            f'/api/showdown/events/{self.event["id"]}/recommendations',
            json={'nest_ids': [f'nest-{i}' for i in range(5761)]},
        )
        self.assertEqual(response.status_code, 422)


    def test_empty_operator_confirmed_snapshot_clears_the_board(self):
        event_id = self.event['id']
        url = f'/api/showdown/events/{event_id}/quest-offers'
        first = self.client.put(url, json={
            'confirmed_by_operator': True,
            'offers': [
                {'offer_id': 'board-1', 'quest_name': 'Old offer', 'points': 600}
            ],
        })
        self.assertEqual(first.status_code, 200)
        cleared = self.client.put(url, json={
            'confirmed_by_operator': True,
            'offers': [],
        })
        self.assertEqual(cleared.status_code, 200)
        self.assertEqual(cleared.json()['observed_offers'], 0)
        self.assertEqual(cleared.json()['available_offers'], 0)

        with __import__('app.database', fromlist=['connect']).connect() as db:
            old = db.execute(
                'SELECT available FROM showdown_quest_offers WHERE event_id=? AND offer_id=?',
                (event_id, 'board-1'),
            ).fetchone()
        self.assertEqual(old['available'], 0)

        recommendation = self.client.get(
            f'/api/showdown/events/{event_id}/nests/nest-1/recommendation'
        ).json()
        self.assertIsNone(recommendation['recommendation'])
        self.assertIn('No fresh', recommendation['reason'])


if __name__ == '__main__':
    unittest.main()
