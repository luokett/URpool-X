"""Focused regression tests for URpool fixes. Offline, synthetic data only."""
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

import app

ROOT = Path(__file__).resolve().parent


def forbidden(*args, **kwargs):
    raise AssertionError('Offline guard: real I/O not permitted')


class Fixes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'web_token').write_text('old-admin-bookmark\n')
        self.keymap = {}
        self.accounts = [
            {'account': 'google', 'slot': 'ca', 'email': ''},
            {'account': 'pool', 'slot': 'east', 'email': ''},
        ]
        self.proxies = {}
        self.replace(app, BASE=tmp.name, DB_PATH=str(self.root / 'test.db'),
                     RELAY_PATH=str(self.root / 'relay.json'), PUBLIC_BASE='https://panel.invalid',
                     _login_attempts={}, DEFAULT_ACCOUNTS=self.accounts, LOCKED=set(),
                     proxies_mem=self.proxies, _loc_cache={}, _provider_choice={},
                     state=dict(app.state, redrawing=set(), progress={}, activating=False,
                                harvesting=False, rate_limit_until=0.0, pool_stop=False,
                                pool_progress=''),
                     keys=lambda: self.keymap, api=forbidden, curl=forbidden,
                     latency_bench=lambda proxy: (None, None),
                     check_node_cert=lambda: None, check_komari=lambda: None,
                     log=lambda *a: None)
        self.replace(app.urllib.request, urlopen=forbidden)
        self.replace(app.socket, create_connection=forbidden, getaddrinfo=forbidden)
        self.replace(app.socket.socket, connect=forbidden)
        app.init_db()

    def replace(self, obj, **values):
        p = patch.multiple(obj, **values)
        p.start()
        self.addCleanup(p.stop)

    def request(self, path, body=None, cookie='', host='', proto='', ip='127.0.0.1', origin='', **extra):
        method = 'GET' if body is None else 'POST'
        payload = json.dumps(body).encode() if body is not None else b''
        headers = {'Content-Length': str(len(payload)), 'Content-Type': 'application/json',
                   'Cookie': cookie, 'Host': host, 'X-Forwarded-Proto': proto, 'Origin': origin, **extra}
        fields = ''.join(f'{k}: {v}\r\n' for k, v in headers.items() if v)
        raw = f'{method} {path} HTTP/1.0\r\n{fields}\r\n'.encode()
        h = app.H.__new__(app.H)
        h.rfile, h.wfile = io.BytesIO(raw + payload), io.BytesIO()
        h.client_address = (ip, 0)
        h.handle_one_request()
        header, data = h.wfile.getvalue().split(b'\r\n\r\n', 1)
        self.headers = dict(line.split(': ', 1) for line in header.decode().split('\r\n')[1:])
        return int(header.split()[1]), json.loads(data) if b'application/json' in header else data.decode()

    def login(self):
        code, data = self.request('/api/auth/login', {'password': 'old-admin-bookmark'})
        self.assertEqual(code, 200, data)
        return self.headers['Set-Cookie'].split(';')[0]

    def record(self, account, **override):
        rec = dict(t=app.iso(app.now()), account=account, ip='192.0.2.' + str(abs(hash(account)) % 200 + 1),
                   client_id='cid-' + account, score_source='ippure', ok=1, qualified=1,
                   cf_challenge=0, fraud=5, residential=1, broadcast=0, country='United States',
                   region='California', east_ready=0, timezone='America/Los_Angeles',
                   distance_km=3000, latency=200)
        rec.update(override)
        app.save_probe(rec)
        return rec

    def insert_pool(self, **row):
        cols = ['t', 'account', 'location_id', 'location_name', 'location_type', 'country_code',
                'ip', 'city', 'region', 'fraud', 'residential', 'latency', 'speed_mbps',
                'status', 'client_id', 'provider_client_id']
        base = dict(t=app.iso(app.now()), account='pool', location_id='loc1', location_name='City',
                    location_type='city', country_code='us', ip='192.0.2.10', city='City',
                    region='Texas', fraud=5, residential=1, latency=100, speed_mbps=12.0,
                    status='待选', client_id='cid-pool', provider_client_id='prov-1')
        base.update(row)
        with app.db() as c:
            cur = c.execute(f"insert into pool({','.join(cols)}) values({','.join('?'*len(cols))})",
                            [base[k] for k in cols])
            return cur.lastrowid

    def test_subscription_valid_and_http_content_length(self):
        self.proxies['google'] = dict(server='google.invalid', port=8080, client_id='cid-google',
                                      all_client_ids=['cid-google'], host='edge.invalid',
                                      url='https://google.invalid:8080', location_name='google')
        self.record('google', ip='192.0.2.1')
        self.record('pool', ip='192.0.2.2')
        raw = app.clash_yaml()
        cfg = yaml.safe_load(raw)
        self.assertEqual(cfg['profile-update-interval'], 1)
        groups = {g['name']: g for g in cfg['proxy-groups']}
        self.assertEqual(len(cfg['proxies']), 1)
        self.assertEqual(list(groups), ['代理'])
        node_name = cfg['proxies'][0]['name']
        self.assertEqual(groups['代理']['proxies'], [node_name])
        self.assertEqual(cfg['rules'][-1], 'MATCH,代理')
        for ns in cfg['dns']['nameserver']:
            self.assertEqual(ns.split('#')[-1], '代理')
        token = app.sub_token()
        code, body = self.request(f'/s/{token}/sub.yaml')
        self.assertEqual(code, 200)
        self.assertEqual(int(self.headers['Content-Length']), len(body.encode()))
        self.assertTrue(body.strip())
        yaml.safe_load(body)
        with patch.object(app, 'clash_yaml', side_effect=ValueError('boom')):
            code, data = self.request(f'/s/{token}/sub.yaml')
        self.assertEqual(code, 503)
        self.assertIn('Content-Length', self.headers)
        self.assertEqual(data['error'], '订阅生成失败，请稍后重试')

    def test_provider_lock_and_pool_harvest(self):
        loc = dict(location_id='loc1', name='Test City', location_type='city',
                   country_code='us', provider_count=1, region='Texas')
        calls = []
        def api(account, method, path, body=None, timeout=25, bearer=None):
            calls.append((account, method, path, body))
            if path == '/network/find-providers2':
                return {'providers': [{'client_id': 'prov-1', 'estimated_bytes_per_second': 100000,
                                       'location': {'city_location_id': 'loc1'}}]}
            if path == '/network/auth-client':
                return {}
            self.fail(path)
        with patch.object(app, 'find_locs', return_value=[loc]), patch.object(app, 'api', side_effect=api):
            pool = app.candidate_pool('US')
            self.assertEqual(pool, [loc])
            self.assertEqual(app.provider_choice_for(loc), 'prov-1')
            app.create_proxy('pool', loc)
        auth = [c for c in calls if c[2] == '/network/auth-client'][0]
        connect = auth[3]['proxy_config']['initial_device_state']['location']['connect_location_id']
        self.assertEqual(connect, {'location_id': 'loc1', 'client_id': 'prov-1'})
        self.assertEqual(app.get_proxy_meta('pool')['provider_client_id'], 'prov-1')

        self.keymap['pool'] = 'urn_pool'
        rec = dict(ok=1, ip='192.0.2.20', client_id='cid-new', score_source='ippure', fraud=5,
                   residential=1, broadcast=0, speed_mbps=12.5, latency=120, city='Test City',
                   region='Texas', country_code='US', error=None)
        with patch.object(app, 'candidate_pool', return_value=[loc]), \
             patch.object(app, 'create_proxy', return_value='prov-1') as create, \
             patch.object(app, 'remove_proxies'), patch.object(app, '_probe_account', return_value=rec), \
             patch.object(app.time, 'sleep'):
            app.pool_harvest('pool', attempts=1, target='US', pause=0)
        create.assert_called_once()
        rows = app.pool_list()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['provider_client_id'], 'prov-1')
        self.assertEqual(rows[0]['speed_mbps'], 12.5)
        self.assertEqual(rows[0]['status'], '待选')
        with patch.object(app, 'candidate_pool') as cand:
            app.pool_harvest('google', attempts=1, target='US', pause=0)
            cand.assert_not_called()
        self.assertIn('抽卡号未接入', app.state['pool_progress'])

    def test_pool_card_ok(self):
        good = dict(ok=1, ip='192.0.2.9', score_source='ippure', fraud=5, residential=1,
                    broadcast=0, speed_mbps=7.0)
        self.assertTrue(app.pool_card_ok(good))
        for bad in (dict(speed_mbps=6.9), dict(residential=0), dict(broadcast=1),
                    dict(fraud=16), dict(score_source='proxycheck'), dict(speed_mbps=None)):
            self.assertFalse(app.pool_card_ok(dict(good, **bad)), bad)

    def test_pool_activate_failure_keeps_card_and_restores_old(self):
        self.keymap['google'] = 'urn_google'
        old = dict(server='old.invalid', port=443, client_id='old-cid', all_client_ids=['old-cid'],
                   host=None, url='https://old.invalid:443', location_name='OldCity',
                   location_id='oldloc', location_type='city', country_code='us',
                   provider_client_id='prov-old', auth_token=None)
        self.proxies['google'] = old
        app.save_proxy_meta('google', {'location_id': 'oldloc', 'name': 'OldCity',
                                       'location_type': 'city', 'country_code': 'us',
                                       'provider_client_id': 'prov-old'})
        self.record('google', client_id='old-cid', ip='192.0.2.50')
        pid = self.insert_pool(location_id='loc1', location_name='NewCity', provider_client_id='prov-1')
        def remove(account, client_id=None):
            self.proxies.pop(account, None)
        def refresh(account):
            self.proxies[account] = old
            return old
        with patch.object(app, 'remove_proxies', side_effect=remove), \
             patch.object(app, 'create_proxy_with_retry', side_effect=[RuntimeError('RATE_LIMIT:30'), 'prov-old']) as create, \
             patch.object(app, 'refresh_proxy', side_effect=refresh), \
             patch.object(app, 'probe_account'), patch.object(app.time, 'sleep'), \
             patch.object(app, 'rate_limit_remaining', return_value=0):
            self.assertFalse(app.pool_activate('google', pid))
        self.assertEqual(create.call_count, 2)
        self.assertEqual(self.proxies['google']['client_id'], 'old-cid')
        with app.db() as c:
            row = c.execute('select * from pool where id=?', (pid,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['status'], '待选')
        self.assertIn('恢复原节点', app.state['pool_progress'])

    def test_pool_activate_success_updates_status(self):
        self.keymap['google'] = 'urn_google'
        self.proxies['google'] = dict(server='old.invalid', port=443, client_id='old-cid',
                                      all_client_ids=['old-cid'], host=None, url='https://old.invalid:443',
                                      location_name='OldCity', location_id='oldloc')
        old_used = self.insert_pool(location_id='oldloc', location_name='OldCity', status='使用中')
        pid = self.insert_pool(location_id='loc1', location_name='NewCity', status='待选')
        rec = dict(ok=1, ip='192.0.2.60', client_id='new-cid', score_source='ippure', fraud=5,
                   residential=1, broadcast=0, speed_mbps=12.0, latency=110, city='NewCity',
                   region='Texas', country_code='US', error=None)
        with patch.object(app, 'remove_proxies', side_effect=lambda a, client_id=None: self.proxies.pop(a, None)), \
             patch.object(app, 'create_proxy_with_retry', return_value='prov-1'), \
             patch.object(app, '_probe_account', return_value=rec), \
             patch.object(app, 'probe_account'), patch.object(app.time, 'sleep'):
            self.assertTrue(app.pool_activate('google', pid))
        with app.db() as c:
            row = c.execute('select * from pool where id=?', (pid,)).fetchone()
            old_row = c.execute('select * from pool where id=?', (old_used,)).fetchone()
        self.assertEqual(row['status'], '使用中')
        self.assertEqual(row['provider_client_id'], 'prov-1')
        self.assertEqual(row['client_id'], 'new-cid')
        self.assertEqual(old_row['status'], '待选')

    def test_pool_activate_protected_refuses(self):
        self.keymap['google'] = 'urn_google'
        app.set_pinned('google', True)
        pid = self.insert_pool()
        with patch.object(app, 'remove_proxies') as remove:
            self.assertFalse(app.pool_activate('google', pid))
            remove.assert_not_called()
        with app.db() as c:
            self.assertIsNotNone(c.execute('select 1 from pool where id=?', (pid,)).fetchone())

    def test_pool_auto_rotate_keeps_card_until_success(self):
        self.keymap['google'] = 'urn_google'
        self.proxies['google'] = dict(server='cur.invalid', port=443, client_id='cur-cid',
                                      all_client_ids=['cur-cid'], host=None, url='https://cur.invalid:443',
                                      location_name='Cur')
        for _ in range(app.DOWN_STREAK):
            self.record('google', client_id='cur-cid', ok=0, ip=None, qualified=0, east_ready=0)
        cur = self.insert_pool(location_id='curloc', location_name='Cur', status='使用中')
        nxt = self.insert_pool(location_id='nextloc', location_name='Next', status='待选')
        with patch.object(app, 'pool_activate', return_value=False) as activate:
            app.pool_auto_rotate()
        self.assertTrue(activate.called)
        self.assertEqual(activate.call_args.args[1], nxt)
        with app.db() as c:
            row = c.execute('select * from pool where id=?', (cur,)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['status'], '使用中')
        app.state['activating'] = True
        with patch.object(app, 'pool_activate') as activate:
            app.pool_auto_rotate()
            activate.assert_not_called()
        app.state['activating'] = False

    def test_pool_auto_rotate_no_candidate_marks_waiting(self):
        self.keymap['google'] = 'urn_google'
        self.proxies['google'] = dict(server='cur.invalid', port=443, client_id='cur-cid',
                                      all_client_ids=['cur-cid'], host=None, url='https://cur.invalid:443',
                                      location_name='Cur')
        for _ in range(app.DOWN_STREAK):
            self.record('google', client_id='cur-cid', ok=0, ip=None, qualified=0, east_ready=0)
        cur = self.insert_pool(location_id='curloc', location_name='Cur', status='使用中')
        with patch.object(app, 'pool_activate') as activate:
            app.pool_auto_rotate()
            activate.assert_not_called()
        with app.db() as c:
            row = c.execute('select * from pool where id=?', (cur,)).fetchone()
        self.assertEqual(row['status'], '待选')

    def test_auto_redraw_skips_main_when_pool_active(self):
        self.keymap['google'] = 'urn_google'
        self.proxies['google'] = dict(server='cur.invalid', port=443, client_id='cur-cid',
                                      all_client_ids=['cur-cid'], host=None, url='https://cur.invalid:443',
                                      location_name='Cur')
        self.record('google', client_id='cur-cid', ok=0, ip=None, qualified=0, east_ready=0)
        self.insert_pool(status='使用中')
        with patch.object(app, 'redraw') as redraw:
            app.auto_redraw_pass()
            redraw.assert_not_called()
        self.proxies.pop('google')
        with patch.object(app, 'redraw') as redraw:
            app.auto_redraw_pass()
            redraw.assert_called_once_with('google', '自动', 'auto')

    def test_speed_bench_rejects_bad_samples(self):
        proxy = 'https://secret.invalid:8443'
        with patch.object(app.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '200 1250000 5000000', '')) as run:
            self.assertEqual(app.speed_bench(proxy), 10.0)
            cmd = run.call_args.args[0]
            self.assertIn('%{http_code}', str(cmd))
            self.assertNotIn('secret', str(cmd))
            self.assertIn(proxy, run.call_args.kwargs['input'])
        for rc, out in ((28, '200 1250000 5000000'), (0, '403 1250000 5000000'),
                        (0, '200 1250000 1000'), (0, 'bad'), (0, '200 0 5000000')):
            with patch.object(app.subprocess, 'run', return_value=subprocess.CompletedProcess([], rc, out, '')):
                self.assertIsNone(app.speed_bench(proxy), (rc, out))

    def test_probe_speed_only_when_requested(self):
        proxy = dict(server='ca.invalid', port=443, client_id='cid-ca1', all_client_ids=['cid-ca1'],
                     host=None, url='https://ca.invalid:443', location_name='CA')
        data = dict(ip='192.0.2.9', _source='ippure', fraudScore=5, isResidential=True,
                    isBroadcast=False, countryCode='US', region='California', city='LA',
                    timezone='America/Los_Angeles', latitude=34, longitude=-118)
        self.accounts[0]['slot'] = 'ca'
        with patch.object(app, 'refresh_proxy', return_value=proxy), \
             patch.object(app, 'ip_only', return_value=('192.0.2.9', 100)), \
             patch.object(app, 'purity_lookup', return_value=(data, 100, None, False)), \
             patch.object(app, 'latency_bench', return_value=(100, 50)), \
             patch.object(app, 'speed_bench', return_value=12.5) as speed:
            self.assertIsNone(app._probe_account('google', measure_speed=False)['speed_mbps'])
            speed.assert_not_called()
            self.assertEqual(app._probe_account('google', measure_speed=True)['speed_mbps'], 12.5)
            speed.assert_called_once()

    def test_qualified_ips_skips_draw_account(self):
        self.accounts[:] = [{'account': 'google', 'slot': 'east', 'email': ''},
                            {'account': 'pool', 'slot': 'east', 'email': ''}]
        for acct, ip in (('google', '192.0.2.1'), ('pool', '192.0.2.2')):
            self.proxies[acct] = dict(server=acct + '.invalid', port=443, client_id='cid-' + acct,
                                      all_client_ids=['cid-' + acct], host=None,
                                      url='https://' + acct + '.invalid:443', location_name=acct)
            self.record(acct, ip=ip, client_id='cid-' + acct, region='Virginia', east_ready=1,
                        timezone='America/New_York', distance_km=45)
        self.assertEqual(app.qualified_ips('east'), {'192.0.2.1'})

    def test_pool_list_keeps_used_card(self):
        used = self.insert_pool(location_id='used', location_name='Used', status='使用中',
                                speed_mbps=1.0, latency=999)
        for i in range(10):
            self.insert_pool(location_id=f'l{i}', location_name=f'L{i}', status='待选',
                             speed_mbps=100.0, latency=100)
        rows = app.pool_list()
        self.assertEqual(len(rows), app.POOL_TARGET)
        self.assertIn(used, [r['id'] for r in rows])
        app.trim_pool()
        with app.db() as c:
            self.assertEqual(c.execute('select count(*) from pool').fetchone()[0], app.POOL_TARGET)
            self.assertIsNotNone(c.execute('select 1 from pool where id=?', (used,)).fetchone())

    def test_pool_api_validation(self):
        cookie = self.login()
        code, data = self.request('/api/pool-activate', {'id': 'abc'}, cookie)
        self.assertEqual(code, 400)
        self.assertFalse(data['ok'])
        self.accounts[:] = [{'account': 'pool', 'slot': 'east', 'email': ''}]
        code, data = self.request('/api/pool-harvest', {'account': 'pool'}, cookie)
        self.assertEqual(code, 400)
        self.assertIn('抽卡号未接入', data['message'])
        code, data = self.request('/api/settings', {'komari_url': 'ftp://bad'}, cookie)
        self.assertEqual(code, 400)

    def test_frontend_pool_feedback(self):
        js = (ROOT / 'index.html').read_text(encoding='utf-8').split('<script>')[1].split('</script>')[0]
        prefix = """const assert=require('node:assert/strict');
global.fetch=()=>{throw new Error('offline')};
global.document={addEventListener(){},querySelector(){return null}};
global.location={pathname:'/'};
"""
        checks = """
S.me={role:'admin'};S.data={pool_progress:'卡池抽卡 3/30 · City',harvesting:true,activating:false,redraw_log:[],use_account:'google',draw_account:'pool'};
S.pool=[{id:1,location_name:'A',speed_mbps:12,latency:100,status:'使用中'},{id:2,location_name:'B',speed_mbps:10,latency:120,status:'待选'}];
let html=poolView();
assert(html.includes('抽卡中…')&&html.includes('disabled'));
assert(html.includes('使用中')&&html.includes('启用节点'));
S.data.harvesting=false;S.pending={'pool-a':true};
html=poolView();
assert(html.includes('切换中…'));
assert(!html.includes('<style>'));
})()
"""
        subprocess.run(['node', '-'], input=(prefix + js.split('setInterval(tick,')[0] + checks).encode(), check=True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
