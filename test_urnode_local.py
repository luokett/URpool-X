"""Run with python -B test_urnode_local.py. Only synthetic data and in-memory HTTP."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import yaml

sys.dont_write_bytecode = True
import app


ROOT = Path(__file__).resolve().parent
MAIN = 'locked-main'
SLOTS = {MAIN: 'east', 'pinned-east': 'east', 'east2': 'east',
         'ca1': 'ca', 'ca2': 'ca', 'taiwan': 'tw', 'hongkong': 'hk'}
RELAY = 'vless://fake-uuid@relay.invalid:443?type=ws&security=tls&path=%2Fxx&host=ws.invalid#TestRelay'


def forbidden(*args, **kwargs):
    raise AssertionError('Offline guard: real I/O not permitted')


class Offline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'web_token').write_text('old-admin-bookmark\n')
        self.real_keys, self.real_api = app.keys, app.api
        accts = [dict(account=a, slot=s, email='') for a, s in SLOTS.items()]
        proxies = {a: dict(server=a + '.invalid', port=8080, client_id='cid-' + a,
                           all_client_ids=['cid-' + a], host='edge.invalid',
                           url='https://' + a + '.invalid:8080', location_name=a)
                   for a in SLOTS}
        self.curl = app.curl
        self.bench = app.latency_bench
        self.replace(app, latency_bench=lambda proxy: (None, None))
        self.replace(app, BASE=tmp.name, DB_PATH=str(self.root / 'test.db'),
                     RELAY_PATH=str(self.root / 'relay.json'), PUBLIC_BASE='https://panel.invalid', _login_attempts={},
                     DEFAULT_ACCOUNTS=accts, LOCKED={MAIN}, proxies_mem=proxies, _loc_cache={},
                     state=dict(app.state, redrawing=set(), progress={}), keys=forbidden,
                     api=forbidden, curl=forbidden, check_node_cert=lambda: None,
                     check_komari=lambda: None, log=lambda *a: None)
        self.replace(app.urllib.request, urlopen=forbidden)
        self.replace(app.socket, create_connection=forbidden, getaddrinfo=forbidden)
        self.replace(app.socket.socket, connect=forbidden)
        app.init_db()

    def replace(self, obj, **values):
        p = patch.multiple(obj, **values)
        p.start()
        self.addCleanup(p.stop)

    def request(self, path, body=None, cookie='', host='', proto='', ip='127.0.0.1', origin='', **extra):
        # Exercise the actual HTTP parser without sockets or external credentials.
        method = 'GET' if body is None else 'POST'
        payload = json.dumps(body).encode() if body is not None else b''
        headers = {'Content-Length':str(len(payload)), 'Content-Type':'application/json',
                   'Cookie':cookie, 'Host':host, 'X-Forwarded-Proto':proto,'Origin':origin, **extra}
        fields = ''.join(f'{k}: {v}\r\n' for k,v in headers.items() if v)
        raw = f'{method} {path} HTTP/1.0\r\n{fields}\r\n'.encode()
        h = app.H.__new__(app.H)
        h.rfile, h.wfile = io.BytesIO(raw + payload), io.BytesIO()
        h.client_address = (ip, 0)
        h.handle_one_request()
        header, data = h.wfile.getvalue().split(b'\r\n\r\n', 1)
        self.headers = dict(line.split(': ',1) for line in header.decode().split('\r\n')[1:])
        return int(header.split()[1]), json.loads(data) if b'application/json' in header else data.decode()

    def login(self, username='', password='old-admin-bookmark', **options):
        status, data = self.request('/api/auth/login',dict(username=username,password=password),**options)
        self.assertEqual(status,200,data)
        return self.headers['Set-Cookie'].split(';')[0]

    def admin(self, route, body=None):
        if not hasattr(self, 'admin_cookie'):
            self.admin_cookie = self.login()
        code, data = self.request('/' + route, body, self.admin_cookie)
        self.assertEqual(code, 200, data)
        return data

    def record(self, a, **override):
        east = SLOTS[a] == 'east'
        rec = dict(t=app.iso(app.now()), account=a, ip='192.0.2.' + str(list(SLOTS).index(a)+1),
                   client_id='cid-' + a, score_source='ippure', ok=1, qualified=1,
                   cf_challenge=0, fraud=5, residential=1, broadcast=0, country='United States',
                   region='Virginia' if east else 'California', east_ready=int(east),
                   timezone='America/New_York' if east else 'America/Los_Angeles',
                   distance_km=45 if east else 3000, latency=200)
        rec.update(override)
        app.save_probe(rec)
        return rec

    def seed(self):
        app.set_pinned('pinned-east', True)
        self.record(MAIN)
        self.record('pinned-east', score_source='proxycheck', fraud=None, qualified=0, east_ready=0)
        self.record('east2', ip='192.0.2.1')
        self.record('ca1')
        self.record('ca2')
        self.record('taiwan', country='Taiwan', region='Taichung')
        self.record('hongkong', country='Hong Kong', region='Hong Kong')

    def config(self, raw):
        c = yaml.safe_load(raw)
        proxies = {n['name']: n for n in c['proxies']}
        groups = {g['name']: g for g in c['proxy-groups']}
        names = set(proxies) | set(groups) | {'DIRECT', 'REJECT'}
        self.assertEqual(len(names), len(c['proxies']) + len(c['proxy-groups']) + 2)
        for g in groups.values():
            self.assertTrue(g['proxies'])
            self.assertFalse(set(g['proxies']) - names)
            if g['type'] != 'select':
                self.assertTrue(all(p.endswith(('-D', '-W')) or p == 'REJECT' for p in g['proxies']))
        for node in proxies.values():
            if 'dialer-proxy' in node:
                self.assertIn(node['dialer-proxy'], groups)
        for r in c['rules']:
            self.assertIn(r.removesuffix(',no-resolve').split(',')[-1], names)
        for ns in c['dns']['nameserver']:
            self.assertIn(ns.split('#')[-1], groups)
        return c, proxies, groups

    def test_compile_and_old_db(self):
        compile((ROOT / 'app.py').read_bytes(), 'app.py', 'exec')
        with patch.object(app, 'DB_PATH', str(self.root / 'old.db')):
            with app.db() as db:
                db.execute('create table probes(id integer primary key, account text, fraud integer)')
                db.execute("insert into probes(account,fraud) values ('old',5)")
            app.init_db()
            app.init_db()
            with app.db() as db:
                row = dict(db.execute('select * from probes').fetchone())
                self.assertEqual(row['fraud'], 5)
                self.assertEqual(row['score_source'], 'unknown')
                self.assertIsNone(row['client_id'])
                self.assertEqual(row['cf_challenge'], 0)
                self.assertIsNone(row['cold_ms'])
                self.assertIsNone(row['warm_ms'])
                self.assertEqual(db.execute('select count(*) from verified_ips').fetchone()[0], 0)

    @unittest.skipUnless(shutil.which('bash'), '安装脚本测试需要 Bash')
    def test_deploy_unit_and_readiness(self):
        # Redirect both installation targets to the fixture. No systemctl or curl is executed.
        script = (ROOT/'deploy.sh').read_text(encoding='utf-8')
        self.assertIn('DST=/opt/urnode', script)
        self.assertIn('/etc/systemd/system/urnode.service', script)
        script = script.replace('/opt/urnode', './install').replace('/etc/systemd/system/urnode.service','./unit')
        for f in ('app.py','index.html','qrcode.js'):
            shutil.copyfile(ROOT/f,self.root/f)
        fake = """
id() { echo 0; }
systemctl() {
    echo "$*" >> actions
    if [ "$1" = restart ]; then printf 'do-not-print' > install/web_token; fi
}
curl() { echo "$*" >> checks; echo '{"authenticated": false}'; }
sleep() { :; }
"""
        if os.name == 'nt':  # Git Bash cannot apply POSIX modes to an NTFS fixture.
            fake += """
install() {
    if [[ $1 == -d ]]; then mkdir -p "$4"; else cp "$3" "$4"; fi
}
"""
        (self.root/'deploy.sh').write_bytes((fake+script).encode())
        env = {k:v for k,v in os.environ.items() if not k.startswith('URNODE_')}
        env.update(URNODE_PORT='18399', URNODE_PUBLIC='https://node.invalid/',
                   URNODE_REF_NAME='Test City 80%', URNODE_KOMARI_URL='https://test.invalid/a%20b')
        def run():
            return subprocess.run([shutil.which('bash'),'--noprofile','--norc','deploy.sh'], env=env, cwd=self.root,
                                  capture_output=True, timeout=15)
        result = run()
        self.assertEqual(result.returncode,0,(result.stdout,result.stderr))
        self.assertNotIn(b'do-not-print',result.stdout+result.stderr)
        unit = (self.root/'unit').read_text(encoding='utf-8')
        self.assertIn('Environment="URNODE_REF_NAME=Test City 80%%"', unit)
        self.assertIn('URNODE_KOMARI_URL=https://test.invalid/a%%20b', unit)
        self.assertIn('URNODE_PORT=18399', unit)
        self.assertIn('UMask=0077',unit)
        self.assertEqual((self.root/'actions').read_text().splitlines().count('restart urnode.service'),1)
        self.assertNotIn('--now',(self.root/'actions').read_text())
        self.assertIn('127.0.0.1:18399/api/auth/me',(self.root/'checks').read_text())
        for f in ('app.py','index.html','qrcode.js'):
            self.assertEqual((self.root/'install'/f).read_bytes(),(ROOT/f).read_bytes())
        for name, value in [('URNODE_PUBLIC','https://node.invalid/other'),('URNODE_PORT','70000'),
                            ('URNODE_REF_NAME','bad\nOther=bad')]:
            with patch.dict(env,{name:value}):
                self.assertNotEqual(run().returncode,0)
            self.assertEqual((self.root/'unit').read_text(encoding='utf-8'),unit)

    def test_routes_and_variants(self):
        self.seed()
        for relay in (False, True):
            if relay:
                app.save_relays([app.parse_relay_uri(RELAY)])
            c, proxies, groups = self.config(app.clash_yaml())
            self.assertEqual(c['profile'], {'store-selected': True, 'store-fake-ip': True})
            self.assertTrue(c['unified-delay'] and c['tcp-concurrent'])
            self.assertEqual((c['keep-alive-idle'], c['keep-alive-interval'], c['disable-keep-alive']), (30,15,False))
            self.assertNotIn('+.stun.*.*', c['dns']['fake-ip-filter'])
            self.assertEqual(c['dns']['enhanced-mode'], 'fake-ip')
            self.assertFalse(c['ipv6'] or c['dns']['ipv6'])
            for a, slot in SLOTS.items():
                copies = [p for p in proxies.values() if p['server'] == a + '.invalid']
                self.assertEqual(len(copies), 2 if relay and slot != 'hk' else 1)
                for p in copies:
                    self.assertTrue(p['tls'] and not p['udp'] and not p['skip-cert-verify'])
                    if p['name'].endswith('-W'):
                        self.assertEqual(p['dialer-proxy'], '前置中转')
                    else:
                        self.assertTrue(p['name'].endswith('-D'))
                        self.assertNotIn('dialer-proxy', p)
            if relay:
                self.assertEqual(proxies['TestRelay']['ws-opts']['headers']['Host'], 'ws.invalid')
            for g in ('美东', '美东自动热备', 'AI', 'AI自动选', '家宽', '家宽自动'):
                self.assertIn(g, groups)
            for removed in ('加州测速', '加州直连', '香港 HK', '台湾 TW'):
                self.assertNotIn(removed, groups)
            self.assertEqual(groups['美东']['type'], 'select')
            self.assertEqual(groups['AI']['type'], 'select')
            self.assertEqual(groups['AI']['proxies'][0], 'AI自动选')
            self.assertTrue(any('ca1' in p for p in groups['AI']['proxies']))
            manual = groups['美东']['proxies']
            self.assertIn(MAIN, manual[0])
            self.assertIn('★', manual[0])
            self.assertIn('美东自动热备', manual)
            self.assertIn('REJECT', manual)
            self.assertTrue(any('pinned-east' in p and '美东' in p for p in manual))
            self.assertTrue(any('east2' in p and '美东VA·5分' in p for p in manual))
            self.assertEqual(groups['美东自动热备']['type'], 'fallback')
            self.assertTrue(any(MAIN in p for p in groups['美东自动热备']['proxies']))
            speed = groups['AI自动选']
            self.assertEqual([speed[k] for k in ('type','interval','timeout','tolerance','lazy','expected-status')],
                             ['url-test', 600, 5000, 100, True, 204])
            self.assertTrue(any('ca1' in p for p in speed['proxies']))
            self.assertFalse(any('hk' in p for p in groups['家宽自动']['proxies']))
            rules = c['rules']
            self.assertEqual(rules[0], 'GEOSITE,private,DIRECT')
            self.assertFalse(any(r.startswith('IP-CIDR,') and '/32,' in r for r in rules))
            self.assertEqual(rules[-3:], ['GEOSITE,cn,DIRECT','GEOIP,CN,DIRECT,no-resolve','MATCH,家宽'])
            for port in (3478,19302,443):
                self.assertIn(f'AND,((NETWORK,UDP),(DST-PORT,{port})),REJECT', rules)
            for group, domains in (
                ('AI','chatgpt.com openai.com oaistatic.com oaiusercontent.com sora.com gemini.google.com aistudio.google.com generativelanguage.googleapis.com accounts.google.com labs.google'),):
                for host in domains.split():
                    self.assertTrue(any(r.endswith(',' + host + ',' + group) for r in rules[:-3]))

    def test_empty_and_untrusted_pools(self):
        self.seed()
        self.record(MAIN, score_source='proxycheck')
        self.record('east2', cf_challenge=1)
        self.record('ca1', east_ready=1)
        self.record('pinned-east', client_id='replaced')
        app.save_relays([app.parse_relay_uri(RELAY.replace('TestRelay', 'Relay2'))])
        for empty in (False, True):
            if empty:
                app.proxies_mem.clear()
            _, _, groups = self.config(app.clash_yaml())
            self.assertEqual(groups['美东自动热备']['proxies'], ['REJECT'])

    def test_token_isolation_rotation_and_reassignment(self):
        self.seed()
        app.save_relays([app.parse_relay_uri(RELAY)])
        self.replace(app, PUBLIC_BASE='https://panel.invalid/urnode')
        info = self.admin('api/subscription-info')
        self.assertIsNone(info['friend_url'])
        self.assertEqual(info['admin_url'], 'https://panel.invalid/urnode/')
        self.assertIn('/urnode/s/', info['url'])
        personal = urlsplit(info['url']).path
        self.assertEqual(self.request(personal)[1], app.clash_yaml())
        self.assertIn('TestRelay', self.request(personal)[1])
        self.admin('api/friend-sub', {'account':'ca1'})
        self.assertEqual(self.admin('api/friend-sub')['account'], 'ca1')
        friend = urlsplit(self.admin('api/subscription-info')['friend_url']).path
        self.assertIn('/urnode/f/', friend)
        tokens = [(self.root / name).read_text().strip() for name in ('web_token','sub_token','friend_token')]
        self.assertEqual(len(set(tokens)), 3)
        if os.name == 'posix':
            for name in ('web_token','sub_token','friend_token'):
                self.assertEqual((self.root / name).stat().st_mode & 0o777, 0o600)
        for path in (friend, personal):
            for suffix in ('','index.html','api/state','api/redraw','api/relay','api/subscription-info','api/friend-sub'):
                for body in (None, {}):
                    self.assertIn(self.request(path.removesuffix('sub.yaml') + suffix, body)[0], (403,404))
            self.assertIn(self.request(path, {})[0], (403,404))
        for token in tokens[1:]:
            self.assertIn(self.request('/urnode/'+token+'/api/state')[0], (403,404))
        self.assertIn(self.request(friend.replace('/f/', '/s/'))[0], (403,404))
        self.assertIn(self.request(personal.replace('/s/', '/f/'))[0], (403,404))
        code, raw = self.request(friend+'?download=1')
        self.assertEqual(code, 200)
        for secret in tokens + ['TestRelay','fake-uuid','relay.invalid','前置中转','dialer-proxy'] + list(set(SLOTS)-{'ca1'}):
            self.assertNotIn(secret, raw)
        _, proxies, groups = self.config(raw)
        self.assertEqual([p['server'] for p in proxies.values()], ['ca1.invalid'])
        self.assertEqual(list(groups), ['AI'])
        self.assertEqual(groups['AI']['proxies'], [next(iter(proxies)), 'REJECT'])
        app.proxies_mem.pop('ca1')
        self.assertNotEqual(self.request(friend)[0], 200)
        self.admin('api/friend-sub', {'account':'ca2'})
        self.assertNotEqual(self.request(friend)[0], 200)
        old = urlsplit(self.admin('api/subscription-info')['friend_url']).path
        self.admin('api/friend-sub', {'reset':True})
        self.assertNotEqual(self.request(old)[0], 200)
        new = urlsplit(self.admin('api/subscription-info')['friend_url']).path
        self.assertIn('ca2.invalid', self.request(new)[1])
        self.admin('api/friend-sub', {'revoke':True})
        self.assertNotEqual(self.request(new)[0], 200)
        self.assertIsNone(self.admin('api/subscription-info')['friend_url'])
        self.assertEqual(self.request(personal)[0], 200)

    def test_multi_node_friend_sub_and_east_share_guard(self):
        self.seed()
        app.save_relays([app.parse_relay_uri(RELAY)])
        # East / LOCKED accounts must be rejected from friend sharing
        for blocked in (MAIN, 'pinned-east', 'east2'):
            code, res = self.request('/api/friend-sub', {'accounts': ['ca1', blocked]}, self.login())
            self.assertEqual(code, 400, res)
        # Share multiple non-east accounts cleanly
        res = self.admin('api/friend-sub', {'accounts': ['ca1', 'ca2', 'taiwan']})
        self.assertEqual(res['accounts'], ['ca1', 'ca2', 'taiwan'])
        friend = urlsplit(res['friend_url']).path
        code, raw = self.request(friend)
        self.assertEqual(code, 200)
        # Zero owner usernames, zero relay/east secrets leaked
        for secret in ('TestRelay', 'fake-uuid', '前置中转', 'dialer-proxy', MAIN, 'pinned-east', 'east2', 'hongkong'):
            self.assertNotIn(secret, raw)
        _, proxies, groups = self.config(raw)
        self.assertEqual([p['server'] for p in proxies.values()], ['ca1.invalid', 'ca2.invalid', 'taiwan.invalid'])
        self.assertIn('加州·5分 #1-D', proxies)
        self.assertIn('加州·5分 #2-D', proxies)
        self.assertIn('台湾·5分 #3-D', proxies)
        self.assertEqual(list(groups), ['AI', '自动选最快'])
        self.assertEqual(groups['AI']['proxies'][0], '自动选最快')
        self.assertEqual(groups['自动选最快']['type'], 'url-test')

    def test_stats_and_state(self):
        self.record('ca1', client_id='old')
        for ip in ('a', 'b', None, 'a'):
            self.record('ca1', ip=ip, ok=int(bool(ip)), qualified=int(ip=='a'))
        rs = app.recent('ca1', 10)
        for rows in (rs, [dict(r, client_id=None) for r in rs[:4]] + rs[4:]):
            stats = app.stability_stats(rows)
            self.assertEqual(stats['availability_pct'], 75)
            self.assertEqual(stats['qualified_pct'], 50)
            self.assertAlmostEqual(stats['same_ip_pct'], 66.67, places=2)
            self.assertEqual(stats['ip_changes'], 2)
        card = next(n for n in self.admin('api/state')['nodes'] if n['account']=='ca1')
        self.assertEqual(card['ip_changes'], 2)
        self.assertEqual(card['exit']['score_source'], 'ippure')

    def test_strict_quality(self):
        good = dict(_source='ippure', countryCode='US', timezone='America/New_York',
                    isResidential=True, isBroadcast=False, fraudScore=8)
        self.assertTrue(app.is_east_ready(good,350))
        self.assertFalse(app.is_east_ready(good,351))
        for k,v in [('countryCode','CA'),('timezone','America/Chicago'),('fraudScore',9),
                    ('_source','proxycheck'),('isResidential',1),('isBroadcast',None)]:
            self.assertFalse(app.is_east_ready(dict(good, **{k:v}), 10), k)
        self.assertFalse(app.matches_slot_region('hk',dict(city='Oshkosh',country='United States')))

    def test_protected_and_scoped_delete(self):
        app.set_pinned('pinned-east', True)
        with patch.object(app, 'api') as api:
            for a in (MAIN,'pinned-east'):
                self.assertFalse(app.redraw(a)[0])
                with self.assertRaises(RuntimeError):
                    app.remove_proxies(a)
                for which in ('redraw','slot'):
                    status,_ = self.request('/api/'+which,
                        {'account':a,'slot':'ca','redraw_now':True}, self.login())
                    self.assertIn(status, (403,409))
            api.assert_not_called()
        p = app.proxies_mem['ca1']
        p['all_client_ids'].append('other')
        with patch.object(app,'refresh_proxy',return_value=p), patch.object(app,'api',return_value={}) as api:
            with self.assertRaises(RuntimeError):
                app.remove_proxies('ca1')
            app.remove_proxies('ca1',client_id='other')
            api.assert_called_once_with('ca1','POST','/network/remove-client',{'client_id':'other'})
            self.assertIn('ca1', app.proxies_mem)

    def test_cf_and_probe_cache(self):
        data = dict(countryCode='US', country='United States', region='Virginia',
                    latitude=39, longitude=-77, timezone='America/New_York', fraudScore=6,
                    ip='192.0.2.9', isResidential=True, isBroadcast=False)
        def reply(body, code=200, cf=''):
            return subprocess.CompletedProcess([], 0, json.dumps(body)+f'\n{code}\t{cf}', '')
        ip = reply(dict(info=dict(ip=data['ip'])))
        with patch.object(app,'refresh_proxy',return_value=app.proxies_mem['east2']), \
             patch.object(app,'curl',self.curl), patch.object(app.subprocess,'run') as run:
            run.side_effect = [ip, reply({},403,'challenge'), reply(data), ip]
            r = app.probe_account('east2')
            self.assertEqual(r['score_source'], 'ippure')
            self.assertTrue(r['cf_challenge'])
            self.assertFalse(r['east_ready'])
            self.assertIn('https://my.ippure.com/v1/info', run.call_args_list[1].args[0])
            self.assertIn('https://api.ippure.com/v1/info', run.call_args_list[2].args[0])
            self.assertTrue(app.probe_account('east2')['cf_challenge'])
            self.assertEqual(run.call_count, 4)
            with app.db() as c:
                c.execute('delete from ipcache')
            run.side_effect = [ip, reply({},403), reply(data)]
            r = app.probe_account('east2')
            self.assertTrue(r['east_ready'])
            self.assertFalse(r['cf_challenge'])
            self.assertIn('https://api.ippure.com/v1/info',run.call_args.args[0])
            self.assertEqual(app.recent('east2',1)[0]['client_id'],'cid-east2')
            with app.db() as c:
                c.execute('delete from ipcache')
            run.side_effect = [ip, reply(dict(data,ip='192.0.2.10'))]
            r = app.probe_account('east2')
            self.assertFalse(r['qualified'])
            self.assertEqual(r['score_source'],'unknown')

    def test_reference_never_qualifies(self):
        ip = '192.0.2.9'
        replies = [dict(status='success',country='United States',countryCode='US',regionName='Virginia',
                        lat=39,lon=-77,timezone='America/New_York'),
                   {'status':'ok',ip:{'type':'Residential','risk':2,'proxy':'no'}}]
        with patch.object(app.urllib.request,'urlopen',side_effect=[io.BytesIO(json.dumps(x).encode()) for x in replies]):
            fb = app.ip_api_fallback(ip)
        self.assertEqual((fb['_source'],fb['proxycheck_risk'],fb['fraudScore']),('proxycheck',2,None))
        with patch.object(app,'refresh_proxy',return_value=app.proxies_mem['east2']), \
             patch.object(app,'ip_only',return_value=(ip,120)), \
             patch.object(app,'purity_lookup',return_value=(None,None,'unknown',False)), \
             patch.object(app,'ip_api_fallback',return_value=fb):
            self.assertFalse(app.probe_account('east2')['qualified'])
            self.assertIsNone(app.probe_account('east2')['fraud'])
        self.assertFalse(app.recent('east2',1)[0]['east_ready'])

    def test_candidate_precheck(self):
        city = dict(country_code='us',region='California',location_type='city',name='Example')
        locs = [dict(city,location_id=str(n),provider_count=n) for n in (0,1,2)]
        with patch.object(app, 'find_locs',return_value=locs), patch.object(app,'api') as api:
            api.return_value = {'providers':[{'client_id':'x','tier':1,'location':{'city_location_id':'1'}}]}
            self.assertEqual(app.candidate_pool('CA'), [locs[1]])
            args = api.call_args.args
            self.assertEqual(args[1:3],('POST','/network/find-providers2'))
            self.assertEqual(args[3]['specs'],[{'location_id':'1'}])
            for k,v in dict(strict=True,rank_mode='quality',require_modern_provider=True,ip_family='v4-capable').items():
                self.assertEqual(args[3][k],v)
            api.return_value = {'providers':[]}
            self.assertEqual(app.candidate_pool('CA'), [])
            api.side_effect = TimeoutError()
            self.assertEqual(app.candidate_pool('CA'), [locs[1]])
            east = dict(locs[1],region='Virginia')
            with patch.object(app,'find_locs',return_value=[east,dict(east,provider_count=2,location_id='2')]):
                self.assertEqual(app.candidate_pool('EAST'), [east])

    def test_independent_worker(self):
        started, release, stop = threading.Event(), threading.Event(), threading.Event()
        seen = []
        def wait_for_candidate(*args, **kwargs):
            started.set()
            release.wait(4)
            return []
        def scan(a):
            seen.append(a)
            return None
        def auto():
            app.redraw('ca1')
        with patch.object(app,'candidate_pool',wait_for_candidate), \
             patch.object(app,'auto_redraw_pass',auto), patch.object(app,'refresh_proxy',scan), \
             patch.object(app,'redraw_due',threading.Event()):
            worker = threading.Thread(target=app.redraw_worker,args=(stop,),daemon=True)
            worker.start()
            try:
                app.redraw_due.set()
                self.assertTrue(started.wait(2))
                app.probe_all()
                self.assertEqual(set(seen), set(SLOTS)-{'ca1'})
                self.assertIn('ca1',app.state['redrawing'])
                self.assertFalse(app.redraw('ca1')[0])
                self.assertIsNone(app.probe_account('ca1'))
            finally:
                stop.set()
                release.set()
                app.redraw_due.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())

    def test_tier_three_and_regional_supply(self):
        for target, code, place, level in [('EAST','us','Virginia','city'), ('CA','us','California','city'),
                                            ('HK','hk','Kowloon','city'), ('TW','tw','Taichung','region'),
                                            ('HK','hk','Hong Kong','country')]:
            with self.subTest(place=place):
                loc = dict(country_code=code, region=place, location_type=level, name=place,
                           provider_count=1, location_id='loc')
                provider = dict(client_id='real',tier=3, estimated_bytes_per_second=260000,
                                location={level+'_location_id':'loc'})
                with patch.object(app,'find_locs',return_value=[loc]), patch.object(app,'api') as api:
                    api.return_value = {'providers':[provider]}
                    self.assertEqual(app.candidate_pool(target), [loc])
                    self.assertTrue(api.called)
                    for bad in [dict(network_only=True),dict(match='country'),dict(client_id=' '),
                                dict(location={level+'_location_id':'wrong'})]:
                        api.return_value = {'providers':[dict(provider,**bad)]}
                        self.assertEqual(app.candidate_pool(target), [])
                    api.side_effect = TimeoutError()
                    self.assertEqual(app.candidate_pool(target), [loc])

    def test_benchmark_single_process(self):
        proxy = 'https://secret.invalid:8443'
        for output,expected in [
            ('204 1 1.305\n204 0 0.258\n',(1305,258)),
            ('204 1 0.9\n204 1 0.8\n',(900,None)),
            ('204 1 1.01\n502 0 0.19\n',(1010,None)),
            ('200 1 0.1\n204 0 0.25\n',(None,None)),
            ('204 1 1.005\n',(1005,None)),
            ('bad\n204 0 inf\n',(None,None))]:
            with patch.object(app.subprocess,'run',return_value=subprocess.CompletedProcess([],0,output,'')) as run:
                self.assertEqual(self.bench(proxy),expected)
                run.assert_called_once()
                cmd = run.call_args.args[0]
                self.assertEqual(cmd.count('https://www.gstatic.com/generate_204'),2)
                self.assertIn('num_connects',str(cmd))
                self.assertIn('time_starttransfer',str(cmd))
                self.assertEqual(cmd[cmd.index('--config')+1],'-')
                self.assertNotIn('secret',str(cmd))
                self.assertIn(proxy,run.call_args.kwargs['input'])
        with patch.object(app.subprocess,'run',side_effect=subprocess.TimeoutExpired('curl',12)):
            self.assertEqual(self.bench(proxy),(None,None))

    def test_benchmark_fallback_and_percentiles(self):
        with patch.object(app,'refresh_proxy',return_value=app.proxies_mem['ca1']), \
             patch.object(app,'ip_only',return_value=('192.0.2.30',8000)) as iponly, \
             patch.object(app,'purity_lookup',return_value=(None,None,'timeout',False)), \
             patch.object(app,'ip_api_fallback',return_value=None), \
             patch.object(app,'latency_bench',side_effect=[(1100,210),(1200,None),(None,None)]) as bench:
            for ms in (210,1200,8000):
                self.assertEqual(app.probe_account('ca1')['latency'],ms)
            iponly.return_value = (None,None)
            self.assertFalse(app.probe_account('ca1')['ok'])
            self.assertEqual(bench.call_count,3)
        self.assertEqual(app.recent('ca1',4)[-1]['warm_ms'],210)
        stats = app.stability_stats(app.recent('ca1',4))
        self.assertEqual((stats['warm_p50_ms'],stats['cold_p50_ms']), (210,1150))
        self.assertEqual(stats['availability_pct'],75)
        self.assertTrue(0 <= stats['ai_score'] <= 100)
        self.record('ca2',client_id='older',warm_ms=9000)
        for ms in range(200,400,10):
            self.record('ca2',warm_ms=ms, cold_ms=ms+900, latency=6000)
        card = next(n for n in self.admin('api/state')['nodes'] if n['account']=='ca2')
        self.assertEqual((card['warm_p50_ms'],card['warm_p95_ms'],card['cold_p50_ms']),(295,380,1195))
        self.assertEqual((card['warm_ms'],card['cold_ms']),(390,1290))
        self.assertGreater(card['ai_score'],stats['ai_score'])
        self.record('ca1',warm_ms=950,latency=5)
        _,_,groups = self.config(app.clash_yaml())
        self.assertIn('ca2', groups['AI']['proxies'][1])
        for name in ('AI自动选','家宽自动'):
            self.assertIn('ca2', groups[name]['proxies'][0])

    def test_exact_browser_verification(self):
        ip, changed = '192.0.2.7', '192.0.2.70'
        body = dict(ip=ip,fraud=8,residential=True,broadcast=False,note='浏览器实测')
        def geo(addr, **kwargs):
            return dict(ip=addr, _source='proxycheck',country='United States',region='Virginia',
                        timezone='America/New_York',latitude=39,longitude=-77,proxycheck_risk=53)
        def fallback_pool():
            return self.config(app.clash_yaml())[2]['美东自动热备']['proxies']
        with patch.object(app,'refresh_proxy',return_value=app.proxies_mem['pinned-east']), \
             patch.object(app,'ip_only',return_value=(ip,1800)) as read_ip, \
             patch.object(app,'purity_lookup',return_value=(None,None,'challenge',True)) as pure, \
             patch.object(app,'ip_api_fallback',side_effect=geo) as fallback:
            self.assertFalse(app.probe_account('pinned-east')['qualified'])
            self.admin('api/verify-ip',body)
            with app.db() as db:
                self.assertIsNone(db.execute('select * from ipcache where ip=?',(ip,)).fetchone())
            row = self.admin('api/verified-ips')['ips'][0]
            self.assertEqual((row['ip'],row['fraud'],row['note']),(ip,8,'浏览器实测'))
            for _ in range(2):
                rec = app.probe_account('pinned-east')
                self.assertEqual((rec['score_source'],rec['fraud']),('ippure_manual',8))
                self.assertTrue(rec['qualified'] and rec['cf_challenge'] and app.strict_east(rec))
                self.assertIn('pinned-east',fallback_pool()[0])
            card = next(x for x in self.admin('api/state')['nodes'] if x['account']=='pinned-east')
            self.assertEqual((card['status'],card['exit']['fraudScore']),('ok',8))
            read_ip.return_value = (changed,200)
            self.assertEqual(app.probe_account('pinned-east')['score_source'],'proxycheck')
            self.assertEqual(fallback_pool(),['REJECT'])
            read_ip.return_value = (ip,230)
            self.assertTrue(app.probe_account('pinned-east')['qualified'])
            self.assertEqual(app.east_count(),1)
            self.admin('api/verify-ip', {'ip':ip,'delete':True})
            self.assertEqual(app.east_count(),0)
            self.assertEqual(fallback_pool(),['REJECT'])
            self.assertFalse(app.probe_account('pinned-east')['east_ready'])
            self.admin('api/verify-ip',body)
            fallback.side_effect = None
            fallback.return_value = None
            self.assertFalse(app.probe_account('pinned-east')['qualified'])
            pure.return_value = (dict(geo(ip),_source='ippure',fraudScore=28,isResidential=True,
                                      isBroadcast=False),950,None,False)
            self.assertEqual(app.probe_account('pinned-east')['fraud'],28)

    def test_verify_input_and_token_boundary(self):
        self.seed()
        self.admin('api/friend-sub', {'account':'ca1'})
        info = self.admin('api/subscription-info')
        data = dict(ip='192.0.2.13',fraud=5,residential=True,broadcast=False)
        for u in (info['url'],info['friend_url']):
            for path,body in (('api/verified-ips',None),('api/verify-ip',data)):
                self.assertIn(self.request(urlsplit(u).path.removesuffix('sub.yaml')+path,body)[0],(403,404))
        for bad in (dict(ip='bad'),dict(ip='192.0.2.0/24'),dict(fraud=True),dict(fraud=101),
                    dict(residential='yes'),dict(broadcast=0),dict(note=[]),dict(account='missing')):
            self.assertEqual(self.request('/api/verify-ip',dict(data,**bad),self.admin_cookie)[0],400)
        self.assertEqual(self.admin('api/verified-ips')['ips'],[])

    def test_private_auth(self):
        token = 'not-a-real-secret'
        pc = dict(https_proxy_url=f'https://{token}.edge.invalid:8443',proxy_host='edge.invalid',auth_token=token)
        client = dict(client_id='cid-ca1',proxy_client=pc)
        with patch.object(app,'api',return_value={'clients':[client]}):
            self.assertEqual(app.refresh_proxy('ca1')['auth_token'], token)
        self.seed()
        self.admin('api/friend-sub',{'account':'ca1'})
        app.save_relays([app.parse_relay_uri(RELAY)])
        for mode in (False,True,False):
            if mode or app.setting('use_header_auth',False):
                self.admin('api/settings', {'use_header_auth':mode})
            state = self.admin('api/state')
            self.assertIs(state['rules']['use_header_auth'],mode)
            self.assertNotIn(token,json.dumps(state))
            for raw in (app.clash_yaml(),app.clash_yaml('ca1')):
                _,proxies,_ = self.config(raw)
                nodes = [p for p in proxies.values() if p['server'].endswith('edge.invalid')]
                self.assertTrue(nodes)
                for p in nodes:
                    if mode:
                        self.assertEqual(p['server'],'edge.invalid')
                        self.assertEqual(p['headers'],{'Proxy-Authorization':'Bearer '+token})
                    else:
                        self.assertEqual(p['server'],token+'.edge.invalid')
                        self.assertNotIn('headers',p)
                self.assertNotIn('headers',proxies.get('UR-ca2-D',{}))
        with app.db() as db:
            self.assertNotIn(token,'\n'.join(db.iterdump()))

    def test_offline_pins_sink(self):
        self.seed()
        for acct in (MAIN,'pinned-east'):
            for _ in range(app.DOWN_STREAK):
                self.record(acct,ok=0,ip=None,qualified=0,east_ready=0)
        _,_,groups = self.config(app.clash_yaml())
        manual = groups['美东']['proxies']
        self.assertIn('east2',manual[0])
        for acct in (MAIN,'pinned-east'):
            self.assertTrue(any(acct in n and '[离线]' in n for n in manual))
        self.assertTrue(any('east2' in p for p in groups['美东自动热备']['proxies']))

    def test_redraw_and_settings_validation(self):
        self.seed()
        admin = self.login()
        for payload in ({'auto_redraw':'false'}, {'use_header_auth':1}, {'block_udp':'false'}):
            self.assertEqual(self.request('/api/settings', payload,admin)[0],400)
        with patch.object(app.threading,'Thread') as thread:
            self.assertEqual(self.request('/api/redraw',{'account':'ca1','target':'INVALID'},admin)[0],400)
            app.state['redrawing'].add('ca1')
            self.assertEqual(self.request('/api/redraw',{'account':'ca1','target':'EAST'},admin)[0],409)
            self.assertEqual(self.request('/api/slot',{'account':'ca1','slot':'tw'},admin)[0],409)
            self.assertEqual(app.account_slot('ca1'),'ca')
            thread.assert_not_called()
        app.set_pinned('east2', True)
        with self.assertRaises(ValueError):
            app.set_account_slot('east2','tw')

    def test_current_instance_and_late_discovery(self):
        self.seed()
        self.record('ca1', client_id='other', latency=10, warm_ms=10)
        self.assertNotIn('ca1',str(self.config(app.clash_yaml())[2]['AI自动选']))
        locs = [dict(country_code='us',region='Virginia',location_type='city',name=str(i),
                     location_id=str(i),provider_count=1) for i in range(27)]
        def check(city_id, level, speeds):
            speeds[city_id]=int(city_id)*1000
            return int(city_id)>=25
        with patch.object(app.random, 'shuffle',lambda _:None), patch.object(app,'find_locs',return_value=locs), \
             patch.object(app,'find_providers2_check', check):
            self.assertEqual(app.candidate_pool('EAST'),[locs[26],locs[25]])

    def test_counts_and_relay_name_collisions(self):
        self.seed()
        self.record('ca2', ip='192.0.2.4')
        self.assertEqual(app.ca_count(),1)
        app.proxies_mem['ca1']['client_id']='changed'
        self.assertEqual(app.ca_count(exclude='ca2'),0)
        relays = [dict(app.parse_relay_uri(RELAY),name=n)
                  for n in ('美东', 'DIRECT', 'UR-ca2-D', 'REJECT', '美东')]
        app.save_relays(relays)
        _,_,groups = self.config(app.clash_yaml())
        self.assertEqual(len(groups['前置中转']['proxies']),6)
        self.assertEqual(groups['前置中转']['proxies'].count('DIRECT'),1)

    def test_clean_mounts_and_cookie(self):
        for prefix in ('','/urnode'):
            host = 'panel.invalid:8443'
            origin = 'https://' + host
            self.replace(app, PUBLIC_BASE=origin+prefix)
            for page in ('/', '/login'):
                self.assertEqual(self.request(prefix+page,host=host), (200,(ROOT/'index.html').read_text(encoding='utf-8')))
            self.assertFalse(self.request(prefix+'/api/auth/me')[1]['authenticated'])
            self.assertEqual(self.request(prefix+'/api/state')[0],403)
            for suffix in ('','api/state','api/subscription-info','sub.yaml'):
                self.assertEqual(self.request(prefix+'/old-admin-bookmark/'+suffix)[0],404)
                self.assertNotIn('Set-Cookie',self.headers)
            status,_ = self.request(prefix+'/api/auth/login', {'password':app.web_token()},
                                    host=host,proto='https',origin=origin)
            self.assertEqual(status,200)
            header = self.headers['Set-Cookie']
            for val in ('urnode_sess=','Secure','HttpOnly','SameSite=Lax','Path='+prefix+'/'):
                self.assertIn(val,header)
            self.assertNotIn('old-admin-bookmark',header)
            cookie = header.split(';')[0]
            self.assertEqual(self.request(prefix+'/api/auth/me',cookie=cookie)[1]['role'],'admin')
            status,info = self.request(prefix+'/api/subscription-info',cookie=cookie,host=host,proto='https')
            self.assertEqual(status,200)
            self.assertTrue(info['url'].startswith(origin+prefix+'/s/'))
            self.assertNotIn('old-admin-bookmark',str(info))
            self.assertEqual(self.request(urlsplit(info['url']).path)[0],200)
            self.assertFalse(self.request('/api/auth/me',cookie=cookie+'x')[1]['authenticated'])
            self.assertNotIn('spoof.invalid',str(self.request('/api/subscription-info',cookie=cookie,host='spoof.invalid')))
            self.assertEqual(self.request(prefix+'/api/auth/logout',{},cookie,host=host,origin=origin)[0],200)
            self.assertIn('Max-Age=0',self.headers['Set-Cookie'])
            self.assertFalse(self.request(prefix+'/api/auth/me',cookie=cookie)[1]['authenticated'])

    def test_password_retires_bootstrap_and_sessions(self):
        admin = self.login('admin')
        new = '管理员-test-48'
        self.assertEqual(self.request('/api/auth/password',{'password':new},admin,origin='https://spoof.invalid')[0],403)
        self.assertEqual(self.request('/api/auth/password',{'password':new},admin)[0],200)
        self.assertFalse(self.request('/api/auth/me',cookie=admin)[1]['authenticated'])
        with app.db() as db:
            self.assertNotIn(new,' '.join(db.iterdump()))
        self.assertEqual(self.request('/api/auth/login',{'username':'admin','password':app.web_token()})[0],401)
        self.assertEqual(self.request('/old-admin-bookmark/api/state')[0],404)
        self.assertEqual(self.request('/old-admin-bookmark/sub.yaml')[0],404)
        cookie = self.login('',new)
        self.assertEqual(self.request('/api/auth/logout',{},cookie)[0],200)
        self.assertIn('Max-Age=0',self.headers['Set-Cookie'])
        self.assertFalse(self.request('/api/auth/me',cookie=cookie)[1]['authenticated'])

    def test_ip_login_limit(self):
        for _ in range(12):
            code,_ = self.request('/api/auth/login',{'password':'wrong'},ip='192.0.2.222')
            if code==429:
                break
            self.assertEqual(code,401)
        self.assertEqual(code,429)
        self.login(ip='192.0.2.223')

    def test_proxy_origin_and_login_throttling(self):
        login = '/api/auth/login'
        right = {'password':app.web_token()}
        host = 'panel.invalid'
        for origin in ('null', 'http://panel.invalid', 'https://panel.invalid:99', 'https://other.invalid'):
            self.assertEqual(self.request(login,right,host=host,origin=origin)[0],403)
        self.assertEqual(self.request(login,right,host='other.invalid',origin='https://other.invalid')[0],403)
        self.assertEqual(self.request(login,right,host=host,**{'Sec-Fetch-Site':'cross-site'})[0],403)
        self.assertEqual(self.request(login,right,host=host,**{'Content-Type':'text/plain'})[0],403)
        remote = '192.0.2.20'
        self.login(ip=remote, proto='http')
        self.assertIn('Secure', self.headers['Set-Cookie'])
        for i in range(6):
            self.assertEqual(self.request(login,{'password':'wrong'},ip=remote,
                                          **{'X-Real-IP':'192.0.2.'+str(i)})[0],401)
            if i == 3:
                self.login(ip=remote)
        self.assertEqual(self.request(login,right,ip=remote)[0],429)
        self.assertEqual(self.request(login,right,**{'X-Real-IP':remote})[0],429)
        self.login(**{'X-Real-IP':'192.0.2.21'})

    def empty_install(self):
        self.replace(app, DEFAULT_ACCOUNTS=[], LOCKED=set(), proxies_mem={}, keys=self.real_keys,
                     PUBLIC_BASE='http://127.0.0.1:18399')

    def test_empty_home_on_loopback(self):
        self.empty_install()
        (self.root/'web_token').unlink()
        for name in ('index.html','qrcode.js'):
            self.assertFalse((self.root/name).exists())
            self.assertEqual(self.request('/'+name),(200,(ROOT/name).read_bytes().decode()))
        token = app.web_token()
        cookie = self.login(password=token,host='127.0.0.1:18399',origin=app.PUBLIC_BASE)
        self.assertNotIn('Secure', self.headers['Set-Cookie'])
        with patch.object(app, 'api') as api:
            app.probe_all()
            app.auto_redraw_pass()
            api.assert_not_called()
        code, state = self.request('/api/state',cookie=cookie)
        self.assertEqual((code, state['nodes']), (200, []))
        self.assertNotIn(token, str(state))
        self.assertEqual(self.config(app.clash_yaml())[0]['proxies'], [])

    def test_first_account_and_automatic_draw(self):
        self.empty_install()
        auth, jwt = 'one-time-fake', 'fixture-jwt'
        for idx, mode in enumerate(('api_key','auth_code'),1):
            account, key = 'test'+str(idx), 'urn_test'+str(idx)
            loc = dict(country_code='us',region='California',location_type='city',
                       name='Test City',provider_count=1,location_id='test-city')
            ip = '192.0.2.' + str(idx)
            measured = dict(ip=ip, _source='ippure',countryCode='US',region='California',
                            isResidential=True,isBroadcast=False,fraudScore=6)
            clients, calls = [], []
            def provider(acct, method, path, body=None, timeout=25, bearer=None):
                calls.append(path)
                if path == '/auth/code-login':
                    self.assertEqual(body,{'auth_code':auth})
                    return {'by_jwt':jwt}
                if path == '/account/api-key':
                    self.assertEqual(bearer,jwt)
                    return {'api_key':key}
                if path == '/network/proxies':
                    self.assertEqual(bearer if acct is None else app.keys()[acct], key)
                    return {'clients':clients}
                if path == '/network/find-provider-locations':
                    return {'locations':[loc]}
                if path == '/network/find-providers2':
                    return {'providers':[dict(client_id='abc',location={'city_location_id':'test-city'})]}
                if path == '/network/auth-client':
                    self.assertEqual(acct,account)
                    clients.append(dict(client_id='new-'+account,description=body['description'],
                        proxy_client={'https_proxy_url':'https://edge.invalid'}))
                    return {}
                self.fail(path)
            with patch.object(app,'api',side_effect=provider), patch.object(app.time,'sleep'), \
                 patch.object(app,'ip_only',return_value=(ip,150)), \
                 patch.object(app,'purity_lookup',return_value=(measured,150,None,False)) as pure, \
                 patch.object(app,'log') as logs, \
                 patch.object(threading.Thread,'start',autospec=True,side_effect=lambda t:t.run()):
                result = self.admin('api/add-account',{'account':account, 'slot':'ca',
                                                       mode:auth if mode=='auth_code' else key})
            self.assertTrue(result['ok'])
            self.assertEqual(calls.count('/auth/code-login'),idx-1)
            self.assertEqual(calls.count('/account/api-key'),idx-1)
            self.assertEqual(calls.count('/network/auth-client'),1)
            self.assertEqual(app.keys()[account],key)
            self.assertFalse(app.state['redrawing'])
            self.assertEqual(app.event_log()[0]['result'],'合格')
            self.assertEqual(pure.call_count,2)
            state = self.admin('api/state')
            self.assertTrue(state['nodes'][-1]['qualified'])
            raw = app.clash_yaml()
            self.assertEqual(self.config(raw)[0]['proxies'][-1]['port'],443)
            with app.db() as db:
                visible = str((result,state,raw,logs.call_args_list)) + '\n'.join(db.iterdump())
            for private in (key,jwt,auth,app.web_token(),app.sub_token()):
                self.assertNotIn(private,visible)

    def test_existing_proxy_and_empty_supply(self):
        self.empty_install()
        with patch.object(app,'api',return_value={'clients':[{'proxy_client':{'https_proxy_url':'https://edge.invalid'}}]}), \
             patch.object(app,'probe_account') as probe, patch.object(app,'schedule_redraw') as draw, \
             patch.object(threading.Thread,'start',autospec=True,side_effect=lambda t:t.run()):
            self.admin('api/add-account', {'account':'demo','api_key':'urn_test','slot':'tw'})
            probe.assert_called_once_with('demo')
            draw.assert_not_called()
        with patch.object(app,'candidate_pool',return_value=[]),patch.object(app,'remove_proxies') as remove:
            self.assertFalse(app.redraw('demo')[0])
            remove.assert_not_called()
            self.assertEqual(app.event_log()[0]['result'],'无候选')
            self.assertFalse(app.state['redrawing'])

    def test_first_draw_preserves_unexpected_or_unverified_proxies(self):
        locations = [dict(name='Fixture',location_id=k) for k in ('one','two')]
        good = self.record('east2')
        with patch.object(app,'candidate_pool',return_value=locations), patch.object(app.time,'sleep'), \
             patch.object(app,'create_proxy') as create, patch.object(app,'remove_proxies') as remove, \
             patch.object(app,'refresh_proxy',return_value=app.proxies_mem['east2']) as refresh, \
             patch.object(app,'_probe_account') as probe:
            app.redraw('east2','新号自动建代理')
            remove.assert_not_called()
            create.assert_not_called()
            refresh.return_value = None
            for partial in (dict(good,cf_challenge=1,qualified=0),dict(good,broadcast=None,qualified=0)):
                for samples in ([partial,partial],[good,partial]):
                    probe.side_effect = samples
                    create.reset_mock()
                    self.assertFalse(app.redraw('east2','新号自动建代理')[0])
                    self.assertEqual(app.event_log()[0]['result'],'待复核')
                    self.assertEqual(create.call_count,1)
                    remove.assert_not_called()
            with app.db() as db:
                self.assertEqual(db.execute('select count(*) from badloc').fetchone()[0],0)

    def test_account_errors_hide_secrets(self):
        self.empty_install()
        key, auth = 'urn_fixture-secret', 'example-auth-code'
        admin = self.login()
        with patch.object(app,'api',side_effect=ValueError('invalid header '+key+' '+auth)) as api:
            for body in (dict(api_key=key),dict(auth_code=auth),dict(api_key=key+'\ninvalid'),
                         dict(api_key=key,account=key),dict(api_key=key,auth_code=auth)):
                code, result = self.request('/api/add-account',{'account':'demo', **body},admin)
                self.assertEqual(code,400)
                self.assertNotIn(key,str(result))
                self.assertNotIn(auth,str(result))
            self.assertEqual(api.call_count,2)
        self.assertEqual(app.keys(),{})
        self.assertEqual(app.all_accounts(),[])
        with patch.object(app.urllib.request,'urlopen',return_value=io.BytesIO(b'{}')) as send:
            self.real_api(None,'GET','/network/proxies',bearer=key)
            req = send.call_args.args[0]
            self.assertEqual(req.get_header('Authorization'), 'Bearer '+key)
            self.assertNotIn('Authorization',req.headers)  # redirectable headers

    def test_friend_crud_privacy_and_roles(self):
        self.seed()
        app.save_relays([app.parse_relay_uri(RELAY)])
        admin = self.login()
        def manage(**body):
            code, data = self.request('/api/friends',body,admin,host='panel.invalid',proto='https')
            self.assertEqual(code,200,data)
            self.assertNotIn('pass_hash',str(data))
            return data.get('friend')
        secret='alice-pass-456'
        user = manage(username='alice',display_name='小伙伴',password=secret,
                      allowed_accounts=['ca1','taiwan',MAIN,'pinned-east','east2'])
        fid = user['id']
        self.assertEqual(set(user['allowed_accounts']),{'ca1','taiwan'})
        self.assertNotIn(secret,str(user))
        self.assertEqual(self.request('/api/friends',dict(username='alice',password=secret),admin)[0],400)
        self.assertEqual(self.request('/api/friends',dict(username='admin',password=secret),admin)[0],400)
        status,all_users=self.request('/api/friends',cookie=admin)
        self.assertEqual(status,200)
        self.assertEqual(all_users['login_url'],'https://panel.invalid/')
        self.assertTrue(user['sub_url'].startswith('https://panel.invalid/f/'))
        self.assertEqual(len(all_users['friends']),1)
        self.assertNotIn('pass_hash',str(all_users))
        with app.db() as db:
            self.assertNotIn(secret,' '.join(db.iterdump()))
        fc = self.login('alice',secret)
        status,view=self.request('/api/portal/state',cookie=fc,host='panel.invalid')
        self.assertEqual(status,200)
        self.assertEqual(view['sub_url'],user['sub_url'])
        self.assertEqual(len(view['nodes']),2)
        for bad in [MAIN,'pinned-east','east2','ca1','ca2','taiwan','@','TestRelay','Komari',
                    'proxy_host','auth_token','relay.invalid','pass_hash','old-admin-bookmark','192.0.2.']:
            self.assertNotIn(bad,json.dumps(view,ensure_ascii=False))
        for path in ('state','friends','subscription-info','verified-ips','friend-sub'):
            self.assertIn(self.request('/api/'+path,cookie=fc)[0],(403,404))
        for path in ('friends','settings','relay','add-account','pin','redraw','slot','verify-ip',
                     'auth/password','probe','friend-sub'):
            self.assertIn(self.request('/urnode/api/'+path,{},fc)[0],(403,404))
        self.assertIn(self.request('/api/portal/state',cookie=admin)[0],(403,404))
        ids = [n['id'] for n in view['nodes']]
        for forbidden_ids in ([],[MAIN],['east2'],['ca2'],[ids[0],'pinned-east'],[123]):
            self.assertIn(self.request('/api/portal/selection',dict(selected_ids=forbidden_ids),fc)[0],(400,403))
        self.assertEqual(self.request('/api/portal/selection',dict(selected_ids=ids,block_udp=False),fc)[0],200)
        state=self.request('/api/portal/state',cookie=fc)[1]
        self.assertEqual(set(state['selected_ids']),set(ids))
        self.assertFalse(state['block_udp'])
        path=urlsplit(state['sub_url']).path
        code,raw=self.request(path)
        self.assertEqual(code,200)
        c,proxies,groups=self.config(raw)
        self.assertEqual(len(proxies),2)
        self.assertIn('自动选最快',groups)
        self.assertNotIn('dialer-proxy',raw)
        self.assertNotIn('TestRelay',raw)
        self.assertNotIn('DST-PORT,3478',raw)
        self.assertIn('DOMAIN-SUFFIX,douyin.com,DIRECT',c['rules'])
        self.assertIn('PROCESS-NAME,WeChat.exe,DIRECT',c['rules'])
        self.assertNotIn('DST-PORT,3478',self.request('/urnode'+path)[1])
        self.assertIn('DST-PORT,3478',app.clash_yaml())
        self.assertEqual(self.request('/api/portal/selection',dict(reset_token=True),fc)[0],200)
        self.assertEqual(self.request(path)[0],404)
        path=urlsplit(self.request('/api/portal/state',cookie=fc)[1]['sub_url']).path
        user=manage(id=fid,reset_token=True)
        self.assertEqual(self.request(path)[0],404)
        path=urlsplit(user['sub_url']).path
        self.assertEqual(self.request(path)[0],200)
        manage(id=fid,password='updated-pass-456',allowed_accounts=['ca1'])
        self.assertIn(self.request('/api/portal/state',cookie=fc)[0],(401,403,404))
        fc=self.login('alice','updated-pass-456')
        self.assertNotIn('taiwan.invalid',self.request(path)[1])
        manage(id=fid,enabled=False)
        self.assertEqual(self.request(path)[0],404)
        self.assertIn(self.request('/api/portal/state',cookie=fc)[0],(401,403,404))
        manage(id=fid,enabled=True)
        self.assertFalse(self.request('/api/auth/me',cookie=fc)[1]['authenticated'])
        manage(id=fid,delete=True)
        self.assertEqual(self.request(path)[0],404)
        self.assertEqual(self.request('/api/friends',cookie=admin)[1]['friends'],[])

    def test_rescope_and_cross_friend_isolation(self):
        self.seed()
        admin=self.login()
        def create(name, scope):
            return self.request('/api/friends',dict(username=name,password='friend-12345',allowed_accounts=scope),admin)
        self.assertEqual(create('blocked',[MAIN])[0],400)
        first=create('alice',['ca1'])[1]['friend']
        self.assertEqual(create('bob',[])[0],200)
        ca=self.login('alice','friend-12345')
        cb=self.login('bob','friend-12345')
        alice=self.request('/api/portal/state',cookie=ca)[1]
        bob=self.request('/api/portal/state',cookie=cb)[1]
        self.assertEqual(len(bob['nodes']),4)
        self.assertEqual(self.request('/api/portal/selection',dict(selected_ids=[bob['nodes'][0]['id']]),ca)[0],400)
        self.assertEqual(self.request('/api/portal/selection',dict(selected_ids=[alice['nodes'][0]['id']]),ca)[0],200)
        legacy=urlsplit(self.admin('api/friend-sub',{'account':'ca1'})['url']).path
        app.set_account_slot('ca1','east')
        self.assertEqual(self.request('/api/portal/state',cookie=ca)[1]['nodes'],[])
        for url in (legacy,urlsplit(first['sub_url']).path):
            self.assertIn(self.request(url)[0],(404,503))
        with self.assertRaises(LookupError):
            app.clash_yaml(['ca1',MAIN,'pinned-east'])
        self.assertEqual(self.request('/api/portal/selection',dict(selected_ids=alice['selected_ids']),ca)[0],400)

    def test_portal_missing_nodes_and_tampered_scope(self):
        self.seed()
        admin = self.login()
        user = self.request('/api/friends',dict(username='guest',password='portal-pass',allowed_accounts=['ca1']),admin)[1]['friend']
        fc = self.login('guest','portal-pass')
        url = urlsplit(user['sub_url']).path
        self.assertEqual(self.request(url)[0],200)
        self.assertIn(self.request('/api/friends',dict(username='b',password='123'))[0],(403,404))
        self.assertEqual(self.request('/api/portal/selection',dict(selected_ids=[],block_udp=True),fc)[0],400)
        self.assertEqual(self.request('/api/portal/selection',dict(allowed_accounts=[],id=2),fc)[0],400)
        for _ in range(app.DOWN_STREAK):
            self.record('ca1',ok=0,ip=None,qualified=0)
        self.assertEqual(self.request(url)[0],503)
        self.record('ca1')
        self.assertEqual(self.request(url)[0],200)
        app.proxies_mem.pop('ca1')
        self.assertEqual(self.request(url)[0],503)
        self.assertNotIn('TestRelay',self.request(url)[1])

    def test_east_alias_and_events(self):
        self.seed()
        admin=self.login()
        friend=self.request('/api/friends',dict(username='test-guest',password='example-guest',allowed_accounts=['ca1']),admin)[1]['friend']
        fc=self.login('test-guest','example-guest')
        for i in range(65):
            app.add_redraw_log('ca1', 'a', 'b', 'ok', str(i))
        self.assertIn(self.request('/api/events',cookie=fc)[0], (403,404))
        self.assertEqual(len(self.request('/api/events',cookie=admin)[1]['events']),65)
        app.proxies_mem['ca1']=dict(app.proxies_mem[MAIN])
        self.assertIn(self.request(urlsplit(friend['sub_url']).path)[0],(404,503))
        self.assertEqual(self.request('/api/portal/state',cookie=fc)[1]['nodes'],[])
        with self.assertRaises(LookupError):
            app.clash_yaml(['ca1'])

    def test_rules_servers_qr_and_batch(self):
        self.seed()
        admin = self.login()
        self.assertEqual(self.request('/qrcode.js')[0], 200)
        self.assertEqual(self.request('/urnode/qrcode.js')[0], 200)
        # Custom rules CRUD & YAML reflection
        self.assertEqual(self.request('/api/custom-rules', {'action': 'add', 'domain': 'bad domain', 'target': 'AI'}, admin)[0], 400)
        self.assertEqual(self.request('/api/custom-rules', {'action': 'add', 'domain': 'https://site.invalid/chat', 'target': 'AI'}, admin)[0], 200)
        self.assertEqual(self.request('/api/custom-rules', {'action': 'add', 'domain': 'docs.invalid', 'target': 'DIRECT'}, admin)[0], 200)
        st, state = self.request('/api/state', cookie=admin)
        self.assertEqual(st, 200)
        self.assertEqual([r['domain'] for r in state['rules']['custom_rules']], ['site.invalid', 'docs.invalid'])
        yaml_raw = app.clash_yaml()
        self.assertIn('DOMAIN-SUFFIX,site.invalid,AI', yaml_raw)
        self.assertIn('DOMAIN-SUFFIX,docs.invalid,DIRECT', yaml_raw)
        self.assertNotIn('site.invalid', app.clash_yaml(['ca1']))
        self.assertEqual(self.request('/api/custom-rules', {'action': 'delete', 'domain': 'site.invalid'}, admin)[0], 200)
        self.assertNotIn('DOMAIN-SUFFIX,site.invalid', app.clash_yaml())
        # Sub token rotation
        old_u = self.request('/api/subscription-info', cookie=admin)[1]['url']
        new_u = self.request('/api/sub-reset', {}, admin)[1]['url']
        self.assertNotEqual(old_u, new_u)
        self.assertEqual(self.request(urlsplit(old_u).path)[0], 404)
        self.assertEqual(self.request(urlsplit(new_u).path)[0], 200)
        # Servers CRUD
        self.assertEqual(self.request('/api/servers', {'action': 'add', 'name': ''}, admin)[0], 400)
        self.assertEqual(self.request('/api/servers', {'action': 'add', 'name': 'Azure 东京', 'region': '日本', 'spec': '2核4G', 'usage': '备用', 'console_url': 'https://console.invalid'}, admin)[0], 200)
        srvs = self.request('/api/state', cookie=admin)[1]['infra']['servers']
        added = next(s for s in srvs if s['name'] == 'Azure 东京')
        self.assertEqual(self.request('/api/servers', {'action': 'edit', 'id': added['id'], 'name': 'Azure 东京Pro'}, admin)[0], 200)
        self.assertEqual(self.request('/api/servers', {'action': 'delete', 'id': added['id']}, admin)[0], 200)
        self.assertFalse(any(s['id'] == added['id'] for s in self.request('/api/state', cookie=admin)[1]['infra']['servers']))
        # Batch redraw queues only unqualified non-protected nodes
        self.record('ca1', ok=0, ip=None, qualified=0)
        self.record(MAIN, ok=0, ip=None, qualified=0)
        with patch.object(app, 'schedule_redraw') as sched:
            code, res = self.request('/api/redraw-batch', {}, admin)
            self.assertEqual(code, 200)
            self.assertIn('ca1', res['queued'])
            self.assertNotIn(MAIN, res['queued'])
            self.assertTrue(sched.called)

    def test_frontend_workspaces(self):
        js = (ROOT/'index.html').read_text(encoding='utf-8').split('<script>')[1].split('</script>')[0]
        prefix = """const assert=require('node:assert/strict');
global.fetch=()=>{throw new Error('offline')};
global.document={addEventListener(){},querySelector(){return null}};
global.location={pathname:'/urnode/login'};
"""
        checks = """
assert.equal(mount(),'/urnode/');
location.pathname='/login';assert.equal(mount(),'/');
const evil='<img src=x onerror=alert(1)>';
const page=loginView(evil);
assert(!page.includes(evil));
assert(page.includes('method="post"'));
assert(overview({nodes:[],rules:{}}).includes('尚未接入'));
assert(!overview({nodes:[],rules:{}}).includes('自购基准'));
for(const label of ['URNode','家宽节点控制台','username','password'])assert(page.includes(label));
const item={account:'test',slot:'ca',online:true,qualified:true,exit:{ip:'192.0.2.7',city:evil, fraudScore:5},
history:[],warm_p50_ms:260,warm_p95_ms:300,ai_score:90,sample_count:4,same_ip_pct:100};
const data={nodes:[item],rules:{},redraw_log:[]};
S.data=data;
for(const v of ['cards','table']){
 S.view=v;
 const html=overview(data);
 assert(html.includes(v==='cards'?'nodegrid':'<table'));
 assert(html.includes('260ms')&&!html.includes(evil));
}
assert.equal((nodeCard(item).match(/class="k"/g)||[]).length,4);
assert(detailView(item).includes('冷延迟'));
S.query='nomatch';assert.equal(visibleNodes([item]).length,0);
S.data={nodes:[{id:'opaque',region:'加州',number:1,city:evil,slot:'ca',label:evil,online:true}],
        selected_ids:['opaque'],sub_url:'https://panel.invalid/f/test/sub.yaml'};
S.chosen=['opaque'];
const pick=pickView(),guide=guideView();
assert(pick.includes('保存我的选择')&&pick.includes('aria-pressed="true"')&&!pick.includes(evil));
assert(!pick.includes('美东自动')&&!pick.includes('前置')&&!pick.includes('实测'));
assert.equal(navFriend.length,2);assert.equal(navAdmin.length,4);
for(const label of ['FlClash','Clash Verge Rev','portalUdp','portal-reset','下载 YAML'])assert(guide.includes(label));
assert(!personForm({username:evil,display_name:evil,allowed_accounts:[]}).includes(evil));
document.querySelector=()=>({});
document.body={style:{}};
S.sub={url:'https://panel.invalid/s/test/sub.yaml'};
closeSheet();assert(S.sub&&subscriptionView().includes('快捷分享'));
})()
"""
        subprocess.run(['node','-'],input=(prefix+js.split('setInterval(tick,')[0]+checks).encode(),check=True)

    def test_render_safety(self):
        js = (ROOT/'index.html').read_text(encoding='utf-8').split('<script>')[1].split('</script>')[0]
        prefix = """const assert=require('node:assert/strict');
global.fetch=()=>{throw new Error('offline')};
global.document={addEventListener(){},querySelector(){return null}};
"""
        checks = """
const unsafe='<img src=x onerror=alert(1)>';
const item={account:unsafe,slot_label:unsafe,online:true,score_source:'ippure_manual',
    same_ip_pct:100,warm_ms:233,cold_ms:950,warm_p95_ms:326,ai_score:81,
    sample_count:3,exit:{ip:'192.0.2.7',org:unsafe,cf_challenge:true,fraudScore:8,
    verification:{note:unsafe,residential:1,broadcast:0,fraud:8}}};
const card=nodeCard(item);
for(const word of ['浏览器核验','233ms','326ms','950ms','81','verify'])assert(card.includes(word),word);
assert(!card.includes(unsafe));
assert(!nodeCard({account:'empty',exit:null,history:[]}).includes('undefined'));
S.sub={url:'https://panel.invalid/urnode/s/abc/sub.yaml'};
S.data={nodes:[item],rules:{use_header_auth:true}};
assert(subscriptionView().includes('headerAuth'));
assert(!verificationView(item).includes(unsafe));
})()
"""
        subprocess.run(['node','-'], input=(prefix+js.split('setInterval(tick,')[0]+checks).encode(),check=True)

    def test_script(self):
        html = (ROOT/'index.html').read_text(encoding='utf-8')
        scripts = re.findall(r'<script>(.*?)</script>',html,re.S)
        self.assertTrue(scripts)
        subprocess.run(['node','--check','-'],input='\n'.join(scripts).encode(), check=True)
        for text in ('api/friend-sub','same_ip_pct','availability_pct','score_source','ip_changes',
                     'api/verify-ip','use_header_auth','cold_ms','warm_p50_ms','warm_p95_ms','ai_score'):
            self.assertIn(text, scripts[0])


if __name__ == '__main__':
    unittest.main(verbosity=2)
