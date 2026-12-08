"""Player registration and authentication tests."""

import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from app.main import app


class PlayerAuthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ['MONKEY_BOT_DB'] = str(Path(self.temp.name) / 'players.sqlite3')
        os.environ['MONKEY_BOT_API_TOKEN'] = 'admin-test-token'
        os.environ['MONKEY_BOT_ALLOW_SIGNUP'] = 'true'
        self.context = TestClient(app)
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        for key in ('MONKEY_BOT_DB', 'MONKEY_BOT_API_TOKEN', 'MONKEY_BOT_ALLOW_SIGNUP'):
            os.environ.pop(key, None)
        self.temp.cleanup()

    def register(self, email='player@example.test'):
        return self.client.post('/api/auth/register', json={
            'email': email,
            'password': 'a-long-test-password-123',
            'workspace_name': 'My Ant Legion Team',
        })

    def test_registration_creates_player_workspace_and_owner_membership(self):
        response = self.register()
        self.assertEqual(response.status_code, 201)
        body = response.json()
        self.assertEqual(body['user']['email'], 'player@example.test')
        self.assertEqual(body['workspace']['name'], 'My Ant Legion Team')
        self.assertEqual(body['workspace']['role'], 'owner')
        self.assertTrue(body['access_token'].startswith('mbu_'))
        player = self.client.get('/api/users/me', headers={
            'Authorization': 'Bearer ' + body['access_token']
        })
        self.assertEqual(player.status_code, 200)
        self.assertEqual(player.json()['workspaces'][0]['role'], 'owner')

    def test_registration_is_disabled_by_default(self):
        os.environ['MONKEY_BOT_ALLOW_SIGNUP'] = 'false'
        response = self.register()
        self.assertEqual(response.status_code, 403)

    def test_registration_rejects_short_password(self):
        response = self.client.post('/api/auth/register', json={
            'email': 'weak@example.test', 'password': 'short',
            'workspace_name': 'Weak Workspace',
        })
        self.assertEqual(response.status_code, 422)

    def test_duplicate_email_is_rejected_case_insensitively(self):
        self.assertEqual(self.register().status_code, 201)
        duplicate = self.register('PLAYER@example.test')
        self.assertEqual(duplicate.status_code, 409)

    def test_login_issues_a_new_player_token(self):
        self.assertEqual(self.register().status_code, 201)
        login = self.client.post('/api/auth/login', json={
            'email': 'PLAYER@example.test',
            'password': 'a-long-test-password-123',
        })
        self.assertEqual(login.status_code, 200)
        token = login.json()['access_token']
        me = self.client.get('/api/users/me', headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()['user']['email'], 'player@example.test')

    def test_login_rejects_wrong_password_without_disclosing_user_existence(self):
        self.assertEqual(self.register().status_code, 201)
        wrong = self.client.post('/api/auth/login', json={
            'email': 'player@example.test', 'password': 'wrong-password',
        })
        missing = self.client.post('/api/auth/login', json={
            'email': 'missing@example.test', 'password': 'wrong-password',
        })
        self.assertEqual(wrong.status_code, 401)
        self.assertEqual(missing.status_code, 401)
        self.assertEqual(wrong.json(), missing.json())

    def test_player_token_can_read_workspace_scoped_accounts(self):
        registration = self.register().json()
        response = self.client.get('/api/accounts', headers={
            'Authorization': 'Bearer ' + registration['access_token'],
            'X-Monkey-Workspace': registration['workspace']['id'],
        })
        self.assertEqual(response.status_code, 200)

    def test_workspace_owner_can_invite_another_player(self):
        owner = self.register('owner@example.test').json()
        guest = self.register('guest@example.test').json()
        owner_headers = {'Authorization': 'Bearer ' + owner['access_token']}
        guest_headers = {'Authorization': 'Bearer ' + guest['access_token']}
        invite = self.client.post(
            '/api/workspaces/' + owner['workspace']['id'] + '/invites',
            headers=owner_headers,
            json={'role': 'member', 'expires_in_days': 7},
        )
        self.assertEqual(invite.status_code, 201)
        self.assertNotIn('token_hash', invite.json())
        accepted = self.client.post(
            '/api/auth/accept-invite',
            headers=guest_headers,
            json={'invite_token': invite.json()['invite_token']},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(accepted.json()['role'], 'member')
        workspaces = self.client.get('/api/users/me', headers=guest_headers).json()['workspaces']
        self.assertEqual(len(workspaces), 2)
        self.assertEqual(
            self.client.get(
                '/api/workspaces/' + owner['workspace']['id'] + '/invites',
                headers=owner_headers,
            ).status_code,
            200,
        )

    def test_workspace_owner_can_view_member_roster_but_member_cannot(self):
        owner = self.register('roster-owner@example.test').json()
        guest = self.register('roster-guest@example.test').json()
        owner_headers = {'Authorization': 'Bearer ' + owner['access_token']}
        guest_headers = {'Authorization': 'Bearer ' + guest['access_token']}
        invite = self.client.post(
            '/api/workspaces/' + owner['workspace']['id'] + '/invites',
            headers=owner_headers, json={'role': 'member'},
        ).json()
        self.client.post('/api/auth/accept-invite', headers=guest_headers,
                         json={'invite_token': invite['invite_token']})
        roster = self.client.get(
            '/api/workspaces/' + owner['workspace']['id'] + '/members',
            headers=owner_headers,
        )
        self.assertEqual(roster.status_code, 200)
        members = roster.json()['members']
        self.assertEqual({member['email'] for member in members},
                         {'roster-owner@example.test', 'roster-guest@example.test'})
        self.assertEqual(
            next(member['role'] for member in members
                 if member['email'] == 'roster-owner@example.test'), 'owner'
        )
        denied = self.client.get(
            '/api/workspaces/' + owner['workspace']['id'] + '/members',
            headers=guest_headers,
        )
        self.assertEqual(denied.status_code, 403)

    def test_owner_can_remove_member_but_cannot_remove_owner(self):
        owner = self.register('remove-owner@example.test').json()
        guest = self.register('remove-guest@example.test').json()
        owner_headers = {'Authorization': 'Bearer ' + owner['access_token']}
        guest_headers = {'Authorization': 'Bearer ' + guest['access_token']}
        invite = self.client.post(
            '/api/workspaces/' + owner['workspace']['id'] + '/invites',
            headers=owner_headers, json={'role': 'member'},
        ).json()
        self.client.post('/api/auth/accept-invite', headers=guest_headers,
                         json={'invite_token': invite['invite_token']})
        path = '/api/workspaces/' + owner['workspace']['id'] + '/members/'
        removed = self.client.delete(path + guest['user']['id'], headers=owner_headers)
        self.assertEqual(removed.status_code, 200)
        self.assertTrue(removed.json()['removed'])
        protected = self.client.delete(
            path + owner['user']['id'], headers=owner_headers
        )
        self.assertEqual(protected.status_code, 409)

    def test_admin_can_remove_member_but_not_another_admin(self):
        owner = self.register('role-owner@example.test').json()
        admin = self.register('role-admin@example.test').json()
        member = self.register('role-member@example.test').json()
        owner_headers = {'Authorization': 'Bearer ' + owner['access_token']}
        admin_headers = {'Authorization': 'Bearer ' + admin['access_token']}
        for player, role in ((admin, 'admin'), (member, 'member')):
            invite = self.client.post(
                '/api/workspaces/' + owner['workspace']['id'] + '/invites',
                headers=owner_headers, json={'role': role},
            ).json()
            self.client.post('/api/auth/accept-invite',
                             headers={'Authorization': 'Bearer ' + player['access_token']},
                             json={'invite_token': invite['invite_token']})
        path = '/api/workspaces/' + owner['workspace']['id'] + '/members/'
        denied = self.client.delete(path + admin['user']['id'], headers=admin_headers)
        self.assertEqual(denied.status_code, 403)
        removed = self.client.delete(path + member['user']['id'], headers=admin_headers)
        self.assertEqual(removed.status_code, 200)

    def test_only_owner_can_change_member_and_admin_roles(self):
        owner = self.register('change-owner@example.test').json()
        admin = self.register('change-admin@example.test').json()
        member = self.register('change-member@example.test').json()
        owner_headers = {'Authorization': 'Bearer ' + owner['access_token']}
        admin_headers = {'Authorization': 'Bearer ' + admin['access_token']}
        for player, role in ((admin, 'admin'), (member, 'member')):
            invite = self.client.post(
                '/api/workspaces/' + owner['workspace']['id'] + '/invites',
                headers=owner_headers, json={'role': role},
            ).json()
            self.client.post('/api/auth/accept-invite',
                             headers={'Authorization': 'Bearer ' + player['access_token']},
                             json={'invite_token': invite['invite_token']})
        path = '/api/workspaces/' + owner['workspace']['id'] + '/members/'
        denied = self.client.put(path + member['user']['id'] + '/role',
                                 headers=admin_headers, json={'role': 'admin'})
        self.assertEqual(denied.status_code, 403)
        promoted = self.client.put(path + member['user']['id'] + '/role',
                                   headers=owner_headers, json={'role': 'admin'})
        self.assertEqual(promoted.status_code, 200)
        demoted = self.client.put(path + admin['user']['id'] + '/role',
                                  headers=owner_headers, json={'role': 'member'})
        self.assertEqual(demoted.status_code, 200)
        protected = self.client.put(path + owner['user']['id'] + '/role',
                                    headers=owner_headers, json={'role': 'member'})
        self.assertEqual(protected.status_code, 409)

    def test_workspace_member_cannot_create_invites(self):
        owner = self.register('owner2@example.test').json()
        guest = self.register('guest2@example.test').json()
        owner_headers = {'Authorization': 'Bearer ' + owner['access_token']}
        guest_headers = {'Authorization': 'Bearer ' + guest['access_token']}
        invite = self.client.post(
            '/api/workspaces/' + owner['workspace']['id'] + '/invites',
            headers=owner_headers, json={'role': 'member'},
        ).json()
        self.client.post('/api/auth/accept-invite', headers=guest_headers,
                         json={'invite_token': invite['invite_token']})
        denied = self.client.post(
            '/api/workspaces/' + owner['workspace']['id'] + '/invites',
            headers=guest_headers, json={'role': 'member'},
        )
        self.assertEqual(denied.status_code, 403)

    def test_invitation_cannot_be_accepted_twice(self):
        owner = self.register('owner3@example.test').json()
        guest = self.register('guest3@example.test').json()
        invite = self.client.post(
            '/api/workspaces/' + owner['workspace']['id'] + '/invites',
            headers={'Authorization': 'Bearer ' + owner['access_token']},
            json={'role': 'member'},
        ).json()
        headers = {'Authorization': 'Bearer ' + guest['access_token']}
        body = {'invite_token': invite['invite_token']}
        self.assertEqual(self.client.post('/api/auth/accept-invite', headers=headers, json=body).status_code, 200)
        self.assertEqual(self.client.post('/api/auth/accept-invite', headers=headers, json=body).status_code, 409)

    def test_logout_revokes_the_player_token(self):
        registration = self.register().json()
        headers = {'Authorization': 'Bearer ' + registration['access_token']}
        logged_out = self.client.post('/api/auth/logout', headers=headers)
        self.assertEqual(logged_out.status_code, 200)
        rejected = self.client.get('/api/users/me', headers=headers)
        self.assertEqual(rejected.status_code, 401)


if __name__ == '__main__':
    unittest.main()
