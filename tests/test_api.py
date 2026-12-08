import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app
import app.main as main_module

class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        os.environ['MONKEY_BOT_DB'] = str(Path(self.temp.name) / 'test.sqlite3')
        os.environ['MONKEY_BOT_API_TOKEN'] = 'test-only-token'
        self.context = TestClient(app, headers={'Authorization': 'Bearer test-only-token'})
        self.client = self.context.__enter__()

    def tearDown(self):
        self.context.__exit__(None, None, None)
        os.environ.pop('MONKEY_BOT_DB', None)
        os.environ.pop('MONKEY_BOT_API_TOKEN', None)
        self.temp.cleanup()

    def set_instance_online(self, instance_id):
        response = self.client.patch('/api/instances/' + instance_id + '/status',
                                     json={'status': 'online'})
        self.assertEqual(response.status_code, 200)

    def test_api_rejects_missing_token(self):
        response = TestClient(app).get('/api/accounts')
        self.assertEqual(response.status_code, 401)

    def test_api_rejects_wrong_token(self):
        response = TestClient(app, headers={'Authorization': 'Bearer wrong'}).get('/api/accounts')
        self.assertEqual(response.status_code, 401)

    def test_workspace_runtime_limits_can_exceed_500_and_are_optional(self):
        response = self.client.put(
            '/api/admin/workspaces/large-team/runtime-limits',
            json={'max_profiles': 2500, 'max_active': 700},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['max_profiles'], 2500)
        self.assertEqual(response.json()['max_active'], 700)

    def test_player_workspace_quota_route_requires_player_login(self):
        response = self.client.put(
            '/api/workspaces/team-a/runtime-limits',
            json={'max_profiles': 1000},
        )
        self.assertEqual(response.status_code, 403)

    def test_runtime_schedule_batch_limit_uses_configured_active_ceiling(self):
        scheduler = main_module.get_scheduler()
        self.assertGreaterEqual(scheduler.active_limit, 500)
        accepted = self.client.post('/api/runtime/schedule', params={'limit': 500})
        self.assertEqual(accepted.status_code, 200)
        too_large = self.client.post('/api/runtime/schedule', params={'limit': 501})
        self.assertEqual(too_large.status_code, 422)
        self.assertIn('500', too_large.json()['detail'])

    def test_operator_profile_controls_require_admin_and_update_queue(self):
        scheduler = main_module.get_scheduler()
        scheduler.enqueue('operator-profile', 'android')
        paused = self.client.post('/api/runtime/profiles/operator-profile/pause')
        self.assertEqual(paused.status_code, 200)
        guest = next(g for g in self.client.get('/api/runtime/scheduler').json()['guest_statuses']
                     if g['instance_id'] == 'operator-profile')
        self.assertTrue(guest['paused'])
        self.assertEqual(
            TestClient(app).post('/api/runtime/profiles/operator-profile/resume').status_code,
            401,
        )
        resumed = self.client.post('/api/runtime/profiles/operator-profile/resume')
        self.assertEqual(resumed.status_code, 200)
        self.assertFalse(next(
            g for g in self.client.get('/api/runtime/scheduler').json()['guest_statuses']
            if g['instance_id'] == 'operator-profile'
        )['paused'])

    def test_runtime_host_token_is_scoped_to_its_host(self):
        issued = self.client.post('/api/runtime/hosts/host-a/credential')
        self.assertEqual(issued.status_code, 200)
        token = issued.json()['host_token']
        host = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        body = {'host_id':'host-a','platform':'android','cpu_slots':4,
                'memory_mb':4096,'storage_mb':10000,'max_instances':2}
        self.assertEqual(host.post('/api/runtime/hosts/host-a/register', json=body).status_code, 201)
        self.assertEqual(host.post('/api/runtime/hosts/host-a/heartbeat').status_code, 200)
        owner_token = 'owner-token-host-a-000000000000'
        self.assertTrue(host.post('/api/runtime/hosts/host-a/ownership/acquire', json={
            'owner_token': owner_token, 'ttl_seconds': 120
        }).json()['acquired'])
        host.headers.update({'X-Monkey-Agent-Ownership': owner_token})
        self.assertEqual(host.post('/api/runtime/hosts/host-b/heartbeat').status_code, 401)
        self.assertEqual(host.get('/api/accounts').status_code, 401)
        self.assertEqual(host.post('/api/runtime/schedule', params={'host_id':'host-b'}).status_code, 401)
        self.assertEqual(host.post('/api/runtime/schedule', params={'host_id':'host-a'}).status_code, 403)
        self.assertEqual(host.post('/api/runtime/hosts/host-b/claim').status_code, 401)
        self.assertEqual(self.client.post('/api/runtime/instances/queue', json={
            'instance_id':'host-claim-profile','platform':'android'
        }).status_code, 202)
        claimed = host.post('/api/runtime/hosts/host-a/claim')
        self.assertEqual(claimed.status_code, 200)
        self.assertEqual(len(claimed.json()['assignments']), 1)
        # Fleet administrators retain the global scheduling control.
        self.assertEqual(self.client.post('/api/runtime/schedule', params={'host_id':'host-a'}).status_code, 200)


    def test_blocked_host_cannot_advertise_schedulable_capacity(self):
        issued = self.client.post('/api/runtime/hosts/blocked-host/credential')
        host = TestClient(app, headers={'Authorization': 'Bearer ' + issued.json()['host_token']})
        body = {'host_id':'blocked-host','platform':'android','cpu_slots':2,
                'memory_mb':2048,'storage_mb':4096,'max_instances':1,
                'readiness_status':'blocked',
                'readiness_blockers':['KVM is not accessible.']}
        rejected = host.post('/api/runtime/hosts/blocked-host/register', json=body)
        self.assertEqual(rejected.status_code, 422)
        body.update({'cpu_slots':0,'memory_mb':0,'storage_mb':0,'max_instances':0})
        accepted = host.post('/api/runtime/hosts/blocked-host/register', json=body)
        self.assertEqual(accepted.status_code, 201)
        snapshot = self.client.get('/api/runtime/scheduler').json()
        registered = next(item for item in snapshot['hosts'] if item['host_id'] == 'blocked-host')
        self.assertEqual(registered['readiness_status'], 'blocked')
        self.assertEqual(registered['readiness_blockers'], ['KVM is not accessible.'])

    def test_runtime_host_cannot_use_another_hosts_lease(self):
        tokens = {}
        ownership_tokens = {}
        for host_id in ('host-a', 'host-b'):
            issued = self.client.post('/api/runtime/hosts/' + host_id + '/credential')
            tokens[host_id] = issued.json()['host_token']
            host = TestClient(app, headers={'Authorization': 'Bearer ' + tokens[host_id]})
            body = {'host_id':host_id,'platform':'android','cpu_slots':4,
                    'memory_mb':4096,'storage_mb':10000,'max_instances':2}
            self.assertEqual(host.post('/api/runtime/hosts/' + host_id + '/register',
                                       json=body).status_code, 201)
            ownership_tokens[host_id] = 'owner-token-' + host_id + '-000000000000'
            self.assertTrue(host.post('/api/runtime/hosts/' + host_id + '/ownership/acquire', json={
                'owner_token': ownership_tokens[host_id], 'ttl_seconds': 120
            }).json()['acquired'])
        self.assertEqual(self.client.post('/api/runtime/instances/queue', json={
            'instance_id':'lease-owner-test','platform':'android','cpu_slots':1,
            'memory_mb':1024,'storage_mb':100
        }).status_code, 202)
        owner = TestClient(app, headers={
            'Authorization':'Bearer '+tokens['host-a'],
            'X-Monkey-Agent-Ownership': ownership_tokens['host-a'],
        })
        other = TestClient(app, headers={
            'Authorization':'Bearer '+tokens['host-b'],
            'X-Monkey-Agent-Ownership': ownership_tokens['host-b'],
        })
        assignment = owner.post('/api/runtime/hosts/host-a/claim').json()['assignments'][0]
        lease_headers = {'X-Monkey-Lease': assignment['lease_token']}
        path = '/api/runtime/instances/lease-owner-test'
        self.assertEqual(other.post(path + '/started', headers=lease_headers).status_code, 409)
        self.assertEqual(owner.post(path + '/started', headers=lease_headers).status_code, 200)
        self.assertEqual(other.post(path + '/heartbeat', headers=lease_headers).status_code, 409)
        self.assertEqual(owner.post(path + '/heartbeat', headers=lease_headers).status_code, 200)
        self.assertEqual(other.post(path + '/release', headers=lease_headers).status_code, 409)
        self.assertEqual(owner.post(path + '/release', headers=lease_headers).status_code, 200)

    def test_orphan_recovery_is_admin_only_and_requires_stop_confirmation(self):
        issued = self.client.post('/api/runtime/hosts/former-host/credential')
        host = TestClient(app, headers={'Authorization':'Bearer '+issued.json()['host_token']})
        body = {'host_id':'former-host','platform':'android','cpu_slots':4,
                'memory_mb':4096,'storage_mb':10000,'max_instances':2}
        self.assertEqual(host.post('/api/runtime/hosts/former-host/register', json=body).status_code, 201)
        owner_token = 'owner-token-former-host-0000000000'
        self.assertTrue(host.post('/api/runtime/hosts/former-host/ownership/acquire', json={
            'owner_token': owner_token, 'ttl_seconds': 120
        }).json()['acquired'])
        host.headers.update({'X-Monkey-Agent-Ownership': owner_token})
        self.client.post('/api/runtime/instances/queue', json={
            'instance_id':'orphan-api-test','platform':'android','cpu_slots':1,
            'memory_mb':512,'storage_mb':10
        })
        assignment = host.post('/api/runtime/hosts/former-host/claim').json()['assignments'][0]
        lease_headers = {'X-Monkey-Lease':assignment['lease_token']}
        path = '/api/runtime/instances/orphan-api-test'
        self.assertEqual(host.post(path+'/started', headers=lease_headers).status_code, 200)
        # Let the lease expire, then let the admin maintenance operation mark it orphaned.
        scheduler = main_module.scheduler
        scheduler.clock = lambda: assignment['lease_expires'] + 1
        self.client.post('/api/runtime/maintenance/reap-expired')
        self.assertEqual(host.post('/api/runtime/maintenance/orphans/orphan-api-test/recover',
                                   params={'host_id':'former-host','host_confirmed_stopped':'true'}).status_code, 401)
        missing_confirmation = self.client.post(
            '/api/runtime/maintenance/orphans/orphan-api-test/recover',
            params={'host_id':'former-host'})
        self.assertEqual(missing_confirmation.status_code, 422)
        recovered = self.client.post(
            '/api/runtime/maintenance/orphans/orphan-api-test/recover',
            params={'host_id':'former-host','host_confirmed_stopped':'true'})
        self.assertEqual(recovered.status_code, 200)
        self.assertEqual(recovered.json()['state'], 'queued')

    def test_runtime_host_token_cannot_register_another_host(self):
        token = self.client.post('/api/runtime/hosts/host-a/credential').json()['host_token']
        host = TestClient(app, headers={'Authorization':'Bearer '+token})
        body = {'host_id':'host-b','platform':'android','cpu_slots':4,
                'memory_mb':4096,'storage_mb':10000,'max_instances':2}
        self.assertEqual(host.post('/api/runtime/hosts/host-b/register', json=body).status_code, 401)

    def test_runtime_host_cannot_manage_host_credentials_or_register_other_hosts(self):
        token = self.client.post('/api/runtime/hosts/host-a/credential').json()['host_token']
        host = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(host.post('/api/runtime/hosts/host-b/credential').status_code, 401)
        self.assertEqual(host.delete('/api/runtime/hosts/host-a/credential').status_code, 401)
        body = {'host_id':'host-b','platform':'android','cpu_slots':4,
                'memory_mb':4096,'storage_mb':10000,'max_instances':2}
        self.assertEqual(host.post('/api/runtime/hosts', json=body).status_code, 401)

    def test_runtime_host_enrollment_code_is_one_time_and_host_scoped(self):
        issued = self.client.post('/api/admin/runtime/hosts/enroll-a/enrollment-code')
        self.assertEqual(issued.status_code, 200)
        code = issued.json()['enrollment_code']
        anonymous = TestClient(app)
        wrong_host = anonymous.post('/api/runtime/hosts/enroll', json={
            'host_id':'enroll-b','enrollment_code':code
        })
        self.assertEqual(wrong_host.status_code, 401)
        enrolled = anonymous.post('/api/runtime/hosts/enroll', json={
            'host_id':'enroll-a','enrollment_code':code
        })
        self.assertEqual(enrolled.status_code, 200)
        token = enrolled.json()['host_token']
        host = TestClient(app, headers={'Authorization':'Bearer '+token})
        body = {'host_id':'enroll-a','platform':'linux-kvm','cpu_slots':4,
                'memory_mb':4096,'storage_mb':20000,'max_instances':2}
        self.assertEqual(host.post('/api/runtime/hosts/enroll-a/register', json=body).status_code, 201)
        reused = anonymous.post('/api/runtime/hosts/enroll', json={
            'host_id':'enroll-a','enrollment_code':code
        })
        self.assertEqual(reused.status_code, 401)

    def test_runtime_host_enrollment_requires_admin_and_expired_codes_fail(self):
        anonymous = TestClient(app)
        self.assertEqual(
            anonymous.post('/api/admin/runtime/hosts/enroll-expired/enrollment-code').status_code,
            401,
        )
        issued = self.client.post('/api/admin/runtime/hosts/enroll-expired/enrollment-code')
        self.assertEqual(issued.status_code, 200)
        db_path = Path(os.environ['MONKEY_BOT_DB'])
        with sqlite3.connect(db_path) as db:
            db.execute(
                "UPDATE runtime_host_enrollments SET expires_at='2000-01-01T00:00:00+00:00' WHERE host_id=?",
                ('enroll-expired',),
            )
        failed = anonymous.post('/api/runtime/hosts/enroll', json={
            'host_id':'enroll-expired','enrollment_code':issued.json()['enrollment_code']
        })
        self.assertEqual(failed.status_code, 401)

    def test_runtime_host_credential_can_be_revoked(self):
        token = self.client.post('/api/runtime/hosts/host-a/credential').json()['host_token']
        self.assertEqual(self.client.delete('/api/runtime/hosts/host-a/credential').status_code, 200)
        host = TestClient(app, headers={'Authorization':'Bearer '+token})
        self.assertEqual(host.post('/api/runtime/hosts/host-a/heartbeat').status_code, 401)

    def test_health(self):
        response = self.client.get('/health')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')
        self.assertEqual(response.json()['version'], '0.4.0')

    def test_instance_health_diagnostics_do_not_expose_token_hash(self):
        instance = self.client.post('/api/instances', json={'name': 'diagnostic-node'}).json()
        before = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(before['health'], 'not_configured')
        self.assertNotIn('heartbeat_token_hash', before)
        issued = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token')
        self.assertEqual(issued.status_code, 200)
        waiting = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(waiting['health'], 'waiting_first_checkin')
        token = issued.json()['heartbeat_token']
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(agent.post('/api/instances/' + instance['id'] + '/heartbeat').status_code, 200)
        healthy = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(healthy['health'], 'healthy')
        self.assertIsNone(healthy.get('heartbeat_token_hash'))

    def test_instance_health_rejects_invalid_threshold(self):
        self.assertEqual(self.client.get('/api/instances/health?stale_after_seconds=1').status_code, 422)

    def test_create_and_assign(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest','game_server':'426'})
        instance = self.client.post('/api/instances', json={'name':'android-01','provider':'ZMTO'})
        self.assertEqual(account.status_code, 201)
        self.assertEqual(instance.status_code, 201)
        self.set_instance_online(instance.json()['id'])
        assigned = self.client.post('/api/assignments', json={
            'account_id':account.json()['id'], 'instance_id':instance.json()['id']})
        self.assertEqual(assigned.status_code, 201)
        self.assertEqual(len(self.client.get('/api/assignments').json()), 1)

    def test_prevents_account_double_assignment(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        first = self.client.post('/api/instances', json={'name':'android-01'}).json()
        second = self.client.post('/api/instances', json={'name':'android-02'}).json()
        self.set_instance_online(first['id'])
        self.set_instance_online(second['id'])
        self.assertEqual(self.client.post('/api/assignments', json={'account_id':account['id'],'instance_id':first['id']}).status_code, 201)
        conflict = self.client.post('/api/assignments', json={'account_id':account['id'],'instance_id':second['id']})
        self.assertEqual(conflict.status_code, 409)

    def test_paused_account_cannot_receive_new_assignment(self):
        account = self.client.post('/api/accounts', json={'label':'Paused nest'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-paused'}).json()
        self.client.patch('/api/accounts/' + account['id'] + '/status', json={'status':'paused'})
        response = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['detail'], 'Only active accounts can be assigned')

    def test_archived_account_cannot_receive_new_assignment(self):
        account = self.client.post('/api/accounts', json={'label':'Archived nest'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-archived'}).json()
        self.client.patch('/api/accounts/' + account['id'] + '/status', json={'status':'archived'})
        response = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(response.status_code, 409)

    def test_instance_heartbeat_requires_dedicated_token(self):
        instance = self.client.post('/api/instances', json={'name':'android-heartbeat'}).json()
        missing = self.client.post('/api/instances/' + instance['id'] + '/heartbeat')
        self.assertEqual(missing.status_code, 401)
        issued = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token')
        self.assertEqual(issued.status_code, 200)
        token = issued.json()['heartbeat_token']
        self.assertEqual(len(token), 43)
        response = TestClient(app, headers={'Authorization': 'Bearer ' + token}).post(
            '/api/instances/' + instance['id'] + '/heartbeat')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'online')
        self.assertIsNotNone(response.json()['last_seen_at'])
        self.assertEqual(response.json()['last_seen_at'], response.json()['updated_at'])
        self.assertNotIn('heartbeat_token_hash', response.json())
        self.assertNotIn('heartbeat_token_hash', self.client.get('/api/instances').json()[0])

    def test_instance_heartbeat_token_rotation_invalidates_old_token(self):
        instance = self.client.post('/api/instances', json={'name':'android-rotate'}).json()
        first = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        second = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        old_response = TestClient(app, headers={'Authorization': 'Bearer ' + first}).post(
            '/api/instances/' + instance['id'] + '/heartbeat')
        new_response = TestClient(app, headers={'Authorization': 'Bearer ' + second}).post(
            '/api/instances/' + instance['id'] + '/heartbeat')
        self.assertEqual(old_response.status_code, 401)
        self.assertEqual(new_response.status_code, 200)

    def test_instance_heartbeat_unknown_instance_returns_404(self):
        response = TestClient(app, headers={'Authorization': 'Bearer random-instance-token'}).post(
            '/api/instances/missing/heartbeat')
        self.assertEqual(response.status_code, 404)

    def test_heartbeat_token_issuance_remains_admin_protected(self):
        instance = self.client.post('/api/instances', json={'name':'android-admin'}).json()
        response = TestClient(app).post('/api/instances/' + instance['id'] + '/heartbeat-token')
        self.assertEqual(response.status_code, 401)

    def test_reconcile_marks_stale_heartbeat_offline(self):
        instance = self.client.post('/api/instances', json={'name':'android-stale'}).json()
        token = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        heartbeat = TestClient(app, headers={'Authorization': 'Bearer ' + token}).post(
            '/api/instances/' + instance['id'] + '/heartbeat')
        self.assertEqual(heartbeat.status_code, 200)
        db_path = Path(os.environ['MONKEY_BOT_DB'])
        with sqlite3.connect(db_path) as db:
            db.execute("UPDATE android_instances SET last_seen_at='2020-01-01T00:00:00+00:00' WHERE id=?",
                       (instance['id'],))
        response = self.client.post('/api/instances/health/reconcile?stale_after_seconds=300')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 1)
        self.assertEqual(response.json()['marked_offline'][0]['id'], instance['id'])
        current = self.client.get('/api/instances').json()[0]
        self.assertEqual(current['status'], 'offline')

    def test_reconcile_does_not_change_instances_without_heartbeat(self):
        instance = self.client.post('/api/instances', json={'name':'android-never-seen'}).json()
        self.client.patch('/api/instances/' + instance['id'] + '/status', json={'status':'online'})
        response = self.client.post('/api/instances/health/reconcile')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['count'], 0)
        current = self.client.get('/api/instances').json()[0]
        self.assertEqual(current['status'], 'online')

    def test_reconcile_rejects_out_of_range_threshold(self):
        for value in (29, 86401):
            response = self.client.post('/api/instances/health/reconcile',
                                        params={'stale_after_seconds': value})
            self.assertEqual(response.status_code, 422)

    def test_only_online_instances_can_receive_new_assignments(self):
        account = self.client.post('/api/accounts', json={'label':'Availability test'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-not-ready'}).json()
        response = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()['detail'],
                         'Only online Android instances can receive new assignments')
        self.set_instance_online(instance['id'])
        assigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(assigned.status_code, 201)

    def test_offline_instance_cannot_receive_new_assignment(self):
        account = self.client.post('/api/accounts', json={'label':'Offline test'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-offline'}).json()
        self.set_instance_online(instance['id'])
        self.client.patch('/api/instances/' + instance['id'] + '/status',
                          json={'status':'offline'})
        response = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(response.status_code, 409)

    def test_offline_assigned_instance_keeps_assignment_until_explicit_release(self):
        account = self.client.post('/api/accounts', json={'label':'offline recovery nest'}).json()
        first = self.client.post('/api/instances', json={'name':'offline-owned instance'}).json()
        second = self.client.post('/api/instances', json={'name':'replacement instance'}).json()
        self.set_instance_online(first['id'])
        self.set_instance_online(second['id'])

        assigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': first['id']
        })
        self.assertEqual(assigned.status_code, 201)
        assignment_id = assigned.json()['id']

        offline = self.client.patch('/api/instances/' + first['id'] + '/status',
                                    json={'status':'offline'})
        self.assertEqual(offline.status_code, 200)
        active = self.client.get('/api/assignments').json()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]['id'], assignment_id)
        self.assertEqual(active[0]['instance_status'], 'offline')
        self.assertIn('instance_last_seen_at', active[0])

        blocked_transfer = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': second['id']
        })
        self.assertEqual(blocked_transfer.status_code, 409)
        self.assertEqual(len(self.client.get('/api/assignments/history').json()), 1)

        released = self.client.post('/api/assignments/' + assignment_id + '/release')
        self.assertEqual(released.status_code, 200)
        reassigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': second['id']
        })
        self.assertEqual(reassigned.status_code, 201)
        history = self.client.get('/api/assignments/history').json()
        self.assertEqual(len(history), 2)
        self.assertEqual(sum(row['released_at'] is None for row in history), 1)

    def test_release_assignment_preserves_history_and_frees_instance(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        first = self.client.post('/api/instances', json={'name':'android-01'}).json()
        second = self.client.post('/api/instances', json={'name':'android-02'}).json()
        self.set_instance_online(first['id'])
        self.set_instance_online(second['id'])
        assigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': first['id']
        }).json()
        released = self.client.post('/api/assignments/' + assigned['id'] + '/release')
        self.assertEqual(released.status_code, 200)
        self.assertIsNotNone(released.json()['released_at'])
        self.assertEqual(self.client.get('/api/assignments').json(), [])
        history = self.client.get('/api/assignments/history').json()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['id'], assigned['id'])
        self.assertEqual(history[0]['instance_status'], 'online')
        self.assertIn('instance_last_seen_at', history[0])
        reassigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': second['id']
        })
        self.assertEqual(reassigned.status_code, 201)

    def test_release_unknown_assignment_returns_404(self):
        response = self.client.post('/api/assignments/not-a-real-id/release')
        self.assertEqual(response.status_code, 404)

    def test_active_account_and_instance_cannot_be_assigned_twice(self):
        account = self.client.post('/api/accounts', json={'label':'single-owner nest'}).json()
        instance = self.client.post('/api/instances', json={'name':'single-owner android'}).json()
        self.set_instance_online(instance['id'])

        first = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(first.status_code, 201)

        duplicate_pair = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(duplicate_pair.status_code, 409)

        second_instance = self.client.post('/api/instances', json={
            'name':'second android'
        }).json()
        self.set_instance_online(second_instance['id'])
        duplicate_account = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': second_instance['id']
        })
        self.assertEqual(duplicate_account.status_code, 409)

        second_account = self.client.post('/api/accounts', json={
            'label':'second nest'
        }).json()
        duplicate_instance = self.client.post('/api/assignments', json={
            'account_id': second_account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(duplicate_instance.status_code, 409)
        self.assertEqual(len(self.client.get('/api/assignments').json()), 1)

    def test_release_assignment_twice_returns_409(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        instance = self.client.post('/api/instances', json={'name':'android-01'}).json()
        self.set_instance_online(instance['id'])
        assigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        }).json()
        self.assertEqual(self.client.post('/api/assignments/' + assigned['id'] + '/release').status_code, 200)
        self.assertEqual(self.client.post('/api/assignments/' + assigned['id'] + '/release').status_code, 409)

    def test_account_status_can_be_paused_and_reactivated(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        paused = self.client.patch('/api/accounts/' + account['id'] + '/status',
                                   json={'status':'paused'})
        self.assertEqual(paused.status_code, 200)
        self.assertEqual(paused.json()['status'], 'paused')
        active = self.client.patch('/api/accounts/' + account['id'] + '/status',
                                   json={'status':'active'})
        self.assertEqual(active.status_code, 200)
        self.assertEqual(active.json()['status'], 'active')

    def test_account_can_be_archived_without_losing_activity(self):
        account = self.client.post('/api/accounts', json={'label':'Old nest'}).json()
        self.client.post('/api/activity', json={
            'account_id': account['id'], 'activity_type':'note', 'details':'Keep this record'
        })
        archived = self.client.patch('/api/accounts/' + account['id'] + '/status',
                                     json={'status':'archived'})
        self.assertEqual(archived.status_code, 200)
        self.assertEqual(archived.json()['status'], 'archived')
        history = self.client.get('/api/activity', params={'account_id':account['id']})
        self.assertEqual(len(history.json()), 1)

    def test_account_status_rejects_invalid_value(self):
        account = self.client.post('/api/accounts', json={'label':'Main nest'}).json()
        response = self.client.patch('/api/accounts/' + account['id'] + '/status',
                                     json={'status':'deleted'})
        self.assertEqual(response.status_code, 422)

    def test_account_status_unknown_account_returns_404(self):
        response = self.client.patch('/api/accounts/missing/status', json={'status':'paused'})
        self.assertEqual(response.status_code, 404)

    def test_instance_status_can_be_updated(self):
        instance = self.client.post('/api/instances', json={'name':'android-lifecycle'}).json()
        for value in ('provisioning', 'online', 'offline', 'error', 'planned'):
            response = self.client.patch('/api/instances/' + instance['id'] + '/status',
                                         json={'status': value})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['status'], value)

    def test_instance_status_rejects_invalid_value(self):
        instance = self.client.post('/api/instances', json={'name':'android-invalid'}).json()
        response = self.client.patch('/api/instances/' + instance['id'] + '/status',
                                     json={'status':'running'})
        self.assertEqual(response.status_code, 422)

    def test_instance_status_unknown_instance_returns_404(self):
        response = self.client.patch('/api/instances/missing/status',
                                     json={'status':'offline'})
        self.assertEqual(response.status_code, 404)

    def test_activity_log_round_trip(self):
        account = self.client.post('/api/accounts', json={'label':'THC nest'}).json()
        created = self.client.post('/api/activity', json={
            'account_id': account['id'], 'activity_type': 'rally',
            'amount': 18000, 'details': 'Predator rally'
        })
        self.assertEqual(created.status_code, 201)
        history = self.client.get('/api/activity', params={'account_id': account['id']})
        self.assertEqual(len(history.json()), 1)
        self.assertEqual(history.json()[0]['amount'], 18000)
        self.assertEqual(history.json()[0]['activity_type'], 'rally')

    def test_activity_summary_aggregates_amounts(self):
        account = self.client.post('/api/accounts', json={'label':'THC nest'}).json()
        for amount in (12000, 18000):
            response = self.client.post('/api/activity', json={
                'account_id': account['id'], 'activity_type': 'rally',
                'amount': amount
            })
            self.assertEqual(response.status_code, 201)
        summary = self.client.get('/api/activity/summary').json()
        self.assertEqual(summary['entries'], 2)
        self.assertEqual(summary['total_amount'], 30000)
        self.assertEqual(summary['by_account_and_type'][0]['entries'], 2)
        self.assertEqual(summary['by_account_and_type'][0]['total_amount'], 30000)

    def test_activity_summary_can_filter_by_type(self):
        account = self.client.post('/api/accounts', json={'label':'THC nest'}).json()
        for kind, amount in (('rally', 18000), ('stamina', 25)):
            response = self.client.post('/api/activity', json={
                'account_id': account['id'], 'activity_type': kind, 'amount': amount
            })
            self.assertEqual(response.status_code, 201)
        summary = self.client.get('/api/activity/summary', params={
            'account_id': account['id'], 'activity_type': 'rally'
        })
        self.assertEqual(summary.status_code, 200)
        self.assertEqual(summary.json()['entries'], 1)
        self.assertEqual(summary.json()['total_amount'], 18000)
        self.assertEqual(summary.json()['by_account_and_type'][0]['activity_type'], 'rally')

    def test_activity_summary_rejects_unknown_type(self):
        response = self.client.get('/api/activity/summary', params={'activity_type': 'password'})
        self.assertEqual(response.status_code, 422)

    def test_activity_rejects_invalid_timestamp(self):
        account = self.client.post('/api/accounts', json={'label':'THF nest'}).json()
        response = self.client.post('/api/activity', json={
            'account_id': account['id'], 'activity_type': 'note',
            'occurred_at': 'yesterday'
        })
        self.assertEqual(response.status_code, 422)

    def test_activity_rejects_timestamp_without_timezone(self):
        account = self.client.post('/api/accounts', json={'label':'THF nest'}).json()
        response = self.client.post('/api/activity', json={
            'account_id': account['id'], 'activity_type': 'note',
            'occurred_at': '2026-11-30T12:00:00'
        })
        self.assertEqual(response.status_code, 422)

    def test_activity_requires_existing_account(self):
        response = self.client.post('/api/activity', json={
            'account_id': 'missing', 'activity_type': 'note', 'details': 'test'
        })
        self.assertEqual(response.status_code, 404)

    def test_host_heartbeat_does_not_claim_android_runtime_is_verified(self):
        instance = self.client.post('/api/instances', json={'name': 'separate-health'}).json()
        token = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        self.assertEqual(agent.post('/api/instances/' + instance['id'] + '/heartbeat').status_code, 200)
        diagnostic = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(diagnostic['health'], 'healthy')
        self.assertEqual(diagnostic['runtime_health'], 'unverified')
        self.assertIsNone(diagnostic['runtime_age_seconds'])

    def test_android_runtime_checkin_is_separate_and_token_protected(self):
        instance = self.client.post('/api/instances', json={'name': 'runtime-check'}).json()
        token = self.client.post('/api/instances/' + instance['id'] + '/heartbeat-token').json()['heartbeat_token']
        agent = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        rejected = TestClient(app).post('/api/instances/' + instance['id'] + '/runtime-heartbeat')
        self.assertEqual(rejected.status_code, 401)
        response = agent.post('/api/instances/' + instance['id'] + '/runtime-heartbeat')
        self.assertEqual(response.status_code, 200)
        diagnostic = self.client.get('/api/instances/health').json()['instances'][0]
        self.assertEqual(diagnostic['runtime_health'], 'verified')
        self.assertIsNotNone(diagnostic['runtime_age_seconds'])
        self.assertNotIn('heartbeat_token_hash', diagnostic)

    def test_host_scoped_lease_endpoint_only_returns_calling_hosts_leases(self):
        issued_a = self.client.post('/api/runtime/hosts/recovery-a/credential').json()
        issued_b = self.client.post('/api/runtime/hosts/recovery-b/credential').json()
        host_a = TestClient(app, headers={'Authorization': 'Bearer ' + issued_a['host_token']})
        host_b = TestClient(app, headers={'Authorization': 'Bearer ' + issued_b['host_token']})
        for host, host_id in ((host_a, 'recovery-a'), (host_b, 'recovery-b')):
            response = host.post(f'/api/runtime/hosts/{host_id}/register', json={
                'host_id': host_id, 'platform': 'android', 'cpu_slots': 8,
                'memory_mb': 8192, 'storage_mb': 10000, 'max_instances': 4
            })
            self.assertEqual(response.status_code, 201)
            owner_token = 'owner-token-' + host_id + '-000000000000'
            self.assertTrue(host.post(f'/api/runtime/hosts/{host_id}/ownership/acquire', json={
                'owner_token': owner_token, 'ttl_seconds': 120
            }).json()['acquired'])
            host.headers.update({'X-Monkey-Agent-Ownership': owner_token})
        queued_a = self.client.post('/api/runtime/instances/queue', json={
            'instance_id': 'recovery-nest-a', 'platform': 'android'
        })
        queued_b = self.client.post('/api/runtime/instances/queue', json={
            'instance_id': 'recovery-nest-b', 'platform': 'android'
        })
        self.assertEqual(queued_a.status_code, 202)
        self.assertEqual(queued_b.status_code, 202)
        scheduled_a = host_a.post('/api/runtime/hosts/recovery-a/claim?limit=1')
        scheduled_b = host_b.post('/api/runtime/hosts/recovery-b/claim?limit=1')
        self.assertEqual(scheduled_a.status_code, 200)
        self.assertEqual(scheduled_b.status_code, 200)
        assignment_a = scheduled_a.json()['assignments'][0]
        self.assertEqual(host_a.post(
            '/api/runtime/instances/recovery-nest-a/started',
            headers={'X-Monkey-Lease': assignment_a['lease_token']}
        ).status_code, 200)
        own = host_a.get('/api/runtime/hosts/recovery-a/leases')
        self.assertEqual(own.status_code, 200)
        self.assertEqual([x['instance_id'] for x in own.json()['leases']], ['recovery-nest-a'])
        denied = host_a.get('/api/runtime/hosts/recovery-b/leases')
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(self.client.get('/api/runtime/hosts/recovery-a/leases').status_code, 403)

    def test_runtime_capacity_estimate_endpoint_uses_registered_host(self):
        issued = self.client.post('/api/runtime/hosts/capacity-host/credential')
        token = issued.json()['host_token']
        host = TestClient(app, headers={'Authorization': 'Bearer ' + token})
        registered = host.post('/api/runtime/hosts/capacity-host/register', json={
            'host_id': 'capacity-host', 'platform': 'android',
            'cpu_slots': 8, 'memory_mb': 8192,
            'storage_mb': 10000, 'max_instances': 8
        })
        self.assertEqual(registered.status_code, 201)
        estimate = self.client.get('/api/runtime/capacity-estimate', params={
            'platform': 'android', 'cpu_slots': 2,
            'memory_mb': 2048, 'storage_mb': 1000
        })
        self.assertEqual(estimate.status_code, 200)
        self.assertEqual(estimate.json()['additional_guests_schedulable_estimate'], 4)
        self.assertTrue(estimate.json()['is_estimate_only'])
        invalid = self.client.get('/api/runtime/capacity-estimate', params={
            'cpu_slots': 0
        })
        self.assertEqual(invalid.status_code, 422)

    def test_dashboard_summary_combines_registry_and_fleet_capacity(self):
        account = self.client.post('/api/accounts', json={'label': 'dashboard-free'}).json()
        paused = self.client.post('/api/accounts', json={'label': 'dashboard-paused'}).json()
        self.client.patch('/api/accounts/' + paused['id'] + '/status',
                          json={'status': 'paused'})
        online = self.client.post('/api/instances', json={'name': 'dashboard-online'}).json()
        offline = self.client.post('/api/instances', json={'name': 'dashboard-offline'}).json()
        self.set_instance_online(online['id'])
        self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': online['id']
        })
        response = self.client.get('/api/dashboard/summary')
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body['accounts']['total'], 2)
        self.assertEqual(body['accounts']['by_status']['active'], 1)
        self.assertEqual(body['accounts']['available_for_assignment'], 0)
        self.assertEqual(body['instances']['total'], 2)
        self.assertEqual(body['instances']['by_status']['online'], 1)
        self.assertEqual(body['instances']['available_for_assignment'], 0)
        self.assertEqual(body['assignments']['active'], 1)
        self.assertIsNone(body['fleet']['total_capacity_limit'])
        self.assertEqual(body['fleet']['active_limit'], 500)
        self.assertEqual(body['fleet']['total_profiles'], 1)
        self.assertIn('generated_at', body)


    def test_assignment_includes_matching_persistent_runtime_profile(self):
        account = self.client.post('/api/accounts', json={'label': 'Runtime-linked nest'}).json()
        instance = self.client.post('/api/instances', json={'name': 'runtime-linked-01'}).json()
        self.set_instance_online(instance['id'])
        scheduler = main_module.get_scheduler()

        assigned = self.client.post('/api/assignments', json={
            'account_id': account['id'], 'instance_id': instance['id']
        })
        self.assertEqual(assigned.status_code, 201)
        active = self.client.get('/api/assignments').json()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]['runtime_profile']['instance_id'], instance['id'])
        self.assertEqual(active[0]['runtime_profile']['state'], 'queued')

        released = self.client.post('/api/assignments/' + assigned.json()['id'] + '/release')
        self.assertEqual(released.status_code, 200)
        history = self.client.get('/api/assignments/history').json()
        self.assertEqual(history[0]['runtime_profile']['instance_id'], instance['id'])
        self.assertEqual(history[0]['runtime_profile']['state'], 'queued')


    def test_expired_agent_cannot_claim_or_inspect_leases_after_takeover(self):
        issued = self.client.post('/api/runtime/hosts/takeover-host/credential')
        token = issued.json()['host_token']
        host_headers = {'Authorization': 'Bearer ' + token}
        old_owner = 'old-owner-token-000000000000000000'
        new_owner = 'new-owner-token-000000000000000000'
        old = TestClient(app, headers=host_headers)
        body = {'host_id': 'takeover-host', 'platform': 'android',
                'cpu_slots': 4, 'memory_mb': 4096, 'storage_mb': 10000,
                'max_instances': 2}
        self.assertEqual(old.post('/api/runtime/hosts/takeover-host/register',
                                  json=body).status_code, 201)
        self.assertTrue(old.post('/api/runtime/hosts/takeover-host/ownership/acquire',
                                 json={'owner_token': old_owner,
                                       'ttl_seconds': 120}).json()['acquired'])
        old.headers.update({'X-Monkey-Agent-Ownership': old_owner})

        scheduler = main_module.get_scheduler()
        original_clock = scheduler.clock
        scheduler.clock = lambda: original_clock() + 121
        new = TestClient(app, headers={
            **host_headers, 'X-Monkey-Agent-Ownership': new_owner,
        })
        self.assertTrue(new.post('/api/runtime/hosts/takeover-host/ownership/acquire',
                                 json={'owner_token': new_owner,
                                       'ttl_seconds': 120}).json()['acquired'])

        # The host credential is still valid, but the old process no longer owns
        # the host and must not claim work or inspect the replacement's leases.
        self.assertEqual(old.post('/api/runtime/hosts/takeover-host/claim').status_code, 409)
        self.assertEqual(old.get('/api/runtime/hosts/takeover-host/leases').status_code, 409)
        self.assertEqual(old.get('/api/runtime/hosts/takeover-host/screen-requests/next').status_code, 409)
        self.assertEqual(new.get('/api/runtime/hosts/takeover-host/leases').status_code, 200)
        scheduler.clock = original_clock

if __name__ == '__main__':
    unittest.main()
