#!/usr/bin/env python3
"""URpool — dual-account residential proxy pool with Clash subscription hosting.

This is a clean-room rewrite: the public HTTP API, subscription format and
environment variables are kept compatible, while the implementation is new.
Secrets stay in the data directory (keys.json, token files) and are never
written to the database or returned by the API.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import math
import os
import random
import re
import secrets as pysecrets
import socket
import sqlite3
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
STATIC_DIR = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get('URNODE_HOME', '/opt/urnode')
API = 'https://api.bringyour.com'
DB_PATH = f'{BASE}/urnode.db'
PORT = int(os.environ.get('URNODE_PORT', '18300'))
PUBLIC_BASE = os.environ.get('URNODE_PUBLIC', f'http://127.0.0.1:{PORT}').rstrip('/')
CERT_DOMAIN = os.environ.get('URNODE_CERT_DOMAIN') or (urllib.parse.urlsplit(PUBLIC_BASE).hostname or '')

DEFAULT_ACCOUNTS = []
LOCKED = set()
USE_ACCOUNT = 'google'
DRAW_ACCOUNT = 'pool'

SLOT_LABEL = {
    'east': '美东家宽', 'ca': '加州家宽', 'hk': '香港家宽', 'tw': '台湾家宽',
    'sg': '新加坡家宽', 'jp': '日本家宽', 'tr': '土耳其家宽', 'fr': '法国家宽',
    'au': '澳洲家宽', 'gb': '英国家宽', 'nl': '荷兰家宽',
    'hawaii_locked': '夏威夷保留', 'general': '通用家宽',
}
SLOT_TARGET = {
    'east': 'EAST', 'ca': 'CA', 'hk': 'HK', 'tw': 'TW', 'sg': 'SG', 'jp': 'JP',
    'tr': 'TR', 'fr': 'FR', 'au': 'AU', 'gb': 'GB', 'nl': 'NL',
}
TARGET_TO_SLOT = {v: k for k, v in SLOT_TARGET.items()}
SLOT_COUNTRY_MATCH = {
    'hk': ('hong kong', 'hk'),
    'tw': ('taiwan', 'tw'),
    'sg': ('singapore', 'sg'),
    'jp': ('japan', 'jp'),
    'tr': ('turkey', 'türkiye', 'turkiye', 'tr'),
    'fr': ('france', 'fr'),
    'au': ('australia', 'au'),
    'gb': ('united kingdom', 'great britain', 'england', 'gb', 'uk'),
    'nl': ('netherlands', 'the netherlands', 'nl'),
}

REF_LAT = float(os.environ.get('URNODE_REF_LAT', '38.9072'))
REF_LON = float(os.environ.get('URNODE_REF_LON', '-77.0369'))
REF_TZ = os.environ.get('URNODE_REF_TZ', 'America/New_York')
REFERENCE = {
    'label': '目标点', 'ip': '', 'fraudScore': None, 'isResidential': None,
    'asn': None, 'org': '', 'region': '', 'city': os.environ.get('URNODE_REF_NAME', 'Washington, D.C.'),
    'timezone': REF_TZ, 'lat': REF_LAT, 'lon': REF_LON,
    'note': '美东节点按与目标点的距离和时区筛选',
}
SKIPPED = []
DEFAULT_KOMARI_URL = os.environ.get('URNODE_KOMARI_URL', '')
SERVERS = []

FRAUD_MAX = 15
EAST_FRAUD_MAX = 8
EAST_MAX_KM = 350
MAX_PER_CITY = 2
MIN_CA = 2
REDRAW_MAX = 8
FIRST_DRAW_REASON = '新号自动建代理'
PROBE_INTERVAL = 180
DOWN_STREAK = 3
BAD_STREAK = 2
IPCACHE_TTL = 6 * 3600
VERIFIED_SOURCES = ('ippure', 'ippure_manual')
POOL_TARGET = 10
POOL_MIN_SPEED = 7
POOL_REFILL_THRESHOLD = 7

EAST_TIERS = [
    ['Virginia', 'Maryland', 'District of Columbia'],
    ['Pennsylvania', 'Delaware', 'New Jersey', 'New York'],
    ['North Carolina', 'South Carolina', 'Ohio', 'Connecticut', 'Massachusetts', 'West Virginia'],
    ['Maine', 'New Hampshire', 'Vermont', 'Rhode Island', 'Georgia', 'Michigan', 'Indiana', 'Kentucky', 'Florida'],
]
CA_BAY_NEAR = {'Milpitas', 'Campbell', 'San Carlos', 'Alviso', 'Roseville', 'Santa Clara', 'Fremont'}
US_OTHER_STATES = ['Texas', 'Washington', 'Oregon', 'Nevada', 'Arizona', 'Colorado',
                   'Illinois', 'Minnesota', 'Utah', 'Tennessee', 'Missouri', 'Wisconsin']
COUNTRY_QUERY = {
    'HK': (['Hong Kong', 'Kowloon', 'Tsuen Wan', 'Tai Po'], 'hk'),
    'TW': (['Taiwan', 'Taipei', 'Taichung', 'Keelung'], 'tw'),
    'SG': (['Singapore', 'Changi'], 'sg'),
    'JP': (['Japan', 'Tokyo', 'Chiba', 'Osaka'], 'jp'),
    'TR': (['Turkey', 'Istanbul', 'Ankara'], 'tr'),
    'FR': (['France', 'Paris', 'Lyon', 'Marseille'], 'fr'),
    'AU': (['Australia', 'Sydney', 'Melbourne', 'Brisbane'], 'au'),
    'GB': (['United Kingdom', 'London', 'Manchester', 'Birmingham'], 'gb'),
    'NL': (['Netherlands', 'Amsterdam', 'Rotterdam'], 'nl'),
}
VALID_TARGETS = {'auto', 'EAST', 'CA', 'HK', 'TW', 'SG', 'JP', 'TR', 'FR', 'AU', 'GB', 'NL', 'US'}
REGION_ABBR = {
    'California': 'CA', 'Hawaii': 'HI', 'Virginia': 'VA', 'Maryland': 'MD', 'District of Columbia': 'DC',
    'Pennsylvania': 'PA', 'New Jersey': 'NJ', 'New York': 'NY', 'Delaware': 'DE', 'North Carolina': 'NC',
    'South Carolina': 'SC', 'Ohio': 'OH', 'Massachusetts': 'MA', 'Connecticut': 'CT', 'Florida': 'FL',
    'Texas': 'TX', 'Washington': 'WA', 'Oregon': 'OR', 'Illinois': 'IL', 'Georgia': 'GA', 'Colorado': 'CO',
    'Maine': 'ME', 'Michigan': 'MI', 'Indiana': 'IN', 'Kentucky': 'KY', 'New Hampshire': 'NH', 'Vermont': 'VT',
}

lock = threading.RLock()
state = {
    'pool_stop': False, 'pool_progress': '', 'activating': False, 'harvesting': False,
    'rate_limit_until': 0.0, 'probe_running': False, 'last_probe': None, 'next_probe': None,
    'pool_started_at': None, 'activate_started_at': None, 'probe_started_at': None,
    'redrawing': set(), 'progress': {}, 'progress_started': {},
    'komari': {'online': None, 'latency_ms': None, 'checked_at': None},
    'node_cert': {'domain': CERT_DOMAIN, 'expires_at': None, 'days_left': None, 'status': 'unknown'},
    'server_health': {},
}
proxies_mem = {}
redraw_due = threading.Event()
_account_locks = {}


def account_lock(account):
    with lock:
        return _account_locks.setdefault(account, threading.RLock())


def now():
    return datetime.now(timezone.utc)


def iso(d):
    return d.strftime('%Y-%m-%dT%H:%M:%SZ') if d else None


def log(*a):
    print(datetime.now().strftime('%m-%d %H:%M:%S'), *a, flush=True)


def haversine_km(lat1, lon1, lat2, lon2):
    try:
        la1, lo1, la2, lo2 = map(math.radians, [float(lat1), float(lon1), float(lat2), float(lon2)])
        dlat, dlon = la2 - la1, lo2 - lo1
        a = math.sin(dlat / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(dlon / 2) ** 2
        return int(round(6371 * 2 * math.asin(math.sqrt(min(1.0, a)))))
    except Exception:
        return None


def country_abbr_of(rec):
    code = rec.get('country_code') or rec.get('countryCode') or rec.get('country') or ''
    code = code.strip().lower()
    if code in ('us', 'usa', 'united states', 'united states of america'):
        return 'US'
    return next((k.upper() for k, names in SLOT_COUNTRY_MATCH.items() if code in names), '')


def matches_slot_region(slot, rec):
    if slot not in SLOT_COUNTRY_MATCH:
        return True
    return country_abbr_of(rec) == slot.upper()


# ---------------------------------------------------------------------------
# Files and database
# ---------------------------------------------------------------------------
def keys():
    path = f'{BASE}/keys.json'
    if not os.path.exists(path):
        return {}
    with open(path, encoding='utf-8') as f:
        return json.load(f) or {}


def save_keys(kmap):
    tmp = f'{BASE}/keys.json.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(kmap, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, f'{BASE}/keys.json')


RELAY_PATH = f'{BASE}/relay.json'


def load_relays():
    if not os.path.exists(RELAY_PATH):
        return []
    try:
        with open(RELAY_PATH, encoding='utf-8') as f:
            return json.load(f) or []
    except Exception:
        return []


def save_relays(items):
    tmp = f'{RELAY_PATH}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(items, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, RELAY_PATH)


def parse_relay_uri(uri):
    uri = (uri or '').strip()
    u = urllib.parse.urlparse(uri)
    scheme = (u.scheme or '').lower()
    name = urllib.parse.unquote(u.fragment or '').strip() or '美西中转'
    name = re.sub(r'["\r\n]', '', name)[:40]
    qs = urllib.parse.parse_qs(u.query)
    q1 = lambda k, d='': (qs.get(k) or [d])[0]
    if scheme == 'vless':
        if not u.username or not u.hostname:
            raise ValueError('VLESS 链接缺少 UUID 或服务器地址')
        port = u.port or 443
        sec = q1('security', 'none').lower()
        net = q1('type', 'tcp').lower()
        node = {
            'name': name, 'type': 'vless', 'server': u.hostname, 'port': port,
            'uuid': urllib.parse.unquote(u.username), 'udp': True,
            'tls': sec in ('tls', 'reality'), 'skip-cert-verify': q1('allowInsecure') in ('1', 'true'),
        }
        sni = q1('sni') or q1('host') or u.hostname
        if node['tls'] and sni:
            node['servername'] = sni
        fp = q1('fp')
        if fp:
            node['client-fingerprint'] = fp
        flow = q1('flow')
        if flow:
            node['flow'] = flow
        if net == 'ws':
            node['network'] = 'ws'
            wopts = {'path': urllib.parse.unquote(q1('path', '/'))}
            whost = q1('host') or sni
            if whost:
                wopts['headers'] = {'Host': whost}
            node['ws-opts'] = wopts
        elif net == 'grpc':
            node['network'] = 'grpc'
            node['grpc-opts'] = {'grpc-service-name': q1('serviceName', '')}
        return node
    if scheme == 'trojan':
        if not u.username or not u.hostname:
            raise ValueError('Trojan 链接缺少密码或服务器地址')
        node = {
            'name': name, 'type': 'trojan', 'server': u.hostname, 'port': u.port or 443,
            'password': urllib.parse.unquote(u.username), 'udp': True,
            'sni': q1('sni') or u.hostname, 'skip-cert-verify': q1('allowInsecure') in ('1', 'true'),
        }
        if q1('type', '').lower() == 'ws':
            node['network'] = 'ws'
            node['ws-opts'] = {'path': urllib.parse.unquote(q1('path', '/')), 'headers': {'Host': q1('host') or node['sni']}}
        return node
    if scheme in ('socks', 'socks5'):
        if not u.hostname or not u.port:
            raise ValueError('SOCKS 链接缺少地址或端口')
        node = {'name': name, 'type': 'socks5', 'server': u.hostname, 'port': u.port, 'udp': True}
        if u.username:
            node['username'] = urllib.parse.unquote(u.username)
        if u.password:
            node['password'] = urllib.parse.unquote(u.password)
        return node
    raise ValueError('目前支持 vless://、trojan://、socks5:// 分享链接')


@contextmanager
def db():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        c.execute('pragma busy_timeout=30000')
        with c:
            yield c
    finally:
        c.close()


def init_db():
    with db() as c:
        c.executescript('''
        create table if not exists probes(id integer primary key, t text, account text, ip text, fraud integer,
            residential integer, broadcast integer, country text, region text, city text, asn integer, org text,
            latency integer, ok integer, qualified integer, error text, location_name text);
        create index if not exists probes_acct on probes(account, id);
        create table if not exists ipcache(ip text primary key, t real, data text);
        create table if not exists verified_ips(
            ip text primary key, fraud integer not null, residential integer not null,
            broadcast integer not null, note text, verified_at text not null);
        create table if not exists redraw_log(id integer primary key, t text, account text, frm text, too text,
            result text, note text);
        create table if not exists settings(k text primary key, v text);
        create table if not exists friends(
            id integer primary key autoincrement, username text unique not null collate nocase,
            display_name text, pass_hash text not null, sub_token text unique not null,
            allowed_accounts text not null, selected_accounts text not null,
            block_udp integer not null default 1, enabled integer not null default 1,
            created_at text, updated_at text);
        create table if not exists sessions(
            digest text primary key, friend_id integer, expires integer not null);
        create index if not exists sessions_owner on sessions(friend_id);
        create index if not exists sessions_expire on sessions(expires);
        create table if not exists badloc(location_id text primary key, t real, name text);
        create table if not exists pool(id integer primary key, t text, account text, location_id text,
            location_name text, location_type text, country_code text, ip text, city text, region text,
            fraud integer, residential integer, latency integer, speed_mbps real, status text, client_id text,
            provider_client_id text);
        ''')
        try:
            c.execute('pragma journal_mode=wal')
        except sqlite3.DatabaseError:
            pass
        pool_cols = {r['name'] for r in c.execute('pragma table_info(pool)')}
        if 'provider_client_id' not in pool_cols:
            c.execute('alter table pool add column provider_client_id text')
        cols = {r['name'] for r in c.execute('pragma table_info(probes)')}
        for col, typ in [('t', 'text'), ('ip', 'text'), ('fraud', 'integer'), ('residential', 'integer'),
                         ('broadcast', 'integer'), ('country', 'text'), ('region', 'text'), ('city', 'text'),
                         ('asn', 'integer'), ('org', 'text'), ('latency', 'integer'), ('ok', 'integer'),
                         ('qualified', 'integer'), ('error', 'text'), ('location_name', 'text'),
                         ('cold_ms', 'integer'), ('warm_ms', 'integer'), ('speed_mbps', 'real'),
                         ('timezone', 'text'), ('distance_km', 'integer'), ('east_ready', 'integer'),
                         ('client_id', 'text'), ('score_source', "text not null default 'unknown'"),
                         ('cf_challenge', 'integer not null default 0'), ('country_code', 'text'),
                         ('proxycheck_risk', 'integer')]:
            if col not in cols:
                c.execute(f'alter table probes add column {col} {typ}')


def setting(k, default=None):
    with db() as c:
        r = c.execute('select v from settings where k=?', (k,)).fetchone()
    return json.loads(r['v']) if r else default


def set_setting(k, v):
    with db() as c:
        c.execute('insert or replace into settings values(?,?)', (k, json.dumps(v)))


# ---------------------------------------------------------------------------
# Accounts, pins and slots
# ---------------------------------------------------------------------------
def all_accounts():
    overrides = setting('account_slots', {})
    res = []
    for a in DEFAULT_ACCOUNTS:
        item = dict(a)
        if item['account'] not in LOCKED and item['account'] in overrides:
            item['slot'] = overrides[item['account']]
        res.append(item)
    known = {a['account'] for a in res}
    for extra in setting('extra_accounts', []):
        if extra.get('account') and extra['account'] not in known:
            acct = extra['account']
            slot = overrides.get(acct, extra.get('slot', 'east'))
            res.append({'account': acct, 'email': extra.get('email', ''), 'slot': slot})
            known.add(acct)
    return res


@contextmanager
def idle_account(account):
    guard = account_lock(account)
    if not guard.acquire(blocking=False):
        raise ValueError('该账号正在检测或重抽')
    try:
        if account in state['redrawing']:
            raise ValueError('该账号正在重抽')
        yield
    finally:
        guard.release()


def set_account_slot(account, slot):
    if not isinstance(slot, str) or slot not in SLOT_LABEL or slot == 'hawaii_locked':
        raise ValueError('未知槽位')
    with idle_account(account), lock:
        if protected(account):
            raise ValueError('永久保留或已钉住，禁止更改槽位')
        ov = setting('account_slots', {})
        ov[account] = slot
        set_setting('account_slots', ov)


def account_slot(account):
    for a in all_accounts():
        if a['account'] == account:
            return a.get('slot', 'general')
    return 'general'


def pinned_set():
    return set(setting('pinned_accounts', []))


def protected(account):
    return account in LOCKED or account in pinned_set()


def set_pinned(account, val):
    with idle_account(account), lock:
        if account in LOCKED:
            raise ValueError('该节点已永久锁定')
        ps = pinned_set()
        if val:
            ps.add(account)
        else:
            ps.discard(account)
        set_setting('pinned_accounts', sorted(ps))


def add_redraw_log(account, frm, too, result, note):
    with db() as c:
        c.execute('insert into redraw_log(t,account,frm,too,result,note) values(?,?,?,?,?,?)',
                  (iso(now()), account, frm, too, result, note))
    log('REDRAW', account, frm, '->', too, result, note)


# ---------------------------------------------------------------------------
# Infrastructure telemetry
# ---------------------------------------------------------------------------
def _cert_info(domain, cert_paths):
    exp_dt = None
    for cert_path in cert_paths:
        try:
            if os.path.exists(cert_path):
                r = subprocess.run(['openssl', 'x509', '-enddate', '-noout', '-in', cert_path],
                                   capture_output=True, text=True, timeout=5)
                m = re.search(r'notAfter=(.+)', r.stdout)
                if m:
                    exp_dt = datetime.strptime(m.group(1).strip(), '%b %d %H:%M:%S %Y %Z').replace(tzinfo=timezone.utc)
                    break
        except Exception:
            pass
    if exp_dt is None:
        try:
            ctx = ssl.create_default_context()
            with socket.create_connection((domain, 443), timeout=5) as sock:
                with ctx.wrap_socket(sock, server_hostname=domain) as ssock:
                    na = ssock.getpeercert().get('notAfter')
                    if na:
                        exp_dt = datetime.strptime(na, '%b %d %H:%M:%S %Y %Z').replace(tzinfo=timezone.utc)
        except Exception:
            pass
    if exp_dt:
        days = int((exp_dt - now()).total_seconds() // 86400)
        st = 'danger' if days <= 3 else ('warn' if days <= 14 else 'ok')
        return {'domain': domain, 'expires_at': iso(exp_dt), 'days_left': days, 'status': st}
    return {'domain': domain, 'expires_at': None, 'days_left': None, 'status': 'unknown'}


def check_node_cert():
    if CERT_DOMAIN and CERT_DOMAIN not in ('localhost', '127.0.0.1', '::1'):
        state['node_cert'] = _cert_info(CERT_DOMAIN, (f'/etc/letsencrypt/live/{CERT_DOMAIN}/fullchain.pem',))


def host_telemetry():
    info = {}
    try:
        if hasattr(os, 'statvfs') and os.path.exists('/'):
            st = os.statvfs('/')
            total_b = st.f_blocks * st.f_frsize
            avail_b = st.f_bavail * st.f_frsize
            used_b = total_b - (st.f_bfree * st.f_frsize)
            info['disk_total_gb'] = round(total_b / (1024 ** 3), 1)
            info['disk_free_gb'] = round(avail_b / (1024 ** 3), 1)
            info['disk_pct'] = round(100 * used_b / max(1, total_b))
        if os.path.exists('/proc/meminfo'):
            mem = {}
            with open('/proc/meminfo') as f:
                for line in f:
                    k, _, v = line.partition(':')
                    nums = v.strip().split()
                    if nums and nums[0].isdigit():
                        mem[k] = int(nums[0])
            tot = mem.get('MemTotal', 0)
            avail = mem.get('MemAvailable', mem.get('MemFree', 0))
            if tot > 0:
                info['mem_total_gb'] = round(tot / (1024 ** 2), 2)
                info['mem_used_gb'] = round((tot - avail) / (1024 ** 2), 2)
                info['mem_pct'] = round(100 * (tot - avail) / tot)
        if os.path.exists('/proc/loadavg'):
            with open('/proc/loadavg') as f:
                info['load_1m'] = float(f.read().split()[0])
        if os.path.exists('/proc/uptime'):
            with open('/proc/uptime') as f:
                sec = float(f.read().split()[0])
                info['uptime_days'] = round(sec / 86400, 1)
    except Exception:
        pass
    return info


def get_servers():
    raw = setting('servers')
    if not isinstance(raw, list) or not raw:
        return [dict(s) for s in SERVERS]
    out = []
    for s in raw[:50]:
        if isinstance(s, dict) and s.get('id') and s.get('name'):
            out.append(dict(s))
    return out or [dict(s) for s in SERVERS]


def normalize_server(body, existing=None):
    if not isinstance(body, dict):
        raise ValueError('参数格式错误')
    name = (body.get('name') or (existing or {}).get('name') or '').strip()[:60]
    if not name:
        raise ValueError('请填写服务器名称')

    def clean_str(key, limit=160):
        v = body.get(key, (existing or {}).get(key, ''))
        return str(v or '').strip()[:limit]

    def clean_url(key):
        v = clean_str(key, 300)
        if v and not v.startswith(('http://', 'https://')):
            raise ValueError(f'{key} 必须以 http:// 或 https:// 开头')
        return v

    sid = clean_str('id', 40) or ('srv-' + pysecrets.token_hex(4))
    if not re.fullmatch(r'[A-Za-z0-9._-]+', sid):
        sid = 'srv-' + pysecrets.token_hex(4)
    return {
        'id': sid, 'name': name, 'region': clean_str('region', 40), 'role': clean_str('role', 120),
        'spec': clean_str('spec', 80), 'usage': clean_str('usage', 30) or '备用',
        'free_tag': clean_str('free_tag', 60), 'console_url': clean_url('console_url'),
        'extra_url': clean_url('extra_url'), 'health_url': clean_url('health_url'),
        'ssh': clean_str('ssh', 160), 'warn': clean_str('warn', 240),
    }


def check_servers_health():
    res = {}
    for s in get_servers():
        u = (s.get('health_url') or '').strip()
        if not u.startswith(('http://', 'https://')):
            continue
        t0 = time.time()
        ok, ms = False, None
        try:
            req = urllib.request.Request(u, headers={'User-Agent': 'URpool/1'})
            with urllib.request.urlopen(req, timeout=6) as r:
                ok = 200 <= r.status < 500
                ms = int((time.time() - t0) * 1000)
        except urllib.error.HTTPError as e:
            ok = 200 <= e.code < 500
            ms = int((time.time() - t0) * 1000)
        except Exception:
            ok = False
        res[s['id']] = {'online': ok, 'latency_ms': ms, 'checked_at': iso(now())}
    with lock:
        state['server_health'] = res


def check_komari():
    url = (setting('komari_url', DEFAULT_KOMARI_URL) or DEFAULT_KOMARI_URL).strip()
    if not url:
        return
    t0 = time.time()
    online, ms = False, None
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'URpool/1'})
        with urllib.request.urlopen(req, timeout=10) as r:
            online = 200 <= r.status < 500
            ms = int((time.time() - t0) * 1000)
    except urllib.error.HTTPError as e:
        online = 200 <= e.code < 500
        ms = int((time.time() - t0) * 1000)
    except Exception:
        online = False
    state['komari'] = {'online': online, 'latency_ms': ms, 'checked_at': iso(now())}


# ---------------------------------------------------------------------------
# Upstream API and proxy metadata
# ---------------------------------------------------------------------------
def api(account, method, path, body=None, timeout=25, bearer=None):
    hdr = {'Content-Type': 'application/json', 'User-Agent': 'URpool/1'}
    tok = bearer if bearer is not None else (keys().get(account) if account else None)
    req = urllib.request.Request(API + path, method=method, headers=hdr,
                                 data=json.dumps(body).encode() if body is not None else None)
    if tok:
        req.add_unredirected_header('Authorization', 'Bearer ' + tok)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read() or b'null')
            if tok and tok in json.dumps(data, ensure_ascii=False):
                raise RuntimeError('上游响应包含请求凭据')
            return data
    except urllib.error.HTTPError as e:
        raise RuntimeError(f'HTTP {e.code} {path}') from None


def proxy_meta_all():
    raw = setting('proxy_meta', {})
    return raw if isinstance(raw, dict) else {}


def get_proxy_meta(account):
    meta = proxy_meta_all().get(account)
    return dict(meta) if isinstance(meta, dict) else None


def save_proxy_meta(account, loc):
    meta = {k: loc.get(k) for k in (
        'location_id', 'name', 'location_type', 'country_code',
        'provider_client_id', 'city', 'region', 'country') if loc.get(k) is not None}
    if not meta.get('name') and loc.get('location_name'):
        meta['name'] = loc.get('location_name')
    if not meta:
        return
    with lock:
        all_meta = proxy_meta_all()
        all_meta[account] = meta
        set_setting('proxy_meta', all_meta)


def refresh_proxy(account):
    d = api(account, 'GET', '/network/proxies')
    if not isinstance(d, dict) or d.get('error') or not isinstance(d.get('clients'), list):
        raise RuntimeError('代理列表响应异常')
    clients = [c for c in d['clients'] if isinstance(c, dict) and c.get('proxy_client')]
    if not clients:
        with lock:
            proxies_mem.pop(account, None)
        return None
    clients.sort(key=lambda c: str(c.get('create_time') or ''))
    c = clients[-1]
    pc = c['proxy_client']
    if not isinstance(pc, dict):
        raise RuntimeError('代理列表响应异常')
    url = pc.get('https_proxy_url')
    if not isinstance(url, str):
        raise RuntimeError('无有效的 HTTPS 托管代理')
    try:
        u = urllib.parse.urlparse(url)
        parsed_port = u.port
    except ValueError:
        raise RuntimeError('无有效的 HTTPS 托管代理') from None
    if u.scheme != 'https' or not u.hostname or not c.get('client_id'):
        raise RuntimeError('无有效的 HTTPS 托管代理')
    port = parsed_port or pc.get('https_proxy_port') or 443
    if not str(port).isascii() or not str(port).isdigit() or not 1 <= int(port) <= 65535:
        raise RuntimeError('无效的托管代理端口')
    token = pc.get('auth_token')
    host = pc.get('proxy_host')
    if not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9._~+/=-]+', token):
        token = None
    if not isinstance(host, str) or not re.fullmatch(r'[A-Za-z0-9._-]+', host):
        host = None
    if host and (not token or token.lower() in host.lower()):
        host = None
    desc = c.get('description')
    location_name = re.sub(r'^HTTPS proxy · ', '', desc if isinstance(desc, str) else '')
    if ('://' in location_name or u.hostname in location_name.lower()
            or (token and token.lower() in location_name.lower())):
        location_name = ''
    info = {
        'client_id': c['client_id'], 'url': url, 'server': u.hostname,
        'port': int(port), 'host': host, 'auth_token': token,
        'location_name': location_name,
        'all_client_ids': [x['client_id'] for x in clients if x.get('client_id')],
    }
    meta = get_proxy_meta(account)
    if meta and (not location_name or meta.get('name') == location_name):
        info['location_name'] = location_name or meta.get('name') or ''
        for k in ('location_id', 'location_type', 'country_code', 'provider_client_id'):
            if meta.get(k) is not None:
                info[k] = meta[k]
    with lock:
        proxies_mem[account] = info
    return info


class AccountInputError(ValueError):
    """Only locally authored messages are safe to return to the caller."""


def add_or_update_account(account, auth_code=None, api_key=None, email='', slot='east'):
    account = (account or '').strip()
    if not re.fullmatch(r'[A-Za-z0-9_.-]{2,40}', account) or account.lower().startswith('urn_'):
        raise AccountInputError('账号名请用 2–40 位字母、数字、点、下划线或短横线，不要填写密钥')
    if (not isinstance(email, str) or 'urn_' in email.lower()
            or any(s and s in (account, email) for s in (api_key, auth_code) if isinstance(s, str))):
        raise AccountInputError('请勿在账号名或邮箱中填写凭据')
    with idle_account(account):
        if protected(account):
            raise AccountInputError('永久保留或已钉住，禁止替换')
        has_proxy = _save_account(account, auth_code, api_key, email, slot)
        if account == DRAW_ACCOUNT:
            return f'抽卡账号 {account} 已接入（只抽卡，不进订阅）'
        if not has_proxy:
            schedule_redraw(account, FIRST_DRAW_REASON, 'auto')
            return f'账号 {account} 已接入（无现有代理，已自动开抽）'
    threading.Thread(target=probe_account, args=(account,), daemon=True).start()
    return f'账号 {account} 已接入并触发首次实测'


def _save_account(account, auth_code, api_key, email, slot):
    if not isinstance(slot, str) or slot not in SLOT_LABEL or slot == 'hawaii_locked':
        raise AccountInputError('未知目标地区')
    if (bool(auth_code) == bool(api_key) or not isinstance(auth_code or api_key, str)
            or not (auth_code or api_key).strip()):
        raise AccountInputError('请提供一项有效的 Auth Code 或 API Key')
    if api_key:
        final_key = api_key.strip()
        final_key = 'urn_' + final_key[4:] if final_key[:4].lower() == 'urn_' else final_key
        if not re.fullmatch(r'urn_[!-~]+', final_key):
            raise AccountInputError('API Key 必须以 urn_ 开头且不含空白')
    else:
        r1 = api(None, 'POST', '/auth/code-login', {'auth_code': auth_code.strip()})
        jwt = r1.get('by_jwt') if isinstance(r1, dict) and not r1.get('error') else None
        if not isinstance(jwt, str) or not re.fullmatch(r'[!-~]+', jwt):
            raise AccountInputError('授权码换取登录凭据失败，请检查是否过期')
        r2 = api(None, 'POST', '/account/api-key', {'name': f'urnode-{account}'}, bearer=jwt)
        final_key = r2.get('api_key') if isinstance(r2, dict) and not r2.get('error') else None
        if not isinstance(final_key, str) or not re.fullmatch(r'urn_[!-~]+', final_key):
            raise AccountInputError('创建长期 API Key 失败')
    d = api(None, 'GET', '/network/proxies', bearer=final_key)
    if (not isinstance(d, dict) or d.get('error') or not isinstance(d.get('clients'), list)
            or any(not isinstance(c, dict) for c in d['clients'])):
        raise AccountInputError('无法确认该账号的代理列表')
    has_proxy = any(c.get('proxy_client') for c in d['clients'])
    with lock:
        kmap = keys()
        kmap[account] = final_key
        save_keys(kmap)
        proxies_mem.pop(account, None)
        if account not in {a['account'] for a in DEFAULT_ACCOUNTS}:
            ex = setting('extra_accounts', [])
            if not any(x.get('account') == account for x in ex):
                ex.append({'account': account, 'email': email.strip(), 'slot': slot})
                set_setting('extra_accounts', ex)
            elif account_slot(account) != slot:
                set_account_slot(account, slot)
    return has_proxy


# ---------------------------------------------------------------------------
# Probes, benchmarks and verification
# ---------------------------------------------------------------------------
def curl(url_proxy, target, timeout=25):
    t0 = time.monotonic()
    fmt = r'\n%{http_code}\t%header{cf-mitigated}'
    try:
        r = subprocess.run(
            ['curl', '-q', '-sS', '-m', str(timeout), '--config', '-', '--noproxy', '',
             '-H', 'Accept: application/json', '-w', fmt, target],
            input='proxy = ' + json.dumps(url_proxy) + '\n',
            capture_output=True, text=True, errors='replace', timeout=timeout + 2,
        )
    except (subprocess.TimeoutExpired, OSError):
        return 1, '', None, '探针超时或无法启动', 0, False
    ms = int((time.monotonic() - t0) * 1000)
    body, _, footer = r.stdout.rpartition('\n')
    status, _, cf = footer.partition('\t')
    status = int(status) if status.isdigit() else 0
    err = f'curl 错误 {r.returncode}' if r.returncode else f'HTTP {status}'
    return r.returncode, body, ms, err, status, cf.strip().lower() == 'challenge'


def latency_bench(proxy_url, timeout=12):
    url = 'https://www.gstatic.com/generate_204'
    try:
        result = subprocess.run(
            ['curl', '-q', '-sS', '--config', '-', '--noproxy', '', '--max-time', str(timeout),
             '-w', r'%{http_code} %{num_connects} %{time_starttransfer}\n',
             '-o', os.devnull, url, '-o', os.devnull, url],
            input='proxy = ' + json.dumps(proxy_url) + '\n',
            capture_output=True, text=True, timeout=timeout * 2 + 2)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None, None

    def sample(line, reused):
        try:
            status, connections, seconds = line.split()
            count, elapsed = int(connections), float(seconds)
            if status != '204' or (count != 0 if reused else count < 1):
                return None
            if math.isfinite(elapsed) and 0 < elapsed <= timeout:
                return max(1, round(elapsed * 1000))
        except (ValueError, OverflowError):
            pass
        return None

    rows = result.stdout.splitlines()
    cold = sample(rows[0], False) if rows else None
    warm = sample(rows[1], True) if cold and len(rows) == 2 and not result.returncode else None
    return cold, warm


def valid_score(value):
    return type(value) in (int, float) and 0 <= value <= 100


def purity_lookup(proxy_url):
    errors, challenged = [], False
    for host in ('my.ippure.com', 'api.ippure.com'):
        rc, out, ms, err, status, challenge = curl(proxy_url, f'https://{host}/v1/info')
        challenged |= challenge
        if not rc and status == 200 and not challenge:
            try:
                j = json.loads(out)
                if isinstance(j, dict) and valid_score(j.get('fraudScore')):
                    j['ip'] = str(ipaddress.ip_address(j['ip']))
                    if 'latitude' not in j and 'lat' in j:
                        j['latitude'] = j.get('lat')
                    if 'longitude' not in j and 'lon' in j:
                        j['longitude'] = j.get('lon')
                    if 'region' not in j and 'regionName' in j:
                        j['region'] = j.get('regionName')
                    if 'countryCode' not in j and 'country_code' in j:
                        j['countryCode'] = j.get('country_code')
                    if 'asOrganization' not in j:
                        j['asOrganization'] = j.get('org') or j.get('isp') or j.get('asOrganization')
                    j['_source'] = 'ippure'
                    return j, ms, None, challenged
            except (ValueError, KeyError, TypeError):
                pass
            err = '响应缺少有效 IP 或分数'
        errors.append(f'{host} {"CF 挑战" if challenge else err}')
    return None, None, '；'.join(errors), challenged


def speed_bench(proxy_url, timeout=15):
    expected = 5_000_000
    try:
        r = subprocess.run(
            ['curl', '-q', '-sS', '--config', '-', '--noproxy', '', '--max-time', str(timeout),
             '-w', r'%{http_code} %{speed_download} %{size_download}', '-o', os.devnull,
             f'https://speed.cloudflare.com/__down?bytes={expected}'],
            input='proxy = ' + json.dumps(proxy_url) + '\n',
            capture_output=True, text=True, timeout=timeout + 2)
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        return None
    if r.returncode != 0:
        return None
    try:
        status, bps, size = r.stdout.strip().split()
        status, bps, size = int(status), float(bps), int(float(size))
    except (ValueError, OverflowError):
        return None
    if status != 200 or not math.isfinite(bps) or bps <= 0 or size < 500_000:
        return None
    return round(bps * 8 / 1e6, 2)


def ip_only(proxy_url):
    rc, out, ms, _, status, _ = curl(proxy_url, 'https://api.bringyour.com/my-ip-info', 20)
    if not rc and status == 200:
        try:
            return str(ipaddress.ip_address(json.loads(out)['info']['ip'])), ms
        except (ValueError, KeyError, TypeError):
            pass
    return None, None


def ip_api_fallback(ip, cf_blocked=False):
    try:
        ip = str(ipaddress.ip_address(ip))
        url = f'http://ip-api.com/json/{ip}?fields=status,country,countryCode,regionName,city,lat,lon,timezone,isp,org,as,hosting,proxy,mobile'
        with urllib.request.urlopen(url, timeout=8) as r:
            j = json.loads(r.read())
        if j.get('status') != 'success':
            return None
        as_str = j.get('as') or ''
        m = re.match(r'AS(\d+)', as_str)
        asn = int(m.group(1)) if m else None
        is_host = bool(j.get('hosting') or j.get('proxy'))
        pc = None
        try:
            pu = f'https://proxycheck.io/v2/{ip}?vpn=1&asn=1&risk=1'
            req = urllib.request.Request(pu, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=8) as pr:
                pj = json.loads(pr.read())
            if pj.get('status') == 'ok' and ip in pj:
                pc = pj[ip]
        except Exception:
            pass
        if not isinstance(pc, dict):
            pc = None
        pc_type = str((pc or {}).get('type') or '')
        pc_proxy = str((pc or {}).get('proxy') or '').lower() == 'yes'
        pc_risk = (pc or {}).get('risk')
        pc_host = str((pc or {}).get('hostname') or '').lower()
        if pc_type.lower() in ('hosting', 'vpn', 'tor', 'socks', 'compromised server', 'inference engine') or pc_proxy:
            is_host = True
        is_broadband_rdns = any(k in pc_host for k in ('fios', 'comcast', 'charter', 'spectrum', 'cox', 'att', 'cable', 'res', 'dhcp', 'hsd1', 'verizon'))
        is_res = (not is_host) and (pc_type.lower() == 'residential' or is_broadband_rdns)
        return {
            '_source': 'proxycheck' if pc is not None else 'unknown',
            'proxycheck_risk': pc_risk if valid_score(pc_risk) else None,
            'fraudScore': None, 'ip': ip, 'country': j.get('country'),
            'countryCode': j.get('countryCode'), 'region': j.get('regionName'),
            'city': j.get('city'), 'latitude': j.get('lat'), 'longitude': j.get('lon'),
            'timezone': j.get('timezone'), 'asn': asn,
            'asOrganization': j.get('org') or j.get('isp'),
            'isResidential': True if is_res else False if is_host else None,
            'isBroadcast': None,
        }
    except Exception:
        return None


def verified_ips():
    with db() as c:
        return [dict(r) for r in c.execute('select * from verified_ips order by verified_at desc, ip')]


def update_verification(body):
    raw = body.get('ip')
    if not isinstance(raw, str) or '%' in raw:
        raise ValueError('请输入单个有效 IP')
    try:
        ip = str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        raise ValueError('请输入单个有效 IP') from None
    delete = body.get('delete', False)
    if type(delete) is not bool:
        raise ValueError('删除标志应为布尔值')
    with db() as c:
        if delete:
            c.execute('delete from verified_ips where ip=?', (ip,))
        else:
            fraud = body.get('fraud')
            residential, broadcast = body.get('residential'), body.get('broadcast')
            note = body.get('note', '')
            if type(fraud) is not int or not 0 <= fraud <= 100:
                raise ValueError('IPPure 分数须为 0 到 100 的整数')
            if type(residential) is not bool or type(broadcast) is not bool:
                raise ValueError('请确认住宅和广播属性')
            if not isinstance(note, str) or len(note) > 200:
                raise ValueError('备注须为 200 字以内的文字')
            c.execute('''insert or replace into verified_ips
                         (ip,fraud,residential,broadcast,note,verified_at) values(?,?,?,?,?,?)''',
                      (ip, fraud, residential, broadcast, note.strip(), iso(now())))
        c.execute('delete from ipcache where ip=?', (ip,))
    return ip


def apply_verification(ip, data):
    if not data or not ip or data.get('ip') != ip:
        return None
    if data.get('_source') == 'ippure':
        return data
    if data.get('_source') not in ('proxycheck', 'unknown') or not country_abbr_of(data):
        return data
    with db() as c:
        verified = c.execute('select * from verified_ips where ip=?', (ip,)).fetchone()
    if not verified:
        return data
    return dict(data, _source='ippure_manual', fraudScore=verified['fraud'],
                isResidential=bool(verified['residential']), isBroadcast=bool(verified['broadcast']))


def is_east_ready(data, dist_km):
    return bool(data and data.get('_source') in VERIFIED_SOURCES
                and data.get('isResidential') is True and data.get('isBroadcast') is False
                and country_abbr_of(data) == 'US' and data.get('timezone') == REF_TZ
                and valid_score(data.get('fraudScore')) and data['fraudScore'] <= EAST_FRAUD_MAX
                and dist_km is not None and 0 <= dist_km <= EAST_MAX_KM)


def has_verified_score(rec):
    return bool(rec and rec.get('ok') and rec.get('ip') and rec.get('score_source') in VERIFIED_SOURCES
                and rec.get('residential') == 1 and rec.get('broadcast') == 0
                and valid_score(rec.get('fraud')))


def strict_east(rec):
    return bool(has_verified_score(rec) and rec.get('east_ready')
                and (rec['score_source'] == 'ippure_manual' or not rec.get('cf_challenge'))
                and rec['fraud'] <= EAST_FRAUD_MAX and country_abbr_of(rec) == 'US'
                and rec.get('timezone') == REF_TZ and rec.get('distance_km') is not None
                and 0 <= rec['distance_km'] <= EAST_MAX_KM)


def meets_slot(account, rec):
    if not has_verified_score(rec):
        return False
    slot = account_slot(account)
    if slot == 'east':
        return strict_east(rec)
    if slot == 'ca':
        return rec.get('region') == 'California' and rec['fraud'] <= 10
    return matches_slot_region(slot, rec) and rec['fraud'] <= FRAUD_MAX


def probe_account(account, measure_speed=None):
    guard = account_lock(account)
    if not guard.acquire(blocking=False):
        return None
    try:
        if account in state['redrawing']:
            return None
        if measure_speed is None:
            measure_speed = account in (USE_ACCOUNT, DRAW_ACCOUNT)
        return _probe_account(account, measure_speed=measure_speed)
    finally:
        guard.release()


def _probe_account(account, measure_speed=False):
    rec = dict(account=account, t=iso(now()), ok=0, qualified=0, east_ready=0,
               error=None, score_source='unknown', cf_challenge=0, cold_ms=None, warm_ms=None, latency=None)
    try:
        p = refresh_proxy(account)
    except Exception:
        rec['error'] = '代理列表获取失败'
        p = proxies_mem.get(account)
    if not p:
        rec['error'] = rec['error'] or '该账号没有托管代理'
        save_probe(rec)
        return rec
    rec.update(client_id=p['client_id'], location_name=p.get('location_name'))
    ip, ms = ip_only(p['url'])
    data = None
    if ip and account not in state['redrawing']:
        with db() as c:
            r = c.execute('select t,data from ipcache where ip=?', (ip,)).fetchone()
        if r and time.time() - r['t'] < IPCACHE_TTL:
            try:
                cached = json.loads(r['data'])
            except (ValueError, TypeError):
                cached = None
            if (isinstance(cached, dict) and cached.get('ip') == ip
                    and cached.get('_source') in ('ippure', 'proxycheck', 'unknown')):
                data = cached
                rec['cf_challenge'] = int(bool(data.get('_cf_challenge')))
    if data is None:
        data, ms2, err, challenge = purity_lookup(p['url'])
        rec['cf_challenge'] = int(challenge)
        if data and ip and ip != data['ip']:
            rec['error'] = '探测期间出口 IP 变化，暂不采信纯净度'
            data = None
        elif data:
            if not ip:
                ip, ms = data['ip'], ms2
        elif ip:
            data = ip_api_fallback(ip, cf_blocked=challenge)
            if not data:
                rec['error'] = f'出口已通，纯净度未知：{err}'
        else:
            rec['error'] = f'代理检测失败：{err}'
        if data and data.get('ip') == ip and data.get('_source') in ('ippure', 'proxycheck', 'unknown'):
            fields = ('ip', 'country', 'countryCode', 'region', 'city', 'latitude', 'longitude', 'timezone',
                      'asn', 'asOrganization', 'isResidential', 'isBroadcast', 'fraudScore', '_source', 'proxycheck_risk')
            cached = {k: data[k] for k in fields if k in data}
            cached['_cf_challenge'] = challenge
            with db() as c:
                c.execute('insert or replace into ipcache values(?,?,?)', (ip, time.time(), json.dumps(cached)))
    rec.update(ok=int(bool(ip)), ip=ip)
    if ip:
        cold, warm = latency_bench(p['url'])
        speed = speed_bench(p['url']) if measure_speed else None
        rec.update(speed_mbps=speed, cold_ms=cold, warm_ms=warm,
                   latency=warm if warm is not None else cold if cold is not None else ms)
    data = apply_verification(ip, data)
    if data:
        dist = haversine_km(REF_LAT, REF_LON, data.get('latitude'), data.get('longitude'))
        source = data.get('_source', 'unknown')
        rec.update(
            score_source=source, fraud=data.get('fraudScore') if source in VERIFIED_SOURCES else None,
            proxycheck_risk=data.get('proxycheck_risk') if source == 'proxycheck' else None,
            residential=data.get('isResidential') if type(data.get('isResidential')) is bool else None,
            broadcast=data.get('isBroadcast') if type(data.get('isBroadcast')) is bool else None,
            country=data.get('country'), country_code=country_abbr_of(data),
            region=data.get('region'), city=data.get('city'), asn=data.get('asn'),
            org=data.get('asOrganization'), timezone=data.get('timezone'), distance_km=dist,
            east_ready=int(is_east_ready(data, dist)
                           and (source == 'ippure_manual' or not rec['cf_challenge'])),
        )
        rec['qualified'] = int(meets_slot(account, rec)
                               and (rec.get('speed_mbps') is None or rec['speed_mbps'] >= POOL_MIN_SPEED))
    save_probe(rec)
    return rec


def save_probe(rec):
    cols = ['t', 'account', 'ip', 'fraud', 'residential', 'broadcast', 'country', 'region', 'city', 'asn', 'org',
            'latency', 'ok', 'qualified', 'error', 'location_name', 'timezone', 'distance_km', 'east_ready',
            'client_id', 'country_code', 'score_source', 'cf_challenge', 'proxycheck_risk', 'cold_ms', 'warm_ms', 'speed_mbps']
    rec = dict({'score_source': 'unknown', 'cf_challenge': 0}, **rec)
    with db() as c:
        c.execute(f'insert into probes({",".join(cols)}) values({",".join("?" * len(cols))})',
                  [rec.get(k) for k in cols])


def recent(account, n):
    with db() as c:
        return [dict(r) for r in c.execute('select * from probes where account=? order by id desc limit ?', (account, n))]


def current_samples(rs):
    if not rs:
        return []
    latest = rs[0]
    cid = latest.get('client_id')
    cutoff = iso(now() - timedelta(hours=2))
    samples = []
    for r in rs:
        if r.get('t') and r['t'] < cutoff:
            break
        if (r.get('client_id') or None) != (cid or None):
            break
        if not cid and r.get('location_name') != latest.get('location_name'):
            break
        samples.append(r)
    return samples


def live_samples(account, proxy):
    with db() as c:
        rows = c.execute('''select * from probes where account=? and t>=? order by id desc''',
                         (account, iso(now() - timedelta(hours=2))))
        rs = current_samples([dict(row) for row in rows])
        if rs and proxy and rs[0].get('client_id') and rs[0]['client_id'] != proxy.get('client_id'):
            return []
        current = next((r for r in rs if r['ok'] and r['ip']), None)
        if current and current['score_source'] == 'ippure_manual':
            verified = c.execute('select * from verified_ips where ip=?', (current['ip'],)).fetchone()
            if not verified or any(current[k] != verified[k] for k in ('fraud', 'residential', 'broadcast')):
                current.update(score_source='unknown', fraud=None, residential=None, broadcast=None,
                               qualified=0, east_ready=0, error='核验已变更，等待复测')
        return rs


def benchmark_stats(rows, key):
    values = sorted(r[key] for r in rows if r.get('ok') and type(r.get(key)) in (int, float)
                    and math.isfinite(r[key]) and r[key] > 0)
    if not values:
        return None, None
    n = len(values)
    return round((values[(n - 1) // 2] + values[n // 2]) / 2), values[math.ceil(.95 * n) - 1]


def ai_quality(latest, availability, same_ip, p50, p95):
    if not latest or not latest.get('ok') or not same_ip:
        return 0

    def scale(value, fast, slow):
        return 0 if value is None else max(0, min(1, (slow - value) / (slow - fast)))

    score = .30 * availability + .20 * same_ip
    score += 12 * scale(p50, 200, 650) + 18 * scale(p95, 300, 1200)
    if has_verified_score(latest):
        score += 12 * scale(latest['fraud'], 0, 30)
    score += 4 * scale(latest.get('distance_km'), 50, 5000)
    if not latest.get('cf_challenge'):
        score += 4
    return max(0, min(100, round(score)))


def stability_stats(rs):
    samples = current_samples(rs)
    ips = [r['ip'] for r in samples if r.get('ok') and r.get('ip')]
    n = len(samples)
    streak = 0
    for r in samples:
        if not r.get('qualified'):
            break
        streak += 1
    avail = round(100 * sum(bool(r.get('ok')) for r in samples) / n, 2) if n else None
    same = round(100 * ips.count(ips[0]) / len(ips), 2) if ips else None
    p50, p95 = benchmark_stats(samples, 'warm_ms')
    cold, _ = benchmark_stats(samples, 'cold_ms')
    return {
        'sample_count': n, 'streak_ok': streak,
        'availability_pct': avail, 'same_ip_pct': same,
        'qualified_pct': round(100 * sum(bool(r.get('qualified')) for r in samples) / n, 2) if n else None,
        'ip_changes': sum(a != b for a, b in zip(ips, ips[1:])),
        'warm_p50_ms': p50, 'warm_p95_ms': p95, 'cold_p50_ms': cold,
        'ai_score': ai_quality(samples[0] if n else None, avail, same, p50, p95),
    }


def judge(account, rs=None):
    if rs is None:
        rs = live_samples(account, proxies_mem.get(account))
    if not rs:
        return 'unknown', '未检测', 0
    last = rs[0]
    streak = 0
    for r in rs:
        if r['ok']:
            break
        streak += 1
    if not last['ok']:
        st = 'down' if streak >= DOWN_STREAK else 'bad'
        return st, (last['error'] or '不通') + (f'（连续 {streak} 次）' if streak > 1 else ''), streak
    cf = ' · CF 挑战' if last.get('cf_challenge') else ''
    if last.get('score_source') not in VERIFIED_SOURCES or not valid_score(last['fraud']):
        ref = '兜底参考，待 IPPure 复核' if last.get('score_source') == 'proxycheck' else '纯净度未知'
        return 'bad', (last['error'] or ref) + cf, 0
    kind = '广播' if last['broadcast'] else ('住宅' if last['residential'] else '机房')
    dist = f' · 距主力 {last["distance_km"]}km' if last.get('distance_km') is not None else ''
    manual = last['score_source'] == 'ippure_manual'
    if last['qualified']:
        tag = '美东达标 · ' if strict_east(last) else ''
        source = '浏览器核验' if manual else 'IPPure'
        return 'ok', f'{tag}{kind} · {source} {last["fraud"]}{dist}{cf}', 0
    slot = account_slot(account)
    why = ['CF 挑战'] if cf else []
    if last['broadcast'] or not last['residential']:
        why.append(kind + 'IP')
    lim = EAST_FRAUD_MAX if slot == 'east' else (10 if slot == 'ca' else FRAUD_MAX)
    if last['fraud'] > lim:
        why.append(f'纯净度 {last["fraud"]} > {lim}')
    if slot == 'east' and (manual or not cf) and not strict_east(last) and has_verified_score(last) and last['fraud'] <= lim:
        why.append(f'位置不在美东近邻（{last.get("region") or "?"}{dist}）')
    elif slot == 'ca' and last.get('region') != 'California':
        why.append(f'非加州（{last.get("region") or "?"}）')
    elif slot in SLOT_COUNTRY_MATCH and not matches_slot_region(slot, last):
        why.append(f'地区不符（当前 {last.get("country") or last.get("city") or "?"}，目标 {SLOT_LABEL[slot]}）')
    return 'bad', '未达标：' + ('，'.join(why) or '资料不完整'), 0


# ---------------------------------------------------------------------------
# Candidate discovery and redraw
# ---------------------------------------------------------------------------
_loc_cache = {}
_provider_choice = {}


def find_locs(query):
    hit = _loc_cache.get(query)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    d = api(None, 'POST', '/network/find-provider-locations', {'query': query, 'require_modern_provider': True})
    _loc_cache[query] = (time.time(), d.get('locations') or [])
    return _loc_cache[query][1]


def location_counts(exclude_account=None):
    counts = {}
    with lock:
        for acct, p in proxies_mem.items():
            if acct != exclude_account and p.get('location_name'):
                nm = p['location_name']
                counts[nm] = counts.get(nm, 0) + 1
    return counts


def provider_choice_for(loc):
    cid = loc.get('provider_client_id') or loc.get('client_id')
    if isinstance(cid, str) and cid.strip():
        return cid.strip()
    hit = _provider_choice.get(loc.get('location_id'))
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    return None


def find_providers2_check(city_id, location_type='city', speeds=None):
    if not city_id or location_type not in ('city', 'region', 'country'):
        return False
    try:
        result = api(None, 'POST', '/network/find-providers2', {
            'specs': [{'location_id': city_id}], 'count': 3, 'strict': True,
            'rank_mode': 'quality', 'require_modern_provider': True, 'ip_family': 'v4-capable',
        }, timeout=8)
        if not isinstance(result, dict) or result.get('error') or not isinstance(result.get('providers'), list):
            return None
        best, best_cid = None, None
        for provider in result['providers']:
            if not isinstance(provider, dict):
                continue
            loc = provider.get('location')
            cid = provider.get('client_id')
            if (not isinstance(cid, str) or not cid.strip() or provider.get('network_only')
                    or provider.get('match') or not isinstance(loc, dict)
                    or loc.get(location_type + '_location_id') != city_id):
                continue
            speed = provider.get('estimated_bytes_per_second')
            if (type(speed) not in (int, float) or not math.isfinite(speed)
                    or provider.get('has_estimated_bytes_per_second') is False):
                speed = 0
            speed = max(0, speed)
            if best is None or speed > best:
                best, best_cid = speed, cid.strip()
        if best is None:
            return False
        if best_cid:
            _provider_choice[city_id] = (time.time(), best_cid)
        if speeds is not None:
            speeds[city_id] = best
        return True
    except (OSError, RuntimeError, ValueError, TypeError, OverflowError):
        return None


def candidate_pool(target, exclude_account=None):
    with db() as c:
        bad = {r['location_id'] for r in c.execute('select location_id from badloc where t>?', (time.time() - 12 * 3600,))}
    loc_cnt = location_counts(exclude_account)
    seen, fresh, fallback, bands = set(), [], [], {}
    band = 0

    def push_group(locs, max_prov=5):
        nonlocal band
        band += 1
        grp_fresh, grp_fb = [], []
        for l in locs:
            if not l.get('location_id') or not l.get('name') or l['location_id'] in seen or l['location_id'] in bad:
                continue
            pc = l.get('provider_count') or 0
            if target in ('EAST', 'CA') and (pc != 1 or l.get('location_type') != 'city'):
                continue
            if pc <= 0 or pc > max_prov:
                continue
            seen.add(l['location_id'])
            bands[l['location_id']] = (band, pc != 1, pc > 2)
            cnt = loc_cnt.get(l['name'], 0)
            if cnt == 0:
                grp_fresh.append(l)
            elif cnt < MAX_PER_CITY:
                grp_fb.append((cnt, l))
        random.shuffle(grp_fresh)
        grp_fresh.sort(key=lambda l: ((l.get('provider_count') or 99) != 1, (l.get('provider_count') or 99) > 2))
        fresh.extend(grp_fresh)
        random.shuffle(grp_fb)
        grp_fb.sort(key=lambda x: x[0])
        fallback.extend(l for _, l in grp_fb)

    def cc_of(l):
        return str(l.get('country_code') or '').lower()

    if target == 'EAST':
        for tier in EAST_TIERS:
            tier_locs = []
            for s in tier:
                try:
                    tier_locs += [l for l in find_locs(s) if cc_of(l) == 'us'
                                  and l.get('location_type') == 'city' and l.get('region') == s]
                except Exception:
                    pass
            push_group(tier_locs, max_prov=5)
    elif target == 'CA':
        locs = [l for l in find_locs('California') if cc_of(l) == 'us'
                and l.get('region') == 'California' and l.get('location_type') == 'city']
        near = [l for l in locs if l['name'] in CA_BAY_NEAR]
        rest = [l for l in locs if l['name'] not in CA_BAY_NEAR]
        push_group(near, max_prov=6)
        push_group(rest, max_prov=6)
    elif target == 'US':
        locs = []
        for s in US_OTHER_STATES:
            try:
                locs += [l for l in find_locs(s) if cc_of(l) == 'us'
                         and l.get('location_type') == 'city' and l.get('region') == s]
            except Exception:
                pass
        push_group(locs, max_prov=5)
    elif target in COUNTRY_QUERY:
        qs, cc = COUNTRY_QUERY[target]
        raw = []
        for q in qs:
            try:
                raw += [l for l in find_locs(q) if cc_of(l) == cc]
            except Exception:
                pass
        cities_small = [l for l in raw if l.get('location_type') == 'city' and (l.get('provider_count') or 0) <= 5]
        cities_mid = [l for l in raw if l.get('location_type') == 'city' and 5 < (l.get('provider_count') or 0) <= 25]
        regs_ctry = [l for l in raw if l.get('location_type') in ('region', 'country') and (l.get('provider_count') or 0) <= 30]
        push_group(cities_small, max_prov=5)
        push_group(cities_mid, max_prov=25)
        push_group(regs_ctry, max_prov=30)
    else:
        return []
    pool = fresh + fallback
    if target not in ('EAST', 'CA', 'US') and target not in COUNTRY_QUERY:
        return pool
    checked, speeds = [], {}
    unused = {l['location_id'] for l in fresh}
    deadline = time.monotonic() + 45
    for i, loc in enumerate(pool):
        if time.monotonic() >= deadline:
            break
        result = find_providers2_check(loc['location_id'], loc['location_type'], speeds)
        if result is None:
            return checked + pool[i:]
        if result:
            checked.append(loc)
            if len(checked) >= REDRAW_MAX:
                break
    return sorted(checked, key=lambda l: (l['location_id'] not in unused, bands[l['location_id']],
                                          -speeds.get(l['location_id'], 0)))


def rate_limit_seconds(err):
    text = str(err)
    if not text.startswith('RATE_LIMIT:'):
        return None
    try:
        return max(1, min(300, int(float(text.split(':', 1)[1]))))
    except (ValueError, TypeError, IndexError):
        return 60


def rate_limit_remaining():
    with lock:
        return max(0, int(state.get('rate_limit_until', 0) - time.time()))


def note_rate_limit(seconds):
    with lock:
        state['rate_limit_until'] = max(state.get('rate_limit_until', 0), time.time() + seconds)


def create_proxy(account, loc):
    if not isinstance(loc, dict) or not loc.get('location_id'):
        raise RuntimeError('缺少地点信息')
    name = loc.get('name') or loc.get('location_name') or '未知地点'
    location_type = loc.get('location_type') or 'city'
    country_code = loc.get('country_code') or 'us'
    provider_cid = provider_choice_for(loc)
    connect = {'location_id': loc['location_id']}
    if provider_cid:
        connect['client_id'] = provider_cid
    loc_obj = {
        'connect_location_id': connect, 'name': name, 'location_type': location_type,
        'country_code': country_code, 'provider_count': loc.get('provider_count') or 0,
    }
    for k in ('city', 'region', 'country', 'city_location_id', 'region_location_id', 'country_location_id'):
        v = loc.get(k)
        if v:
            loc_obj[k] = v
    if location_type == 'city' and 'city_location_id' not in loc_obj:
        loc_obj['city_location_id'] = loc['location_id']
    body = {
        'description': f'HTTPS proxy · {name}', 'device_spec': 'resident proxy',
        'proxy_config': {'initial_device_state': {
            'location': loc_obj,
            'performance_profile': {
                'window_type': 'quality',
                'window_size': {
                    'window_size_min': 1, 'window_size_max': 1,
                    'window_size_hard_max': 1, 'keep_healthiest_count': 1,
                },
            },
        }},
    }
    r = api(account, 'POST', '/network/auth-client', body)
    if isinstance(r, dict) and r.get('error'):
        err = r.get('error')
        log('CREATE_PROXY_ERROR', account, name, str(err)[:200])
        if isinstance(err, dict) and err.get('client_limit_exceeded'):
            try:
                wait = int(float(err.get('retry_after_seconds') or 60))
            except (TypeError, ValueError):
                wait = 60
            wait = max(1, min(wait, 300))
            note_rate_limit(wait)
            raise RuntimeError(f'RATE_LIMIT:{wait}')
        raise RuntimeError(f'建代理失败：{str(err)[:160]}')
    meta = dict(loc)
    meta.update(name=name, location_type=location_type, country_code=country_code,
                provider_client_id=provider_cid)
    try:
        save_proxy_meta(account, meta)
    except Exception as e:
        log('SAVE_PROXY_META_FAIL', account, type(e).__name__)
    return provider_cid


def create_proxy_with_retry(account, loc, max_attempts=2, progress_cb=None):
    last = None
    for attempt in range(max(1, max_attempts)):
        try:
            return create_proxy(account, loc)
        except Exception as e:
            last = e
            wait = rate_limit_seconds(e)
            if wait is None or attempt + 1 >= max_attempts:
                raise
            wait = min(90, wait + 3)
            if progress_cb:
                progress_cb(f'创建限流，等待 {wait} 秒后重试…')
            time.sleep(wait)
    raise last


def remove_proxies(account, client_id=None):
    guard = account_lock(account)
    if not guard.acquire(blocking=False):
        raise RuntimeError('该账号正在操作')
    try:
        if protected(account):
            raise RuntimeError('永久保留或已钉住，禁止删除')
        expected = (proxies_mem.get(account) or {}).get('client_id')
        p = refresh_proxy(account)
        if p and client_id is None and expected and expected != p['client_id']:
            raise RuntimeError('托管实例已变化，请复测后再操作')
        if not p:
            return
        ids = p['all_client_ids']
        if client_id is None and len(ids) != 1:
            raise RuntimeError('账号有多个托管代理，必须明确指定 client_id')
        cid = client_id if client_id is not None else p['client_id']
        if not cid or cid not in ids:
            raise RuntimeError('指定客户端不属于该账号的托管代理')
        r = api(account, 'POST', '/network/remove-client', {'client_id': cid})
        if isinstance(r, dict) and r.get('error'):
            raise RuntimeError('托管代理删除请求失败')
        with lock:
            if p['client_id'] == cid:
                proxies_mem.pop(account, None)
            else:
                p['all_client_ids'] = [i for i in ids if i != cid]
    finally:
        guard.release()


def qualified_ips(slot, exclude=None):
    ips = set()
    for a in all_accounts():
        if a['account'] != DRAW_ACCOUNT and a['account'] not in proxies_mem:
            try:
                refresh_proxy(a['account'])
            except Exception:
                pass
    with lock:
        active = dict(proxies_mem)
        busy = set(state['redrawing'])
    for a in all_accounts():
        acct = a['account']
        p = active.get(acct)
        if not p or acct == DRAW_ACCOUNT or acct == exclude or acct in busy or a['slot'] != slot:
            continue
        rows = live_samples(acct, p)
        if not rows or not rows[0]['qualified'] or rows[0]['client_id'] != p.get('client_id'):
            continue
        if meets_slot(acct, rows[0]):
            ips.add(rows[0]['ip'])
    return ips


def ca_count(exclude=None):
    return len(qualified_ips('ca', exclude))


def east_count():
    return len(qualified_ips('east'))


def schedule_redraw(account, reason, target, slot=None):
    if target not in VALID_TARGETS:
        raise ValueError('未知目标地区')
    with idle_account(account):
        if protected(account):
            raise ValueError('永久保留或已钉住，禁止重抽')
        if slot is not None:
            set_account_slot(account, slot)
        with lock:
            state['redrawing'].add(account)
            state['progress'][account] = '等待重抽'
            state.setdefault('progress_started', {})[account] = time.time()
        try:
            threading.Thread(target=_reserved_redraw, args=(account, reason, target), daemon=True).start()
        except RuntimeError:
            _finish_redraw(account)
            raise


def _reserved_redraw(account, reason, target):
    with account_lock(account):
        _redraw(account, reason, target)


def _finish_redraw(account):
    with lock:
        state['redrawing'].discard(account)
        state['progress'].pop(account, None)
        state.setdefault('progress_started', {}).pop(account, None)


def redraw(account, reason='手动', target='auto'):
    if not isinstance(target, str) or target not in VALID_TARGETS:
        return False, '未知目标地区'
    try:
        with idle_account(account):
            if protected(account):
                return False, '永久保留或已钉住，禁止重抽'
            with lock:
                state['redrawing'].add(account)
                state.setdefault('progress_started', {})[account] = time.time()
            return _redraw(account, reason, target)
    except ValueError as e:
        return False, str(e)


def set_pool_progress(msg, account=None):
    with lock:
        state['pool_progress'] = msg
        if account:
            state['progress'][account] = msg


def resolve_location(name):
    if not isinstance(name, str) or not name.strip():
        return None
    try:
        for loc in find_locs(name.strip()):
            if isinstance(loc, dict) and loc.get('name') == name.strip() and loc.get('location_id'):
                return loc
    except Exception:
        pass
    return None


def proxy_meta_from_info(account, proxy):
    meta = get_proxy_meta(account)
    pname = proxy.get('location_name') if proxy else None
    if meta and meta.get('location_id') and meta.get('name') and (not pname or meta.get('name') == pname):
        return meta
    if proxy:
        built = {k: proxy.get(k) for k in (
            'location_id', 'location_type', 'country_code', 'provider_client_id') if proxy.get(k) is not None}
        if pname:
            built['name'] = pname
        if built.get('location_id') and built.get('name'):
            return built
        return None
    return meta if meta and meta.get('name') else None


def restore_proxy(account, old_meta, progress_cb=None, replace=True):
    if not isinstance(old_meta, dict):
        return False
    loc = dict(old_meta)
    if not loc.get('location_id'):
        resolved = resolve_location(loc.get('name') or loc.get('location_name'))
        if resolved:
            for k in ('location_id', 'location_type', 'country_code', 'name'):
                if resolved.get(k):
                    loc[k] = resolved[k]
    if not loc.get('location_id') or not (loc.get('name') or loc.get('location_name')):
        return False
    if replace and proxies_mem.get(account):
        try:
            remove_proxies(account)
            time.sleep(2)
        except Exception:
            pass
    try:
        create_proxy_with_retry(account, loc, max_attempts=3, progress_cb=progress_cb)
    except Exception as e:
        log('RESTORE_PROXY_FAIL', account, type(e).__name__)
        return False
    try:
        refresh_proxy(account)
    except Exception:
        pass
    return True


def _redraw(account, reason, target):
    def needs_review(sample):
        source = sample.get('score_source')
        return (source not in VERIFIED_SOURCES or not valid_score(sample.get('fraud'))
                or sample.get('residential') is None or sample.get('broadcast') is None
                or (source != 'ippure_manual' and sample.get('cf_challenge')))

    def progress(msg):
        with lock:
            state['progress'][account] = msg

    restored = False
    try:
        if protected(account):
            return False, '永久保留或已钉住，禁止重抽'
        progress(f'准备抽卡（{target}）…')
        old_proxy = proxies_mem.get(account)
        old_meta = proxy_meta_from_info(account, old_proxy)
        old_good = False
        if old_proxy:
            old_rows = live_samples(account, old_proxy)
            old_good = bool(old_rows and old_rows[0].get('qualified')
                            and old_rows[0].get('client_id') == old_proxy.get('client_id'))
        old_removed = False
        frm = (old_proxy or {}).get('location_name') or '?'
        slot = account_slot(account)
        if target == 'auto':
            if slot in SLOT_TARGET:
                targets = [SLOT_TARGET[slot]]
            else:
                targets = (['CA'] if ca_count(exclude=account) < MIN_CA else ['EAST', 'HK', 'TW', 'SG', 'JP', 'TR'])
        else:
            targets = [target]

        def restore_old(why=''):
            nonlocal restored
            if not old_meta:
                return False
            if not old_removed and proxies_mem.get(account):
                return False
            progress('正在恢复原节点…')
            ok = restore_proxy(account, old_meta, progress_cb=progress, replace=True)
            if ok:
                restored = True
                log('REDRAW_RESTORED', account, old_meta.get('name'), why)
            return ok

        attempts = 0
        try:
            for tcode in targets:
                pool = candidate_pool(tcode, exclude_account=account)
                for loc in pool:
                    if attempts >= REDRAW_MAX:
                        break
                    attempts += 1
                    progress(f'第 {attempts}/{REDRAW_MAX} 抽 · 切换 {loc["name"]} ({loc.get("region", "")})')
                    try:
                        if reason == '自动' and not setting('auto_redraw', True):
                            if old_removed:
                                restore_old('自动重抽已关闭')
                            return False, '自动重抽已关闭'
                        wait = rate_limit_remaining()
                        if wait > 0:
                            if old_removed:
                                restore_old('限流')
                            return False, f'创建限流中，保留当前节点（约 {wait} 秒后再试）'
                        if reason == FIRST_DRAW_REASON and attempts == 1:
                            if refresh_proxy(account):
                                note = '已检测到新的托管代理，保留并等待巡检'
                                add_redraw_log(account, frm, loc['name'], '待复核', note)
                                return False, note
                        else:
                            if proxies_mem.get(account):
                                remove_proxies(account)
                                old_removed = True
                                time.sleep(2)
                        create_proxy_with_retry(account, loc, max_attempts=2, progress_cb=progress)
                    except Exception as e:
                        wait = rate_limit_seconds(e)
                        if wait is not None:
                            add_redraw_log(account, frm, loc['name'], '限流',
                                           f'创建限流（{wait} 秒），已保留/恢复原节点')
                            if old_removed:
                                restore_old('限流')
                            return False, '创建限流，已保留/恢复原节点'
                        add_redraw_log(account, frm, loc['name'], '失败',
                                       f'托管代理操作失败（{type(e).__name__}），已停止本轮')
                        if old_removed:
                            restore_old('创建失败')
                        return False, '托管代理操作失败，已停止本轮'
                    progress(f'第 {attempts}/{REDRAW_MAX} 抽 · 实测 {loc["name"]}')
                    time.sleep(10)
                    rec = _probe_account(account, measure_speed=(account in (USE_ACCOUNT, DRAW_ACCOUNT)))
                    if not rec['qualified']:
                        time.sleep(5)
                        rec = _probe_account(account, measure_speed=(account in (USE_ACCOUNT, DRAW_ACCOUNT)))
                    dist = f' {rec["distance_km"]}km' if rec.get('distance_km') is not None else ''
                    kind = '广播' if rec.get('broadcast') else ('住宅' if rec.get('residential') else '机房')
                    note = (f'第 {attempts} 抽（{reason}/{tcode}）IP {rec.get("ip") or "-"} '
                            f'{kind} 纯净度 {rec.get("fraud")} {rec.get("city") or ""} {rec.get("region") or ""}{dist}').strip()

                    def check_acc(r):
                        if not has_verified_score(r):
                            return False
                        if tcode == 'EAST':
                            return strict_east(r)
                        if tcode == 'CA':
                            return r.get('region') == 'California' and r['fraud'] <= 10
                        return matches_slot_region(TARGET_TO_SLOT.get(tcode), r) and r['fraud'] <= FRAUD_MAX

                    if needs_review(rec):
                        add_redraw_log(account, frm, loc['name'], '待复核', '检测资料不足，暂留候选')
                        if old_good and old_removed:
                            restore_old('候选待复核')
                        return False, '候选待 IPPure 复核'
                    accepted = check_acc(rec)
                    if accepted:
                        time.sleep(10)
                        rec2 = _probe_account(account, measure_speed=(account in (USE_ACCOUNT, DRAW_ACCOUNT)))
                        if needs_review(rec2) or rec2.get('client_id') != rec.get('client_id'):
                            add_redraw_log(account, frm, loc['name'], '待复核', '复测资料不足或实例已变化，暂留候选')
                            if old_good and old_removed:
                                restore_old('复测待复核')
                            return False, '候选待 IPPure 复核'
                        same_ip = bool(rec.get('ip') and rec2.get('ip') == rec['ip']
                                       and rec2.get('client_id') == rec.get('client_id'))
                        if check_acc(rec2) and same_ip:
                            add_redraw_log(account, frm, loc['name'], '合格', note + ' · 10秒同IP稳锁')
                            return True, f'第 {attempts} 抽同IP稳锁：{loc["name"]}（IPPure {rec2.get("fraud")}）'
                        rec = rec2
                        why_fail = 'IP跳变' if not same_ip else '复测不达标'
                        note += f' · 10秒{why_fail}({rec2.get("ip")} f={rec2.get("fraud")})'
                    with db() as c:
                        c.execute('insert or replace into badloc values(?,?,?)', (loc['location_id'], time.time(), loc['name']))
                    add_redraw_log(account, frm, loc['name'], '不合格', note + (f' · {rec["error"]}' if rec.get('error') else ''))
                    frm = loc['name']
                    time.sleep(13)
                if attempts >= REDRAW_MAX:
                    break
        except Exception:
            if old_removed and (old_good or not proxies_mem.get(account)):
                restore_old('异常')
            raise
        if not attempts:
            note = '本轮未找到可用候选，可能供应不足或查询失败，请稍后重抽'
            add_redraw_log(account, frm, '/'.join(targets), '无候选', note)
            return False, note
        if old_removed and (old_good or not proxies_mem.get(account)):
            restore_old('本轮未达标')
        return False, f'本轮 {attempts} 抽均未达标'
    except Exception as e:
        add_redraw_log(account, '?', '?', '异常', type(e).__name__)
        return False, '重抽异常，已停止本轮'
    finally:
        _finish_redraw(account)
        if restored:
            threading.Thread(target=probe_account, args=(account,), daemon=True).start()


# ---------------------------------------------------------------------------
# Card pool
# ---------------------------------------------------------------------------
def pool_score(r):
    speed = r.get('speed_mbps') or 0
    latency = r.get('latency') or 999
    return round(speed - latency * 0.01, 3)


def pool_list(limit=POOL_TARGET):
    with db() as c:
        rows = [dict(r) for r in c.execute('select * from pool')]
    for r in rows:
        r['score'] = pool_score(r)
        r['provider_locked'] = bool(r.get('provider_client_id'))
    rows.sort(key=lambda r: (-r['score'], r.get('latency') or 999, -r['id']))
    if limit is None:
        return rows
    used = [r for r in rows if r.get('status') == '使用中']
    others = [r for r in rows if r.get('status') != '使用中']
    keep = used[:limit] + others[:max(0, limit - min(len(used), limit))]
    keep.sort(key=lambda r: (-r['score'], r.get('latency') or 999, -r['id']))
    return keep


def pool_state():
    with db() as c:
        rows = [dict(r) for r in c.execute('select id,status from pool')]
    used = next((r['id'] for r in rows if r.get('status') == '使用中'), None)
    with lock:
        pool_start = state.get('pool_started_at')
        act_start = state.get('activate_started_at')
        return {
            'harvesting': bool(state.get('harvesting')),
            'activating': bool(state.get('activating')),
            'progress': state.get('pool_progress', ''),
            'stop': bool(state.get('pool_stop')),
            'target': POOL_TARGET,
            'min_speed': POOL_MIN_SPEED,
            'refill_threshold': POOL_REFILL_THRESHOLD,
            'count': len(rows),
            'used': sum(1 for r in rows if r.get('status') == '使用中'),
            'active_id': used,
            'started_at': pool_start,
            'elapsed_s': int(max(0, time.time() - pool_start)) if pool_start else None,
            'activate_started_at': act_start,
            'activate_elapsed_s': int(max(0, time.time() - act_start)) if act_start else None,
        }


def trim_pool():
    keep = [r['id'] for r in pool_list()]
    with db() as c:
        if keep:
            c.execute(f"delete from pool where id not in ({','.join('?' * len(keep))}) and status!='使用中'", keep)
        else:
            c.execute("delete from pool where status!='使用中'")


def pool_card_ok(rec):
    return bool(rec and rec.get('ok') and has_verified_score(rec)
                and rec.get('residential') == 1 and rec.get('broadcast') == 0
                and valid_score(rec.get('fraud')) and rec['fraud'] <= FRAUD_MAX
                and rec.get('speed_mbps') is not None and rec['speed_mbps'] >= POOL_MIN_SPEED)


def begin_pool_activation():
    with lock:
        if state.get('activating'):
            return False
        state['activating'] = True
        state['activate_started_at'] = time.time()
        return True


def end_pool_activation():
    with lock:
        state['activating'] = False
        state['activate_started_at'] = None


def start_pool_harvest(account, attempts=30, target='US', pause=8):
    if account == USE_ACCOUNT or account not in keys() or protected(account):
        return False, '抽卡号未接入或不可用'
    if target not in VALID_TARGETS:
        target = 'US'
    try:
        attempts = max(1, min(int(attempts), 60))
    except (TypeError, ValueError):
        attempts = 30
    with lock:
        if state.get('harvesting') or account in state['redrawing']:
            return False, '抽卡任务正在进行中'
        state['harvesting'] = True
        state['pool_stop'] = False
        state['pool_started_at'] = time.time()
    try:
        threading.Thread(target=pool_harvest, args=(account, attempts, target, pause), daemon=True).start()
    except RuntimeError:
        with lock:
            state['harvesting'] = False
            state['pool_started_at'] = None
        return False, '无法启动抽卡线程'
    return True, '卡池抽卡已开始'


def pool_harvest(account, attempts=30, target='US', pause=8):
    kept = 0
    with lock:
        if not state.get('pool_started_at'):
            state['pool_started_at'] = time.time()
    try:
        if account == USE_ACCOUNT or account not in keys() or protected(account):
            set_pool_progress('抽卡号未接入或不可用', account)
            return
        with idle_account(account):
            with lock:
                state['redrawing'].add(account)
            try:
                pool = candidate_pool(target, exclude_account=account)
                if not pool:
                    set_pool_progress('本轮未找到可用候选，可能供应不足或查询失败', account)
                    return
                for i, loc in enumerate((pool * 20)[:attempts]):
                    with db() as c:
                        if c.execute('select count(*) from pool').fetchone()[0] >= POOL_TARGET:
                            set_pool_progress('卡池已满 10 张，停止抽卡', account)
                            break
                    if state.get('pool_stop'):
                        set_pool_progress('抽卡已暂停', account)
                        break
                    if protected(account):
                        set_pool_progress('抽卡号已锁定/钉住，停止抽卡', account)
                        break
                    set_pool_progress(f'卡池抽卡 {i + 1}/{attempts} · {loc["name"]}', account)
                    try:
                        if proxies_mem.get(account):
                            remove_proxies(account)
                            time.sleep(2)
                        used_provider = create_proxy_with_retry(
                            account, loc, max_attempts=2,
                            progress_cb=lambda msg, a=account: set_pool_progress(msg, a))
                    except Exception as e:
                        wait = rate_limit_seconds(e)
                        if wait is not None:
                            wait = min(90, wait + 3)
                            set_pool_progress(f'抽卡限流，等待 {wait} 秒…', account)
                            time.sleep(wait)
                        continue
                    time.sleep(4)
                    rec = _probe_account(account, measure_speed=True)
                    if rec.get('ok') and rec.get('speed_mbps') is None:
                        time.sleep(2)
                        rec = _probe_account(account, measure_speed=True)
                    if pool_card_ok(rec):
                        provider_cid = used_provider or provider_choice_for(loc)
                        with db() as c:
                            if rec.get('client_id'):
                                c.execute('delete from pool where (client_id=? or ip=? or location_id=?) and status!=?',
                                          (rec['client_id'], rec.get('ip'), loc['location_id'], '使用中'))
                            elif rec.get('ip'):
                                c.execute('delete from pool where (ip=? or location_id=?) and status!=?',
                                          (rec.get('ip'), loc['location_id'], '使用中'))
                            c.execute('''insert into pool(t,account,location_id,location_name,location_type,country_code,
                                ip,city,region,fraud,residential,latency,speed_mbps,status,client_id,provider_client_id)
                                values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                                (iso(now()), account, loc['location_id'], loc['name'], loc.get('location_type') or 'city',
                                 loc.get('country_code') or 'us', rec.get('ip'), rec.get('city'), rec.get('region'),
                                 rec.get('fraud'), rec.get('residential'), rec.get('latency'), rec.get('speed_mbps'),
                                 '待选', rec.get('client_id'), provider_cid))
                        kept += 1
                        trim_pool()
                    time.sleep(pause)
                set_pool_progress(f'卡池抽卡完成，入库 {kept} 条（主号未受影响）', account)
            finally:
                with lock:
                    state['redrawing'].discard(account)
    except Exception as e:
        set_pool_progress(f'卡池抽卡失败: {type(e).__name__}', account)
    finally:
        with lock:
            state['harvesting'] = False
            state['pool_started_at'] = None


def _pool_activate(account, pool_id):
    try:
        pool_id = int(pool_id)
    except (TypeError, ValueError):
        set_pool_progress('启用失败：卡片编号无效')
        return False
    with db() as c:
        r = c.execute('select * from pool where id=?', (pool_id,)).fetchone()
    if not r:
        set_pool_progress('启用失败：卡片不存在')
        return False
    if protected(account):
        set_pool_progress('主号已锁定/钉住，禁止切换')
        return False
    if account not in keys():
        set_pool_progress('主号未接入，无法启用')
        return False
    current = proxies_mem.get(account)
    if (r['status'] == '使用中' and current
            and (not r['location_name'] or current.get('location_name') == r['location_name'])):
        set_pool_progress(f"已是当前节点 {r['location_name']}")
        return True
    guard = account_lock(account)
    if not guard.acquire(blocking=False):
        set_pool_progress('该账号正在检测或重抽，稍后再试')
        return False
    restored = False
    try:
        if account in state['redrawing']:
            set_pool_progress('该账号正在重抽，稍后再试')
            return False
        with lock:
            state['redrawing'].add(account)
            state['progress'][account] = f"正在启用 {r['location_name']}…"
            state.setdefault('progress_started', {})[account] = time.time()
        old_proxy = proxies_mem.get(account)
        old_meta = proxy_meta_from_info(account, old_proxy)
        old_good = False
        if old_proxy:
            old_rows = live_samples(account, old_proxy)
            old_good = bool(old_rows and old_rows[0].get('qualified')
                            and old_rows[0].get('client_id') == old_proxy.get('client_id'))
        wait = rate_limit_remaining()
        if wait > 0:
            set_pool_progress(f'创建限流中，保留当前节点，约 {wait} 秒后再试', account)
            return False
        base = {'location_id': r['location_id'], 'name': r['location_name'],
                'location_type': r['location_type'] or 'city',
                'country_code': r['country_code'] or 'us'}
        try:
            provider_cid = r['provider_client_id']
        except (IndexError, KeyError):
            provider_cid = None
        attempts = []
        if provider_cid:
            attempts.append({**base, 'provider_client_id': provider_cid})
        attempts.append(base)
        last_err = ''
        old_removed = False
        for loc in attempts:
            label = '锁定提供者' if loc.get('provider_client_id') else '按城市兜底'
            set_pool_progress(f"正在启用 {r['location_name']}（{label}）…", account)
            try:
                if proxies_mem.get(account):
                    remove_proxies(account)
                    old_removed = True
                    time.sleep(2)
                create_proxy_with_retry(
                    account, loc, max_attempts=2,
                    progress_cb=lambda msg: set_pool_progress(msg, account))
            except Exception as e:
                last_err = str(e)[:160]
                log('POOL_ACTIVATE_FAIL', account, pool_id, last_err)
                if rate_limit_seconds(e) is not None:
                    break
                continue
            time.sleep(4)
            rec = _probe_account(account, measure_speed=True)
            if not rec.get('ok'):
                time.sleep(3)
                rec = _probe_account(account, measure_speed=True)
            if rec.get('ok'):
                with db() as c:
                    c.execute("update pool set status='待选' where status='使用中' and id!=?", (pool_id,))
                    c.execute('''update pool set status='使用中', speed_mbps=?, latency=?, ip=?, city=?,
                                 client_id=?, provider_client_id=? where id=?''',
                              (rec.get('speed_mbps'), rec.get('latency'), rec.get('ip'), rec.get('city'),
                               rec.get('client_id'), loc.get('provider_client_id'), pool_id))
                set_pool_progress(f"已启用 {r['location_name']} · {rec.get('speed_mbps')} Mbps · {rec.get('ip')}", account)
                return True
            last_err = rec.get('error') or '实测不通'
        if old_removed or not proxies_mem.get(account):
            if old_meta and (old_good or not proxies_mem.get(account)):
                set_pool_progress('启用失败，正在恢复原节点…', account)
                if restore_proxy(account, old_meta, progress_cb=lambda msg: set_pool_progress(msg, account), replace=True):
                    restored = True
                    set_pool_progress(f"启用 {r['location_name']} 失败，已恢复原节点：{last_err}", account)
                    return False
        if not proxies_mem.get(account):
            with db() as c:
                c.execute("update pool set status='待选' where status='使用中'")
        set_pool_progress(f"启用 {r['location_name']} 失败，卡片已保留：{last_err}", account)
        return False
    finally:
        with lock:
            state['redrawing'].discard(account)
            state['progress'].pop(account, None)
            state.setdefault('progress_started', {}).pop(account, None)
        guard.release()
        if restored:
            threading.Thread(target=probe_account, args=(account,), daemon=True).start()


def pool_activate(account, pool_id, _guarded=False):
    if _guarded:
        return _pool_activate(account, pool_id)
    if not begin_pool_activation():
        set_pool_progress('已有切换任务进行中，请稍候')
        return False
    try:
        return _pool_activate(account, pool_id)
    finally:
        end_pool_activation()


def pool_auto_rotate():
    try:
        if protected(USE_ACCOUNT) or USE_ACCOUNT not in keys():
            return
        with lock:
            if state.get('activating') or USE_ACCOUNT in state['redrawing']:
                return
        with db() as c:
            cur = c.execute("select * from pool where status='使用中'").fetchone()
            if not cur:
                return
            cutoff = iso(now() - timedelta(hours=2))
            last = c.execute('select ok,client_id from probes where account=? and t>=? order by id desc limit ?',
                             (USE_ACCOUNT, cutoff, DOWN_STREAK)).fetchall()
        p = proxies_mem.get(USE_ACCOUNT)
        if p and last and last[0]['client_id'] != p.get('client_id'):
            return
        if len(last) < DOWN_STREAK or any(r['ok'] for r in last):
            return
        ranked = [r for r in pool_list() if r['id'] != cur['id'] and r['status'] != '使用中']
        if not ranked:
            with db() as c:
                c.execute("update pool set status='待选' where id=?", (cur['id'],))
            set_pool_progress(f"当前节点 {cur['location_name']} 掉线，卡池无待选卡")
            return
        if not begin_pool_activation():
            return
        try:
            set_pool_progress(f"当前节点 {cur['location_name']} 掉线，自动轮替…")
            log('POOL_ROTATE', cur['location_name'], '->', ranked[0]['location_name'])
            for nxt in ranked[:3]:
                if pool_activate(USE_ACCOUNT, nxt['id'], _guarded=True):
                    return
                if '限流' in state.get('pool_progress', ''):
                    return
        finally:
            end_pool_activation()
    except Exception as e:
        log('POOL_ROTATE_ERROR', type(e).__name__)


# ---------------------------------------------------------------------------
# Background workers
# ---------------------------------------------------------------------------
def probe_all(only=None):
    if only:
        return probe_account(only)
    with lock:
        if state['probe_running']:
            return
        state['probe_running'] = True
        state['probe_started_at'] = time.time()
    try:
        accts = [a['account'] for a in all_accounts() if a['account'] != DRAW_ACCOUNT]
        with ThreadPoolExecutor(max_workers=12) as ex:
            jobs = [ex.submit(probe_account, a) for a in accts]
            for job in jobs:
                try:
                    job.result()
                except Exception as e:
                    log('probe failed', type(e).__name__)
        state['last_probe'] = now()
        check_node_cert()
        check_komari()
        check_servers_health()
    finally:
        with lock:
            state['probe_running'] = False
            state['probe_started_at'] = None


def auto_redraw_pass():
    for a in all_accounts():
        if not setting('auto_redraw', True):
            return
        acct = a['account']
        if acct == DRAW_ACCOUNT:
            continue
        if acct == USE_ACCOUNT:
            with db() as c:
                pool_active = bool(c.execute("select 1 from pool where status='使用中'").fetchone())
            with lock:
                activating = bool(state.get('activating'))
                has_proxy = bool(proxies_mem.get(USE_ACCOUNT))
            if activating or (pool_active and has_proxy):
                continue
        guard = account_lock(acct)
        if not guard.acquire(blocking=False):
            continue
        try:
            p = proxies_mem.get(acct)
            if protected(acct) or acct in state['redrawing']:
                continue
            if not p:
                if acct == USE_ACCOUNT:
                    redraw(acct, '自动', 'auto')
                continue
            rs = current_samples(recent(acct, max(DOWN_STREAK, BAD_STREAK)))
            if not rs or not rs[0]['client_id'] or rs[0]['client_id'] != p['client_id']:
                continue
            down = len(rs) >= DOWN_STREAK and all(
                not r['ok'] and r.get('client_id') and not r['cf_challenge'] for r in rs[:DOWN_STREAK])
            bad = len(rs) >= BAD_STREAK and all(
                r['ok'] and r['score_source'] == 'ippure' and valid_score(r['fraud'])
                and r['residential'] is not None and r['broadcast'] is not None
                and not r['qualified'] and not r['cf_challenge'] for r in rs[:BAD_STREAK])
            if down or bad:
                redraw(acct, '自动', 'auto')
        finally:
            guard.release()


def redraw_worker(stop=None):
    while True:
        redraw_due.wait()
        redraw_due.clear()
        if stop and stop.is_set():
            return
        try:
            auto_redraw_pass()
        except Exception as e:
            log('redraw worker error', type(e).__name__)


def scheduler():
    deadline = time.monotonic()
    while True:
        deadline += PROBE_INTERVAL
        state['next_probe'] = now() + timedelta(seconds=PROBE_INTERVAL)
        try:
            probe_all()
            pool_auto_rotate()
            try:
                with db() as c:
                    c.execute("delete from pool where status!='使用中' and t < ?", (iso(now() - timedelta(days=7)),))
                    c.execute("delete from badloc where t < ?", (time.time() - 12 * 3600,))
                    c.execute("delete from probes where t < ?", (iso(now() - timedelta(days=7)),))
                    c.execute("delete from ipcache where t < ?", (time.time() - IPCACHE_TTL,))
                    cnt = c.execute('select count(*) from pool').fetchone()[0]
                draw = DRAW_ACCOUNT if DRAW_ACCOUNT in keys() else None
                if (draw and cnt < POOL_REFILL_THRESHOLD and not state.get('pool_stop')
                        and not protected(draw)):
                    start_pool_harvest(draw, 30, 'US', 8)
            except Exception:
                pass
            redraw_due.set()
        except Exception as e:
            log('cycle error', type(e).__name__)
        remaining = deadline - time.monotonic()
        if remaining < 0:
            deadline = time.monotonic()
        else:
            time.sleep(remaining)


# ---------------------------------------------------------------------------
# State view
# ---------------------------------------------------------------------------
def event_log(full=False):
    with db() as c:
        sql = 'select * from redraw_log order by id desc' + ('' if full else ' limit 60')
        return [{'t': r['t'], 'account': r['account'], 'from': r['frm'], 'to': r['too'],
                 'result': r['result'], 'note': r['note']} for r in c.execute(sql)]


def build_state():
    shareable = shareable_slots()
    pinned = pinned_set()
    verified = {r['ip']: r for r in verified_ips()}
    nodes = []
    for a in all_accounts():
        acct = a['account']
        if acct == DRAW_ACCOUNT:
            continue
        slot = a.get('slot', 'general')
        with lock:
            p = proxies_mem.get(acct) or {}
            pending = acct in state['redrawing']
            prog = state['progress'].get(acct)
            redraw_start = state.get('progress_started', {}).get(acct)
        rs = live_samples(acct, p)
        st, reason, streak = judge(acct, rs)
        if not p or (rs and rs[0]['client_id'] != p.get('client_id')):
            st, reason = 'unknown', '等待当前代理实测' if p else '暂无托管代理'
        if pending:
            st = 'probing'
            reason = prog or '重抽中…'
        last = rs[0] if rs else None
        lastok = next((r for r in rs if r['ok']), None)
        stats = stability_stats(rs)
        if not last and st != 'probing':
            st, reason = 'unknown', '暂无本实例近期探测'
        exit_ = None
        if last:
            src = last if last['ok'] else (lastok or last)
            exit_ = {
                'ip': src.get('ip'), 'country': src.get('country'), 'region': src.get('region'),
                'city': src.get('city'), 'asn': src.get('asn'), 'org': src.get('org'),
                'score_source': src['score_source'], 'proxycheck_risk': src['proxycheck_risk'],
                'cf_challenge': bool(src['cf_challenge']),
                'fraudScore': src['fraud'] if src['score_source'] in VERIFIED_SOURCES else None,
                'verification': verified.get(src.get('ip')),
                'isResidential': bool(src['residential']) if src['residential'] is not None else None,
                'isBroadcast': bool(src['broadcast']) if src['broadcast'] is not None else None,
                'timezone': src.get('timezone'),
                'distance_km': src.get('distance_km'), 'east_ready': st == 'ok' and strict_east(last),
                'checked_at': src['t'], 'error': last.get('error'),
            }
        hist = [{'t': r['t'], 'ip': r['ip'], 'fraudScore': r['fraud'] if r['score_source'] in VERIFIED_SOURCES else None,
                 'cold_ms': r['cold_ms'], 'warm_ms': r['warm_ms'],
                 'isResidential': bool(r['residential']) if r['residential'] is not None else None,
                 'latency_ms': r['latency'], 'ok': bool(r['ok'])} for r in reversed(rs)]
        nodes.append({
            'account': acct, 'email': a.get('email', ''), 'slot': slot, 'slot_label': SLOT_LABEL.get(slot, slot),
            'locked': acct in LOCKED, 'pinned': acct in pinned,
            'shareable': acct in shareable,
            'location_name': p.get('location_name') or (last or {}).get('location_name'),
            'proxy_host': p.get('host'), 'port': p.get('port'),
            'status': st, 'qualified': st == 'ok', 'online': bool(last and last['ok'] and not pending),
            'east_ready': st == 'ok' and slot == 'east' and strict_east(last),
            'warm_ms': (last or {}).get('warm_ms'), 'cold_ms': (last or {}).get('cold_ms'), 'speed_mbps': (last or {}).get('speed_mbps'),
            'score_source': (last or {}).get('score_source', 'unknown'),
            'cf_challenge': bool((last or {}).get('cf_challenge')), 'has_proxy': bool(p),
            'stability_pct': stats['same_ip_pct'], **stats,
            'reason': reason, 'redraw_progress': prog,
            'redraw_started_at': redraw_start,
            'redraw_elapsed_s': int(max(0, time.time() - redraw_start)) if redraw_start else None,
            'latency_ms': (last or {}).get('latency'), 'fail_streak': streak, 'exit': exit_, 'history': hist,
        })
    logs = event_log()
    komari_url = (setting('komari_url', DEFAULT_KOMARI_URL) or DEFAULT_KOMARI_URL).strip()
    health = dict(state.get('server_health') or {})
    servers = [dict(s, **({'health': health[s['id']]} if s['id'] in health else {})) for s in get_servers()]
    infra = {
        'node_cert': state['node_cert'],
        'host': host_telemetry(),
        'komari': {
            'url': komari_url, 'online': state['komari']['online'],
            'latency_ms': state['komari']['latency_ms'], 'checked_at': state['komari']['checked_at'],
            'note': '可选：填写你自己的 Komari 监控面板地址',
        },
        'servers': servers,
    }
    return {
        'generated_at': iso(now()),
        'probe_running': state['probe_running'],
        'last_probe_at': iso(state['last_probe']),
        'next_probe_at': iso(state['next_probe']),
        'rules': {
            'fraud_max': FRAUD_MAX, 'east_fraud_max': EAST_FRAUD_MAX, 'east_max_km': EAST_MAX_KM,
            'require_residential': True, 'min_california': MIN_CA, 'min_east': 3,
            'redraw_max_per_round': REDRAW_MAX, 'auto_redraw': setting('auto_redraw', True),
            'probe_interval_s': PROBE_INTERVAL, 'block_udp': setting('block_udp', True),
            'use_header_auth': setting('use_header_auth', False),
            'custom_rules': get_custom_rules(),
        },
        'california_count': len({n['exit']['ip'] for n in nodes if n['qualified'] and n['slot'] == 'ca'
                                 and n['exit'] and n['exit']['region'] == 'California'}),
        'east_count': len({n['exit']['ip'] for n in nodes if n['qualified'] and n['east_ready']}),
        'reference': REFERENCE,
        'skipped': SKIPPED,
        'nodes': nodes, 'pool_progress': state.get('pool_progress', ''),
        'harvesting': bool(state.get('harvesting')), 'activating': bool(state.get('activating')),
        'pool_started_at': state.get('pool_started_at'),
        'pool_elapsed_s': int(max(0, time.time() - state['pool_started_at'])) if state.get('pool_started_at') else None,
        'activate_started_at': state.get('activate_started_at'),
        'activate_elapsed_s': int(max(0, time.time() - state['activate_started_at'])) if state.get('activate_started_at') else None,
        'probe_started_at': state.get('probe_started_at'),
        'probe_elapsed_s': int(max(0, time.time() - state['probe_started_at'])) if state.get('probe_started_at') else None,
        'pool_state': pool_state(),
        'use_account': USE_ACCOUNT, 'draw_account': DRAW_ACCOUNT,
        'redraw_log': logs,
        'infra': infra,
        'relay': {
            'configured': bool(load_relays()),
            'nodes': [{'name': r['name'], 'type': r['type'], 'server': r['server'], 'port': r['port']} for r in load_relays()],
        },
    }


# ---------------------------------------------------------------------------
# Subscription generation
# ---------------------------------------------------------------------------
REGION_GROUPS = {'hk': '香港 HK', 'tw': '台湾 TW', 'sg': '新加坡 SG',
                 'jp': '日本 JP', 'tr': '土耳其 TR', 'fr': '法国 FR', 'au': '澳洲 AU',
                 'gb': '英国 GB', 'nl': '荷兰 NL'}
SLOT_SHORT = {'east': '美东', 'ca': '加州', 'hk': '香港', 'tw': '台湾',
              'sg': '新加坡', 'jp': '日本', 'tr': '土耳其',
              'fr': '法国', 'au': '澳洲', 'gb': '英国', 'nl': '荷兰', 'general': '家宽'}
DOMESTIC_DIRECT_PROCESSES = (
    'douyin.exe', 'douyin_tray.exe', 'Douyin.exe', 'WeChat.exe', 'Weixin.exe', 'QQ.exe',
    'baidunetdisk.exe', 'Thunder.exe', 'CloudMusic.exe', 'QQMusic.exe', 'DingTalk.exe', 'Feishu.exe',
)
DOMESTIC_DIRECT_DOMAINS = (
    'cn',
    'douyin.com', 'douyincdn.com', 'douyinpic.com', 'douyinvod.com', 'douyinstatic.com',
    'bytedance.com', 'byteimg.com', 'bytetos.com', 'bytegoofy.com', 'ibytedtos.com',
    'snssdk.com', 'pstatp.com', 'zjcdn.com', 'toutiao.com', 'amemv.com', 'ixigua.com',
    'qq.com', 'weixin.qq.com', 'qpic.cn', 'gtimg.cn', 'myqcloud.com',
    'bilibili.com', 'bilivideo.com', 'hdslb.com', 'biliapi.net',
    'taobao.com', 'alicdn.com', 'alipay.com', 'jd.com', 'baidu.com', 'bdstatic.com', 'baidupcs.com',
    '163.com', '126.net', 'kugou.com', 'iqiyi.com', 'youku.com', 'mgtv.com',
    'xiaohongshu.com', 'xhscdn.com', 'weibo.com', 'sinaimg.cn', 'zhihu.com', 'zhimg.com',
    'pinduoduo.com', 'yangkeduo.com', 'meituan.com', 'dianping.com', 'amap.com', 'autonavi.com',
    'aliyundrive.com', 'alipan.com', 'xunlei.com', 'mihoyo.com', 'steamcontent.com', 'steamserver.net',
    'dingtalk.com', 'miui.com', 'xiaomi.com', 'hicloud.com', 'heytapdownload.com',
    'windowsupdate.com', 'msftconnecttest.com', 'msftncsi.com', 'cdn-apple.com', 'mzstatic.com',
)
AI_DOMAINS = {
    'AI': ('chatgpt.com', 'openai.com', 'oaistatic.com', 'oaiusercontent.com', 'sora.com',
           'gemini.google.com', 'aistudio.google.com', 'generativelanguage.googleapis.com',
           'googleapis.com', 'accounts.google.com', 'labs.google',
           'claude.ai', 'anthropic.com', 'perplexity.ai', 'x.ai', 'grok.com', 'poe.com',
           'copilot.microsoft.com', 'githubcopilot.com', 'chat.deepseek.com', 'deepseek.com',
           'huggingface.co', 'hf.co', 'mistral.ai', 'cohere.com', 'character.ai',
           'midjourney.com', 'runwayml.com', 'cursor.sh', 'cursor.com'),
}
CUSTOM_RULE_TARGETS = ('AI', '美东', 'DIRECT')
_DOMAIN_RE = re.compile(r'^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$')


def normalize_domain(raw):
    if not isinstance(raw, str):
        raise ValueError('域名格式无效')
    s = raw.strip().lower()
    s = re.sub(r'^https?://', '', s)
    s = s.split('/', 1)[0].split('?', 1)[0].split(':', 1)[0]
    s = s.lstrip('*.').rstrip('.')
    if not s or len(s) > 253 or not _DOMAIN_RE.fullmatch(s):
        raise ValueError('域名格式无效，请输入例如 example.com')
    return s


def get_custom_rules():
    raw = setting('custom_rules', [])
    if not isinstance(raw, list):
        return []
    out, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        t = item.get('target')
        if t not in CUSTOM_RULE_TARGETS:
            continue
        try:
            d = normalize_domain(item.get('domain'))
        except ValueError:
            continue
        if d in seen:
            continue
        seen.add(d)
        out.append({'domain': d, 'target': t})
    return out[:100]


def ur_node(name, p, west=False, header_auth=None):
    if header_auth is None:
        header_auth = setting('use_header_auth', False)
    node = {'name': name, 'type': 'http', 'server': p['server'], 'port': int(p['port']),
            'tls': True, 'udp': False, 'skip-cert-verify': False}
    token = p.get('auth_token')
    if header_auth and p.get('host') and token:
        node['server'] = p['host']
        node['headers'] = {'Proxy-Authorization': 'Bearer ' + token}
    if west:
        node['dialer-proxy'] = '前置中转'
    return node


def group(name, members, kind='select'):
    g = {'name': name, 'type': kind, 'proxies': members or ['REJECT']}
    if kind != 'select':
        g.update({'url': 'https://www.gstatic.com/generate_204', 'interval': 600,
                  'timeout': 5000, 'lazy': True, 'expected-status': 204})
        if kind == 'url-test':
            g['tolerance'] = 100
    return g


def unique_direct(items):
    seen, names = set(), []
    for x in items:
        if x['ip'] and x['ip'] not in seen:
            seen.add(x['ip'])
            names.append(x['names'][0])
    return names


def unique_variants(items):
    seen, names = set(), []
    for x in items:
        if x['ip'] and x['ip'] in seen:
            continue
        if x['ip']:
            seen.add(x['ip'])
        names.extend(reversed(x['names']))
    return names


def variants(items):
    return [name for x in items for name in x['names']]


def node_base_name(acct, slot, last, lastok, locked=False, offline=False, anonymous_idx=None):
    src = last if (last and last.get('ok')) else (lastok or last or {})
    reg = SLOT_SHORT.get(slot, '家宽')
    if slot == 'east':
        abbr = REGION_ABBR.get(src.get('region') or '', '')
        if abbr:
            reg += abbr
    pure_src = last if has_verified_score(last) else (lastok if has_verified_score(lastok) else None)
    pure = f'{int(round(pure_src["fraud"]))}分' if pure_src else '待验'
    if anonymous_idx is not None:
        tag = f' #{anonymous_idx}' if anonymous_idx > 0 else ''
        return f'{reg}·{pure}{tag}' + (' [离线]' if offline else '')
    prefix = '★ ' if locked else ''
    return f'{prefix}{reg}·{pure} {acct}' + (' [离线]' if offline else '')


def owner_profile():
    relays = load_relays()
    pinned, nodes, items = pinned_set(), [], []
    header_auth = setting('use_header_auth', False)
    for a in all_accounts():
        if a['account'] != DRAW_ACCOUNT and a['account'] not in proxies_mem:
            try:
                refresh_proxy(a['account'])
            except Exception:
                pass
    with lock:
        active = dict(proxies_mem)
        busy = set(state['redrawing'])
    for a in all_accounts():
        acct, slot = a['account'], a['slot']
        if acct == DRAW_ACCOUNT:
            continue
        p = active.get(acct)
        if not p or acct in busy:
            continue
        rs = live_samples(acct, p)
        last = rs[0] if rs and rs[0]['client_id'] == p.get('client_id') else {}
        lastok = next((r for r in rs if r.get('ok')), None)
        stats = stability_stats(rs)
        offline = stats['availability_pct'] == 0 or (
            len(rs) >= DOWN_STREAK and all(not r['ok'] for r in rs[:DOWN_STREAK]))
        qualified = bool(not offline and last.get('qualified') and has_verified_score(last))
        east = slot == 'east' and qualified and strict_east(last)
        latency = stats['warm_p95_ms'] or stats['warm_p50_ms'] or last.get('latency') or 99999
        base = node_base_name(acct, slot, last, lastok, locked=acct in LOCKED, offline=offline)
        names = [base + '-D']
        nodes.append(ur_node(names[0], p, header_auth=header_auth))
        if relays and slot in ('east', 'ca', 'tw'):
            names.append(base + '-W')
            nodes.append(ur_node(names[-1], p, west=True, header_auth=header_auth))
        items.append(dict(names=names, slot=slot, ip=last.get('ip'), qualified=qualified,
                          east=east, offline=offline, online=bool(last.get('ok')),
                          retained=acct in LOCKED or acct in pinned, locked=acct in LOCKED,
                          ca=slot == 'ca' and qualified and last.get('region') == 'California'
                             and last['fraud'] <= 10,
                          changes=stats['ip_changes'],
                          fraud=last.get('fraud') if qualified else 101,
                          dist=last.get('distance_km') if last.get('distance_km') is not None else 99999,
                          latency=latency))

    def speed_rank(x):
        return x['latency'], x['changes'], x['fraud'], x['names'][0]

    east = sorted((x for x in items if x['slot'] == 'east' and (x['east'] or x['retained'])),
                  key=lambda x: (x['offline'], not x['online'], not x['locked'], not x['east'],
                                 x['changes'], x['dist'], x['fraud']))
    eligible = [x for x in east if not x['offline']]
    manual = variants(eligible)
    manual += ['美东自动热备', 'REJECT'] if eligible else ['REJECT', '美东自动热备']
    manual += variants(x for x in east if x['offline'])
    ca = sorted((x for x in items if x['ca']), key=speed_rank)
    tw = sorted((x for x in items if x['slot'] == 'tw' and x['qualified']), key=speed_rank)
    general = sorted((x for x in items if x['qualified']), key=speed_rank)
    general_fast = [x for x in general if x['latency'] <= 1200] or general
    general_non_hk = [x for x in general_fast if x['slot'] != 'hk'] or general_fast
    ai_nodes = variants(ca) + variants(tw)
    ai = (['AI自动选'] + ai_nodes) if ai_nodes else ['AI自动选']
    groups = [
        group('美东', manual),
        group('美东自动热备', unique_variants(x for x in east if x['east']), 'fallback'),
        group('AI', ai + ['REJECT']),
        group('AI自动选', unique_variants(ca + tw), 'url-test'),
        group('家宽', ['家宽自动'] + variants(items) + ['REJECT']),
        group('家宽自动', unique_variants(general_non_hk), 'url-test'),
    ]
    if relays:
        used = {x['name'] for x in nodes + groups} | {'前置中转', 'DIRECT', 'REJECT', 'GLOBAL', 'PASS'}
        names = []
        for relay in relays:
            name = relay['name']
            while name in used:
                name = '中转-' + name
            used.add(name)
            names.append(name)
            nodes.append(dict(relay, name=name))
        groups.append(group('前置中转', names + ['DIRECT']))
    return nodes, groups


def validate_profile(nodes, groups, rules, dns):
    names = {p['name'] for p in nodes + groups} | {'DIRECT', 'REJECT'}
    if len(names) != len(nodes) + len(groups) + 2:
        raise ValueError('订阅节点与策略组名称重复')
    group_names = {g['name'] for g in groups}
    if any(not g['proxies'] or not set(g['proxies']) <= names for g in groups):
        raise ValueError('策略组包含无效节点')
    if any(p['dialer-proxy'] not in group_names for p in nodes if 'dialer-proxy' in p):
        raise ValueError('无效前置中转')
    if any(ns.rpartition('#')[2] not in group_names for ns in dns['nameserver']):
        raise ValueError('DNS 策略组缺失')
    if any(r.removesuffix(',no-resolve').rsplit(',', 1)[-1] not in names for r in rules):
        raise ValueError('分流目标缺失')


def shareable_slots():
    with lock:
        accounts = all_accounts()
        private = LOCKED | {DRAW_ACCOUNT} | {a['account'] for a in accounts if a['slot'] == 'east'}
        blocked = [proxies_mem[a] for a in private if a in proxies_mem]
        clients = {p['client_id'] for p in blocked if p.get('client_id')}
        urls = {p['url'] for p in blocked if p.get('url')}
        tokens = {p['auth_token'] for p in blocked if p.get('auth_token')}
        result = {}
        for a in accounts:
            key = a['account']
            p = proxies_mem.get(key, {})
            if (key in private or a.get('slot') not in SLOT_SHORT or p.get('client_id') in clients
                    or p.get('url') in urls or p.get('auth_token') in tokens):
                continue
            result[key] = a['slot']
        return result


def friend_profile(shared_accounts, numbering=None):
    header_auth = setting('use_header_auth', False)
    with lock:
        slots = shareable_slots()
        shared_accounts = list(dict.fromkeys(a for a in shared_accounts if a in slots))
        active = {a: proxies_mem[a] for a in shared_accounts
                  if proxies_mem.get(a) and a not in state['redrawing']}
    if not active:
        raise LookupError('分享节点暂不可用')
    nodes, names, used = [], [], set()
    multi = len(active) > 1
    for idx, acct in enumerate(shared_accounts, 1):
        p = active.get(acct)
        if not p or not p.get('server') or not p.get('port'):
            continue
        rs = live_samples(acct, p)
        if numbering is not None and len(rs) >= DOWN_STREAK and all(not r['ok'] for r in rs[:DOWN_STREAK]):
            continue
        last = rs[0] if rs and rs[0]['client_id'] == p.get('client_id') else {}
        lastok = next((r for r in rs if r.get('ok')), None)
        base = node_base_name(acct, slots.get(acct, 'general'), last, lastok,
                              anonymous_idx=numbering[acct] if numbering else (idx if multi else 0))
        name = base + '-D'
        n = 2
        while name in used:
            name = f'{base} ({n})-D'
            n += 1
        used.add(name)
        nodes.append(ur_node(name, p, west=False, header_auth=header_auth))
        names.append(name)
    if not names:
        raise LookupError('没有可用的授权代理')
    if len(names) == 1:
        groups = [group('AI', [names[0], 'REJECT'])]
    else:
        groups = [
            group('AI', ['自动选最快'] + names + ['REJECT']),
            group('自动选最快', names, 'url-test'),
        ]
    return nodes, groups


def _direct_hosts():
    hosts = set()
    candidates = [PUBLIC_BASE, f'https://{CERT_DOMAIN}' if CERT_DOMAIN else '', DEFAULT_KOMARI_URL]
    try:
        candidates.append(setting('komari_url', DEFAULT_KOMARI_URL) or '')
    except Exception:
        pass
    for raw in candidates:
        try:
            host = (urllib.parse.urlsplit(raw).hostname or '').strip().lower()
        except Exception:
            host = ''
        if not host or host in ('localhost',):
            continue
        try:
            ipaddress.ip_address(host)
            continue
        except ValueError:
            pass
        if '.' in host and re.fullmatch(r'[a-z0-9.-]+', host):
            hosts.add(host)
    return sorted(hosts)


def clash_yaml(friend_account=None, *, block_udp=None, numbering=None):
    friend = friend_account is not None
    default = 'AI' if friend else '家宽'
    if friend:
        shared = [friend_account] if isinstance(friend_account, str) else list(friend_account)
        if not shared:
            raise LookupError('分享节点暂不可用')
        nodes, groups = friend_profile(shared, numbering)
    else:
        nodes, groups = owner_profile()
    general = {
        'mixed-port': 7897, 'allow-lan': False, 'mode': 'rule', 'log-level': 'info', 'ipv6': False,
        'unified-delay': True, 'tcp-concurrent': True,
        'profile': {'store-selected': True, 'store-fake-ip': True},
        'profile-update-interval': 1,
        'keep-alive-idle': 30, 'keep-alive-interval': 15, 'disable-keep-alive': False,
    }
    dns = {
        'enable': True, 'ipv6': False, 'enhanced-mode': 'fake-ip', 'fake-ip-range': '198.18.0.1/16',
        'fake-ip-filter': [
            '*.lan', '*.local', 'localhost', 'time.*.com', 'ntp.*.com', '+.pool.ntp.org',
            '+.msftncsi.com', '+.msftconnecttest.com',
            'localhost.ptlogin2.qq.com', '+.weixin.qq.com',
        ],
        'default-nameserver': ['223.5.5.5', '119.29.29.29'],
        'proxy-server-nameserver': ['https://dns.alidns.com/dns-query'],
        'nameserver-policy': {
            'geosite:cn,private': ['223.5.5.5', '119.29.29.29'],
            '+.cn': ['223.5.5.5', '119.29.29.29'],
        },
        'nameserver': [f'https://{ip}/dns-query#{default}' for ip in ('1.1.1.1', '8.8.8.8')],
    }
    rules = ['GEOSITE,private,DIRECT']
    rules.extend(f'PROCESS-NAME,{proc},DIRECT' for proc in DOMESTIC_DIRECT_PROCESSES)
    if not friend:
        for cr in get_custom_rules():
            rules.append(f'DOMAIN-SUFFIX,{cr["domain"]},{cr["target"]}')
    rules.extend(f'DOMAIN-SUFFIX,{dom},DIRECT' for dom in DOMESTIC_DIRECT_DOMAINS)
    # Keep the console / monitoring host direct so a copied subscription works without manual rules.
    rules.extend(f'DOMAIN-SUFFIX,{host},DIRECT' for host in _direct_hosts())
    if block_udp is None:
        block_udp = setting('block_udp', True)
    if block_udp:
        rules.extend(f'AND,((NETWORK,UDP),(DST-PORT,{port})),REJECT' for port in (3478, 19302, 443))
    for target, domains in AI_DOMAINS.items():
        for domain in domains:
            rules.append(f'DOMAIN-SUFFIX,{domain},{"AI" if friend else target}')
    rules.extend(['GEOSITE,cn,DIRECT', 'GEOIP,CN,DIRECT,no-resolve', 'MATCH,' + default])
    validate_profile(nodes, groups, rules, dns)

    def value(v):
        return json.dumps(v, ensure_ascii=False, allow_nan=False).replace('\u0085', '\\u0085').replace(
            '\u2028', '\\u2028').replace('\u2029', '\\u2029')

    lines = ['# URpool · 私有订阅，请勿公开']
    lines += [f'{k}: {value(v)}' for k, v in general.items()]
    lines += ['dns:'] + [f'  {k}: {value(v)}' for k, v in dns.items()]
    for key, entries in [('proxies', nodes), ('proxy-groups', groups)]:
        lines.append(key + (':' if entries else ': []'))
        lines += ['  - ' + value(entry) for entry in entries]
    lines += ['rules:'] + ['  - ' + r for r in rules]
    return '\n'.join(lines) + '\n'


# ---------------------------------------------------------------------------
# Tokens, sessions and friend portal
# ---------------------------------------------------------------------------
_token_lock = threading.RLock()


def _token(name, rotate=False):
    path = os.path.join(BASE, name)
    with _token_lock:
        if not rotate and os.path.exists(path):
            if os.name == 'posix' and os.stat(path).st_mode & 0o777 != 0o600:
                os.chmod(path, 0o600)
            with open(path, encoding='ascii') as f:
                token = f.read().strip()
            if token:
                return token
        token = pysecrets.token_urlsafe(32)
        fd, tmp = tempfile.mkstemp(dir=BASE, prefix=name + '.')
        try:
            with os.fdopen(fd, 'w', encoding='ascii') as f:
                f.write(token)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        return token


def web_token():
    return _token('web_token')


def sub_token():
    return _token('sub_token')


def friend_token():
    return _token('friend_token')


def friend_accounts_list():
    raw = setting('friend_accounts')
    if not isinstance(raw, list):
        raw = [setting('friend_account')]
    allowed = shareable_slots()
    return list(dict.fromkeys(a for a in raw if isinstance(a, str) and a in allowed))


def friend_info(base=None):
    with _token_lock:
        accts = friend_accounts_list()
        url = f'{base or PUBLIC_BASE}/f/{friend_token()}/sub.yaml' if accts else None
        return {'accounts': accts, 'account': accts[0] if accts else None,
                'url': url, 'friend_url': url}


def update_friend(body, known, base=None):
    with _token_lock:
        previous = friend_accounts_list()
        revoke, reset = body.get('revoke') is True, body.get('reset') is True
        if revoke:
            selected = []
        elif reset and 'accounts' not in body and 'account' not in body:
            if not previous:
                raise ValueError('当前没有可重置的朋友订阅')
            selected = list(previous)
        else:
            if 'accounts' in body:
                raw = body.get('accounts')
                if not isinstance(raw, list) or not raw:
                    raise ValueError('请至少选择一个已接入账号')
                selected = []
                for a in raw:
                    if not isinstance(a, str) or a not in known:
                        raise ValueError('包含未知账号')
                    if a in LOCKED or account_slot(a) == 'east':
                        raise ValueError('美东节点仅限本人使用，禁止分享')
                    if a not in selected:
                        selected.append(a)
            else:
                account = body.get('account', previous[0] if previous else None)
                if not isinstance(account, str) or account not in known:
                    raise ValueError('请先选择已接入账号')
                if account in LOCKED or account_slot(account) == 'east':
                    raise ValueError('美东节点仅限本人使用，禁止分享')
                selected = [account]
            if not reset:
                avail = [a for a in selected if a in proxies_mem and a not in state['redrawing']]
                if len(avail) != len(selected):
                    raise ValueError('所选账号中有暂不可分配的代理')
        if not set(selected) <= set(shareable_slots()):
            raise ValueError('包含不可分享的节点')
        if revoke or reset or selected != previous:
            _token('friend_token', rotate=True)
        set_setting('friend_accounts', selected)
        set_setting('friend_account', selected[0] if selected else None)
        return {'ok': True, **friend_info(base)}


SESSION_TTL = 30 * 86400
SESSION_COOKIE = 'urnode_sess'
_login_lock = threading.Lock()
_login_attempts = {}
_hash_slots = threading.BoundedSemaphore(2)
_identity_lock = threading.RLock()


def password_hash(password, salt=None):
    if not isinstance(password, str) or not password.strip() or len(password) > 256:
        raise ValueError('请输入有效口令，最长 256 个字符')
    salt = salt or pysecrets.token_bytes(16)
    with _hash_slots:
        digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=2, maxmem=67108864)
    return 'scrypt$' + salt.hex() + '$' + digest.hex()


def matches_password(password, saved):
    try:
        if not saved:
            password_hash(password, bytes(16))
            return False
        return hmac.compare_digest(password_hash(password, bytes.fromhex(saved.split('$')[1])), saved)
    except (IndexError, ValueError, TypeError):
        return False


def signed_id(purpose, value):
    return hmac.new(web_token().encode(), (purpose + ':' + value).encode(), 'sha256').hexdigest()


def new_session(friend_id=None):
    sid = pysecrets.token_urlsafe(32)
    timestamp = int(time.time())
    with db() as c:
        c.execute('delete from sessions where expires<=?', (timestamp,))
        c.execute('insert into sessions values(?,?,?)',
                  (hashlib.sha256(sid.encode()).hexdigest(), friend_id, timestamp + SESSION_TTL))
    return sid + '.' + signed_id('session', sid)


def session_identity(headers):
    try:
        cookie = SimpleCookie(headers.get('Cookie', ''))
        raw = cookie[SESSION_COOKIE].value
    except (CookieError, KeyError):
        return None
    if not re.fullmatch(r'[\w-]{43}\.[0-9a-f]{64}', raw, flags=re.ASCII):
        return None
    sid, signature = raw.split('.')
    if not hmac.compare_digest(signature, signed_id('session', sid)):
        return None
    digest = hashlib.sha256(sid.encode()).hexdigest()
    with db() as c:
        row = c.execute('''select s.friend_id,f.username,f.display_name from sessions s
            left join friends f on f.id=s.friend_id
            where s.digest=? and s.expires>? and (s.friend_id is null or f.enabled=1)''',
                        (digest, int(time.time()))).fetchone()
    if row is None:
        return None
    admin = row['friend_id'] is None
    return dict(role='admin' if admin else 'friend', friend_id=row['friend_id'], digest=digest,
                username='admin' if admin else row['username'],
                display_name='管理员' if admin else row['display_name'] or row['username'])


def reserve_login(ip):
    now_s = time.monotonic()
    with _login_lock:
        if len(_login_attempts) > 2048:
            for key, attempts in list(_login_attempts.items()):
                if attempts[-1] <= now_s - 300:
                    del _login_attempts[key]
            if len(_login_attempts) > 4096 and ip not in _login_attempts:
                return None
        recent_attempts = [t for t in _login_attempts.get(ip, []) if t > now_s - 300]
        if len(recent_attempts) >= 6:
            return None
        _login_attempts[ip] = recent_attempts + [now_s]
        return now_s


def authenticate(body):
    username, password = body.get('username', ''), body.get('password', '')
    if (not isinstance(username, str) or not isinstance(password, str)
            or not 1 <= len(password) <= 256 or len(username) > 64):
        return None
    username = username.strip().lower()
    if username in ('', 'admin'):
        saved = setting('admin_pass_hash')
        if (hmac.compare_digest(password.encode(), web_token().encode()) if saved is None
                else matches_password(password, saved)):
            with _identity_lock:
                if saved == setting('admin_pass_hash'):
                    return new_session()
        return None
    with db() as c:
        row = c.execute('select id,pass_hash from friends where username=? and enabled=1', (username,)).fetchone()
    if not matches_password(password, row['pass_hash'] if row else None) or not row:
        return None
    with _identity_lock, db() as c:
        if c.execute('select 1 from friends where id=? and enabled=1 and pass_hash=?', tuple(row)).fetchone():
            return new_session(row['id'])
    return None


def change_admin_password(password):
    hashed = password_hash(password)
    with _identity_lock:
        with db() as c:
            c.execute('insert or replace into settings values(?,?)', ('admin_pass_hash', json.dumps(hashed)))
            c.execute('delete from sessions where friend_id is null')
        return new_session()


def friend_scope(row):
    slots = shareable_slots()
    allowed, selected = json.loads(row['allowed_accounts']), json.loads(row['selected_accounts'])
    if not isinstance(allowed, list) or not isinstance(selected, list):
        return {}, []
    pool = {a: s for a, s in slots.items() if not allowed or a in allowed}
    return pool, list(dict.fromkeys(a for a in selected if isinstance(a, str) and a in pool))


def public_friend(row, base):
    pool, chosen = friend_scope(row)
    restricted = bool(json.loads(row['allowed_accounts']))
    return dict(id=row['id'], username=row['username'], display_name=row['display_name'],
                allowed_accounts=list(pool) if restricted else [], restricted=restricted,
                selected_accounts=chosen, enabled=bool(row['enabled']), block_udp=bool(row['block_udp']),
                sub_url=f'{base}/f/{row["sub_token"]}/sub.yaml', created_at=row['created_at'],
                updated_at=row['updated_at'])


def list_friends(base):
    with db() as c:
        rows = c.execute('select * from friends order by id').fetchall()
    return [public_friend(r, base) for r in rows]


def update_portal_friend(body, base):
    fid = body.get('id')
    if fid is not None and type(fid) is not int:
        raise ValueError('朋友编号无效')
    if any(k in body and type(body[k]) is not bool for k in ('delete', 'reset_token', 'enabled', 'block_udp')):
        raise ValueError('开关参数无效')
    if fid is None and (body.get('delete') or body.get('reset_token')):
        raise ValueError('缺少朋友编号')
    new_hash = password_hash(body.get('password')) if fid is None or body.get('password') else None
    with _identity_lock, db() as c:
        old = c.execute('select * from friends where id=?', (fid,)).fetchone() if fid is not None else None
        if fid is not None and not old:
            raise ValueError('账号不存在')
        if body.get('delete'):
            c.execute('delete from sessions where friend_id=?', (fid,))
            c.execute('delete from friends where id=?', (fid,))
            return None
        name = body.get('username', old['username'] if old else '')
        display = body.get('display_name', old['display_name'] if old else '')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,40}', name.strip()):
            raise ValueError('用户名限 1–40 个字母、数字、点、下划线或短横线')
        name = name.strip().lower()
        if name == 'admin':
            raise ValueError('admin 为保留名称')
        if not isinstance(display, str) or len(display) > 60:
            raise ValueError('备注名最长 60 个字符')
        scope = shareable_slots()
        if 'allowed_accounts' in body:
            raw = body['allowed_accounts']
            if not isinstance(raw, list) or any(not isinstance(a, str) for a in raw):
                raise ValueError('授权范围应为账号列表')
            allowed = list(dict.fromkeys(a for a in raw if a in scope))
            if raw and not allowed:
                raise ValueError('指定范围内没有可分享节点')
        else:
            allowed = json.loads(old['allowed_accounts']) if old else []
        pool = [a for a in scope if not allowed or a in allowed]
        if old:
            chosen = [a for a in json.loads(old['selected_accounts']) if a in pool]
        else:
            chosen = [a for a in pool if a in proxies_mem and a not in state['redrawing']][:1]
        enabled = body.get('enabled', bool(old['enabled']) if old else True)
        udp = body.get('block_udp', bool(old['block_udp']) if old else True)
        token = old['sub_token'] if old and not body.get('reset_token') else pysecrets.token_urlsafe(32)
        timestamp = iso(now())
        fields = (name, display.strip(), new_hash or old['pass_hash'], token, json.dumps(allowed),
                  json.dumps(chosen), int(udp), int(enabled), timestamp)
        if old:
            c.execute('''update friends set username=?,display_name=?,pass_hash=?,sub_token=?,
                         allowed_accounts=?,selected_accounts=?,block_udp=?,enabled=?,updated_at=? where id=?''',
                      (*fields, fid))
            if not enabled or new_hash or name != old['username']:
                c.execute('delete from sessions where friend_id=?', (fid,))
        else:
            fid = c.execute('''insert into friends(username,display_name,pass_hash,sub_token,
                    allowed_accounts,selected_accounts,block_udp,enabled,updated_at,created_at)
                    values(?,?,?,?,?,?,?,?,?,?)''', (*fields, timestamp)).lastrowid
        row = c.execute('select * from friends where id=?', (fid,)).fetchone()
    return public_friend(row, base)


def portal_state(identity, base, body=None):
    with _identity_lock, db() as c:
        row = c.execute('''select f.* from friends f join sessions s on s.friend_id=f.id
                            where s.digest=? and s.expires>? and f.enabled=1''',
                        (identity['digest'], int(time.time()))).fetchone()
        if not row:
            raise LookupError
        pool, chosen = friend_scope(row)
        ids = {signed_id('node-' + str(row['id']), a)[:24]: a for a in pool}
        token, block = row['sub_token'], bool(row['block_udp'])
        if body is not None:
            if not body or set(body) - {'selected_ids', 'selected_accounts', 'block_udp', 'reset_token'}:
                raise ValueError('仅可更新本人订阅选项')
            if 'selected_ids' in body and 'selected_accounts' in body:
                raise ValueError('请使用一份节点列表')
            if 'selected_ids' in body or 'selected_accounts' in body:
                selection = body.get('selected_ids', body.get('selected_accounts'))
                if (not isinstance(selection, list) or not selection or
                        any(not isinstance(i, str) or i not in ids for i in selection)):
                    raise ValueError('请至少选择一个授权节点')
                chosen = list(dict.fromkeys(ids[i] for i in selection))
            block = body.get('block_udp', block)
            if type(block) is not bool or type(body.get('reset_token', False)) is not bool:
                raise ValueError('开关参数无效')
            if body.get('reset_token'):
                token = pysecrets.token_urlsafe(32)
            c.execute('update friends set selected_accounts=?,block_udp=?,sub_token=?,updated_at=? where id=?',
                      (json.dumps(chosen), int(block), token, iso(now()), row['id']))
    nodes = []
    for idx, (nid, acct) in enumerate(ids.items(), 1):
        p = proxies_mem.get(acct)
        rows = live_samples(acct, p) if p else []
        stats = stability_stats(rows)
        last = rows[0] if rows else {}
        lastok = next((r for r in rows if r.get('ok')), {})
        label = node_base_name(acct, pool[acct], last, lastok, anonymous_idx=idx)
        nodes.append(dict(id=nid, label=label, number=idx, slot=pool[acct],
                          region=SLOT_SHORT[pool[acct]], city=lastok.get('city') or '',
                          online=bool(last.get('ok') and acct not in state['redrawing']),
                          fraudScore=lastok['fraud'] if has_verified_score(lastok) else None,
                          warm_p50_ms=stats['warm_p50_ms'], same_ip_pct=stats['same_ip_pct']))
    return dict(ok=True, nodes=nodes, selected_ids=[i for i, a in ids.items() if a in chosen],
                block_udp=block, sub_url=f'{base}/f/{token}/sub.yaml')


def friend_download(token):
    with _token_lock:
        if hmac.compare_digest(token, friend_token()):
            accounts = friend_accounts_list()
            if not accounts:
                raise PermissionError
            return clash_yaml(accounts)
    with _identity_lock, db() as c:
        row = c.execute('select * from friends where sub_token=? and enabled=1', (token,)).fetchone()
        if not row:
            raise PermissionError
        pool, selected = friend_scope(row)
        return clash_yaml(selected, block_udp=bool(row['block_udp']),
                          numbering={a: i for i, a in enumerate(pool, 1)})


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype='application/json; charset=utf-8', extra_headers=None):
        if not isinstance(body, (bytes, bytearray)):
            body = (json.dumps(body, ensure_ascii=False) if not isinstance(body, str) else body).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Robots-Tag', 'noindex')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def session_header(self, value=''):
        ttl = SESSION_TTL if value else 0
        return {'Set-Cookie': f'{SESSION_COOKIE}={value}; Path={self.prefix}/; HttpOnly; SameSite=Lax; Max-Age={ttl}'
                + ('; Secure' if self.secure else '')}

    def client_ip(self):
        peer = self.client_address[0]
        if peer in ('127.0.0.1', '::1'):
            forwarded = self.headers.get('X-Real-IP', '')
            try:
                return str(ipaddress.ip_address(forwarded.strip().split('%')[0]))
            except ValueError:
                pass
        return peer

    def route(self):
        raw = self.path.split('?', 1)[0]
        self.prefix = '/urnode' if raw == '/urnode' or raw.startswith('/urnode/') else ''
        local = self.client_address[0] in ('127.0.0.1', '::1')
        self.secure = urllib.parse.urlsplit(PUBLIC_BASE).scheme == 'https' or (
            local and self.headers.get('X-Forwarded-Proto', '').lower() == 'https')
        self.base = PUBLIC_BASE
        self.identity = None
        self.download = None
        if not raw.isascii() or not raw.startswith('/') or '//' in raw:
            return None
        if raw == '/urnode' and self.command == 'GET':
            return 'redirect'
        path = raw[len(self.prefix):].strip('/')
        parts = path.split('/')
        if parts[0] in ('s', 'f'):
            if self.command != 'GET' or len(parts) != 3 or parts[2] != 'sub.yaml':
                return None
            if parts[0] == 's' and not hmac.compare_digest(parts[1], sub_token()):
                return None
            self.download = parts
            return 'sub.yaml'
        if self.command == 'GET' and path in ('', 'login', 'index.html'):
            return 'page'
        if self.command == 'GET' and path == 'qrcode.js':
            return 'qrcode.js'
        if parts[0] != 'api':
            return None
        self.identity = session_identity(self.headers)
        if path in ('api/auth/me', 'api/auth/login', 'api/auth/logout'):
            return path
        role = (self.identity or {}).get('role')
        if path in ('api/portal/state', 'api/portal/selection'):
            return path if role == 'friend' else 'forbidden'
        if role == 'admin':
            return path
        return 'forbidden'

    def do_GET(self):
        try:
            return self._do_GET()
        except Exception as e:
            log('GET_ERROR', type(e).__name__)
            try:
                return self.send(500, {'error': '服务器内部错误'})
            except Exception:
                return None

    def _do_GET(self):
        r = self.route()
        if r is None:
            return self.send(404, {'error': 'not found'})
        if r == 'forbidden':
            return self.send(403, {'error': '无权访问'})
        if r == 'redirect':
            return self.send(302, '', 'text/plain', {'Location': self.prefix + '/'})
        if r == 'page':
            with open(os.path.join(STATIC_DIR, 'index.html'), 'rb') as page:
                return self.send(200, page.read(), 'text/html; charset=utf-8')
        if r == 'qrcode.js':
            with open(os.path.join(STATIC_DIR, 'qrcode.js'), 'rb') as jsf:
                return self.send(200, jsf.read(), 'application/javascript; charset=utf-8')
        if r == 'api/auth/me':
            who = self.identity or {}
            return self.send(200, dict(authenticated=bool(who), role=who.get('role'),
                                       username=who.get('username'), display_name=who.get('display_name')))
        if r == 'api/portal/state':
            try:
                return self.send(200, portal_state(self.identity, self.base))
            except LookupError:
                return self.send(403, {'error': '登录已失效'})
        if r == 'api/friends':
            return self.send(200, {'friends': list_friends(self.base), 'login_url': self.base + '/'})
        if r == 'api/events':
            return self.send(200, {'events': event_log(full=True)})
        if r == 'api/verified-ips':
            return self.send(200, {'ips': verified_ips()})
        if r == 'api/pool':
            return self.send(200, {'pool': pool_list(), 'pool_state': pool_state()})
        if r == 'api/state':
            return self.send(200, build_state())
        if r == 'api/subscription-info':
            info = friend_info(self.base)
            return self.send(200, {'url': f'{self.base}/s/{sub_token()}/sub.yaml',
                                   'admin_url': self.base + '/',
                                   'friend_url': info['url'], 'friend_account': info['account'],
                                   'friend_accounts': info['accounts']})
        if r == 'api/friend-sub':
            return self.send(200, friend_info(self.base))
        if r == 'sub.yaml':
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            hdrs = {'Content-Disposition': 'attachment; filename="urnetwork.yaml"'} if qs.get('download') else None
            try:
                content = (friend_download(self.download[1]) if self.download and self.download[0] == 'f'
                           else clash_yaml())
            except PermissionError:
                return self.send(404, {'error': 'not found'})
            except LookupError:
                return self.send(503, {'error': '暂无可用节点'})
            except Exception as e:
                log('SUB_YAML_ERROR', type(e).__name__)
                return self.send(503, {'error': '订阅生成失败，请稍后重试'})
            if not isinstance(content, str) or not content.strip():
                return self.send(503, {'error': '订阅内容为空，请稍后重试'})
            return self.send(200, content, 'text/yaml; charset=utf-8', extra_headers=hdrs)
        return self.send(404, {'error': 'not found'})

    def do_POST(self):
        try:
            return self._do_POST()
        except Exception as e:
            log('POST_ERROR', type(e).__name__)
            try:
                return self.send(500, {'ok': False, 'message': '服务器内部错误'})
            except Exception:
                return None

    def _do_POST(self):
        r = self.route()
        if r is None:
            return self.send(404, {'error': 'not found'})
        origin = self.headers.get('Origin')
        default_port = ':443' if self.secure else ':80'
        host = (self.headers.get('X-Forwarded-Host') or self.headers.get('Host', '')).lower().removesuffix(default_port)
        expected_origin = ('https://' if self.secure else 'http://') + host
        public = urllib.parse.urlsplit(self.base)
        allowed_hosts = {public.netloc.lower().removesuffix(default_port)}
        if public.hostname in ('127.0.0.1', 'localhost'):
            port = f':{public.port}' if public.port else ''
            allowed_hosts.update((name + port).removesuffix(default_port) for name in ('127.0.0.1', 'localhost'))
        if (r == 'forbidden' or self.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site')
                or self.headers.get_content_type() != 'application/json'
                or (origin is not None and (host not in allowed_hosts
                    or origin.lower().removesuffix(default_port) != expected_origin))):
            return self.send(403, {'error': '无权访问'})
        try:
            n = int(self.headers.get('Content-Length') or 0)
            if not 0 <= n <= 65536:
                raise ValueError
            body = json.loads(self.rfile.read(n)) if n else {}
            if not isinstance(body, dict):
                raise ValueError
        except (TypeError, ValueError):
            return self.send(400, {'ok': False, 'message': '请求格式错误'})
        if r == 'api/auth/login':
            ip = self.client_ip()
            attempt = reserve_login(ip)
            if attempt is None:
                return self.send(429, {'message': '尝试过多，请 5 分钟后再试'}, extra_headers={'Retry-After': '300'})
            session = authenticate(body)
            if not session:
                return self.send(401, {'message': '账号或口令错误'})
            with _login_lock:
                attempts = _login_attempts.get(ip, [])
                if attempt in attempts:
                    attempts.remove(attempt)
                if not attempts:
                    _login_attempts.pop(ip, None)
            return self.send(200, {'ok': True}, extra_headers=self.session_header(session))
        if r == 'api/auth/logout':
            if self.identity:
                with db() as c:
                    c.execute('delete from sessions where digest=?', (self.identity['digest'],))
            return self.send(200, {'ok': True}, extra_headers=self.session_header())
        try:
            if r == 'api/auth/password':
                session = change_admin_password(body.get('password'))
                return self.send(200, {'ok': True}, extra_headers=self.session_header(session))
            if r == 'api/friends':
                friend = update_portal_friend(body, self.base)
                return self.send(200, {'ok': True, 'friend': friend})
            if r == 'api/portal/selection':
                return self.send(200, portal_state(self.identity, self.base, body))
        except sqlite3.IntegrityError:
            return self.send(400, {'message': '账号已存在'})
        except ValueError as e:
            return self.send(400, {'message': str(e)})
        except LookupError:
            return self.send(403, {'message': '登录已失效'})
        acct = body.get('account')
        if acct is not None and not isinstance(acct, str):
            return self.send(400, {'ok': False, 'message': '账号名格式错误'})
        known = {a['account'] for a in all_accounts()}
        if r == 'api/friend-sub':
            try:
                return self.send(200, update_friend(body, known, self.base))
            except ValueError as e:
                return self.send(400, {'ok': False, 'message': str(e)})
        if r == 'api/sub-reset':
            with _token_lock:
                tok = _token('sub_token', rotate=True)
            return self.send(200, {'ok': True, 'url': f'{self.base}/s/{tok}/sub.yaml',
                                   'message': '本人订阅链接已重置，旧链接已失效'})
        if r == 'api/custom-rules':
            try:
                act = body.get('action')
                cur = get_custom_rules()
                if act == 'add':
                    dom = normalize_domain(body.get('domain'))
                    tgt = body.get('target', 'AI')
                    if tgt not in CUSTOM_RULE_TARGETS:
                        raise ValueError('无效目标策略组')
                    updated = [x for x in cur if x['domain'] != dom] + [{'domain': dom, 'target': tgt}]
                    if len(updated) > 100:
                        raise ValueError('自定义规则最多 100 条')
                    set_setting('custom_rules', updated)
                    return self.send(200, {'ok': True, 'custom_rules': updated,
                                           'message': f'已添加 {dom} → {tgt}，更新订阅后生效'})
                if act == 'delete':
                    dom = normalize_domain(body.get('domain'))
                    updated = [x for x in cur if x['domain'] != dom]
                    set_setting('custom_rules', updated)
                    return self.send(200, {'ok': True, 'custom_rules': updated,
                                           'message': f'已移除 {dom}'})
                raise ValueError('不支持的操作')
            except ValueError as e:
                return self.send(400, {'ok': False, 'message': str(e)})
        if r == 'api/redraw-batch':
            queued, skipped = [], []
            for a in all_accounts():
                acct_name = a['account']
                if acct_name == DRAW_ACCOUNT:
                    continue
                if protected(acct_name):
                    skipped.append(acct_name)
                    continue
                with lock:
                    p = proxies_mem.get(acct_name) or {}
                    busy_flag = acct_name in state['redrawing']
                if busy_flag:
                    continue
                rs = live_samples(acct_name, p)
                st, _, _ = judge(acct_name, rs)
                if st == 'ok' and p:
                    continue
                try:
                    schedule_redraw(acct_name, '批量修复', 'auto')
                    queued.append(acct_name)
                except (ValueError, RuntimeError):
                    skipped.append(acct_name)
            return self.send(200, {'ok': True, 'queued': queued, 'skipped': skipped,
                                   'message': f'已加入 {len(queued)} 个异常节点自动重抽队列' if queued else '当前没有需要重抽的异常节点'})
        if r == 'api/servers':
            try:
                act = body.get('action')
                if act == 'check':
                    check_node_cert()
                    check_komari()
                    check_servers_health()
                    return self.send(200, {'ok': True, 'message': '已完成服务器、监控与 SSL 证书实时检测'})
                if act == 'reset':
                    set_setting('servers', [dict(s) for s in SERVERS])
                    return self.send(200, {'ok': True, 'message': '已恢复默认服务器清单'})
                cur = get_servers()
                if act == 'add':
                    if len(cur) >= 50:
                        raise ValueError('服务器数量已达上限')
                    srv = normalize_server(body)
                    while any(x['id'] == srv['id'] for x in cur):
                        srv['id'] = 'srv-' + pysecrets.token_hex(4)
                    cur.append(srv)
                    set_setting('servers', cur)
                    return self.send(200, {'ok': True, 'servers': cur, 'message': f'已添加服务器 {srv["name"]}'})
                if act == 'edit':
                    sid = str(body.get('id') or '').strip()
                    idx = next((i for i, x in enumerate(cur) if x['id'] == sid), None)
                    if idx is None:
                        raise ValueError('服务器不存在')
                    cur[idx] = normalize_server(body, cur[idx])
                    cur[idx]['id'] = sid
                    set_setting('servers', cur)
                    return self.send(200, {'ok': True, 'servers': cur, 'message': f'已保存 {cur[idx]["name"]}'})
                if act == 'delete':
                    sid = str(body.get('id') or '').strip()
                    cur = [x for x in cur if x['id'] != sid]
                    set_setting('servers', cur)
                    return self.send(200, {'ok': True, 'servers': cur, 'message': '已移除服务器记录'})
                raise ValueError('不支持的服务器操作')
            except ValueError as e:
                return self.send(400, {'ok': False, 'message': str(e)})
        if r in ('api/redraw', 'api/slot', 'api/add-account') and acct and protected(acct.strip()):
            return self.send(403, {'ok': False, 'message': '永久保留或已钉住，禁止替换'})
        if r == 'api/relay':
            try:
                with lock:
                    if body.get('clear') is True:
                        save_relays([])
                        message = '已清除前置中转，恢复直连'
                    else:
                        node = parse_relay_uri(body.get('uri'))
                        relays = [x for x in load_relays() if x.get('name') != node['name']]
                        save_relays([node, *relays])
                        message = f'已接入前置中转 {node["name"]}，刷新 FlClash 订阅即生效'
                return self.send(200, {'ok': True, 'message': message})
            except (ValueError, TypeError, AttributeError, OSError):
                return self.send(400, {'ok': False, 'message': '请检查中转链接和文件权限'})
        if r == 'api/add-account':
            try:
                msg = add_or_update_account(acct, body.get('auth_code'), body.get('api_key'),
                                            body.get('email', ''), body.get('slot', 'east'))
                return self.send(200, {'ok': True, 'message': msg})
            except AccountInputError as e:
                return self.send(400, {'ok': False, 'message': str(e)})
            except Exception:
                return self.send(400, {'ok': False, 'message': '接入失败，请检查凭据、服务端网络和数据目录权限'})
        if acct and acct not in known and acct not in (DRAW_ACCOUNT, USE_ACCOUNT):
            return self.send(400, {'ok': False, 'message': '未知账号'})
        if r == 'api/verify-ip':
            try:
                ip = update_verification(body)
            except ValueError as e:
                return self.send(400, {'ok': False, 'message': str(e)})
            if acct:
                threading.Thread(target=probe_account, args=(acct,), daemon=True).start()
            return self.send(200, {'ok': True, 'ip': ip, 'deleted': body.get('delete', False)})
        if r == 'api/pool':
            return self.send(200, {'pool': pool_list(), 'pool_state': pool_state()})
        if r == 'api/pool-harvest':
            if DRAW_ACCOUNT not in keys():
                return self.send(400, {'ok': False, 'message': '抽卡号未接入，无法抽卡'})
            if acct and acct != DRAW_ACCOUNT:
                return self.send(400, {'ok': False, 'message': '只能使用抽卡号抽卡'})
            n = body.get('attempts', 20)
            try:
                n = max(1, min(int(n), 60))
            except (TypeError, ValueError):
                n = 20
            ok, msg = start_pool_harvest(DRAW_ACCOUNT, n, 'US', 8)
            return self.send(200 if ok else 409, {'ok': ok, 'message': msg})
        if r == 'api/pool-stop':
            with lock:
                state['pool_stop'] = True
            set_pool_progress('抽卡暂停中')
            return self.send(200, {'ok': True, 'message': '抽卡暂停中'})
        if r == 'api/pool-activate':
            acct = USE_ACCOUNT
            if not body.get('id'):
                return self.send(400, {'ok': False, 'message': '缺参数'})
            try:
                first_id = int(body['id'])
            except (TypeError, ValueError):
                return self.send(400, {'ok': False, 'message': '卡片编号无效'})
            if USE_ACCOUNT not in keys():
                return self.send(400, {'ok': False, 'message': '主号未接入，无法切换'})
            with lock:
                if state.get('activating'):
                    return self.send(409, {'ok': False, 'message': '已有切换任务进行中，请稍候'})
                state['activating'] = True
                state['activate_started_at'] = time.time()

            def _activate_with_fallback(first_id):
                try:
                    if pool_activate(acct, first_id, _guarded=True):
                        return
                    if '限流' in state.get('pool_progress', ''):
                        return
                    tried = {first_id}
                    for row in pool_list():
                        if row['id'] in tried or row['status'] == '使用中':
                            continue
                        tried.add(row['id'])
                        set_pool_progress('原卡失效，自动试下一张…')
                        if pool_activate(acct, row['id'], _guarded=True):
                            return
                        if '限流' in state.get('pool_progress', ''):
                            return
                        if len(tried) >= 3:
                            return
                finally:
                    end_pool_activation()

            try:
                threading.Thread(target=_activate_with_fallback, args=(first_id,), daemon=True).start()
            except RuntimeError:
                end_pool_activation()
                return self.send(500, {'ok': False, 'message': '无法启动切换线程'})
            return self.send(200, {'ok': True, 'message': '切换中'})
        if r == 'api/probe':
            threading.Thread(target=probe_all, args=(acct,), daemon=True).start()
            return self.send(200, {'ok': True})
        if r in ('api/redraw', 'api/slot'):
            if not acct:
                return self.send(400, {'ok': False, 'message': '缺 account'})
            target = body.get('target', 'auto') if r == 'api/redraw' else 'auto'
            if (not isinstance(target, str) or target not in VALID_TARGETS
                    or any(k in body and type(body[k]) is not bool for k in ('save_slot', 'redraw_now'))):
                return self.send(400, {'ok': False, 'message': '未知目标地区或参数无效'})
            slot = body.get('slot') if r == 'api/slot' else (
                TARGET_TO_SLOT.get(target) if body.get('save_slot', True) else None)
            if r == 'api/slot' and (not isinstance(slot, str) or slot not in SLOT_LABEL or slot == 'hawaii_locked'):
                return self.send(400, {'ok': False, 'message': '未知槽位'})
            try:
                if r == 'api/redraw' or body.get('redraw_now'):
                    schedule_redraw(acct, '手动' if r == 'api/redraw' else '切槽位', target, slot)
                    msg = f'已开始重抽（{target}），最多 {REDRAW_MAX} 抽，达标即停'
                else:
                    set_account_slot(acct, slot)
                    msg = '已更新槽位'
            except (ValueError, RuntimeError) as e:
                return self.send(409, {'ok': False, 'message': str(e)})
            return self.send(200, {'ok': True, 'slot': slot, 'message': msg})
        if r == 'api/pin':
            if not acct:
                return self.send(400, {'ok': False, 'message': '缺 account'})
            if acct in LOCKED:
                return self.send(403, {'ok': False, 'message': '该节点已永久锁定'})
            if type(body.get('pinned')) is not bool:
                return self.send(400, {'ok': False, 'message': '缺少钉住状态'})
            try:
                set_pinned(acct, body['pinned'])
            except ValueError as e:
                return self.send(409, {'ok': False, 'message': str(e)})
            return self.send(200, {'ok': True, 'pinned': bool(body.get('pinned'))})
        if r == 'api/settings':
            flags = ('auto_redraw', 'block_udp', 'use_header_auth')
            if any(k in body and type(body[k]) is not bool for k in flags):
                return self.send(400, {'ok': False, 'message': '开关必须使用布尔值'})
            if 'komari_url' in body and not isinstance(body['komari_url'], str):
                return self.send(400, {'ok': False, 'message': 'URL 格式错误'})
            if 'komari_url' in body:
                u = body['komari_url'].strip()
                if u and not u.startswith(('http://', 'https://')):
                    return self.send(400, {'ok': False, 'message': 'Komari 地址必须以 http:// 或 https:// 开头'})
            for k in flags:
                if k in body:
                    set_setting(k, body[k])
            if 'komari_url' in body:
                u = body['komari_url'].strip()
                set_setting('komari_url', u)
                if u:
                    threading.Thread(target=check_komari, daemon=True).start()
            return self.send(200, {'ok': True})
        return self.send(404, {'error': 'not found'})


if __name__ == '__main__':
    os.umask(0o077)
    os.makedirs(BASE, exist_ok=True)
    init_db()
    web_token()
    sub_token()
    friend_token()
    server = ThreadingHTTPServer((os.environ.get('URNODE_BIND', '127.0.0.1'), PORT), H)
    threading.Thread(target=redraw_worker, name='auto-redraw', daemon=True).start()
    threading.Thread(target=scheduler, name='keepalive', daemon=True).start()
    log('listening', PORT)
    server.serve_forever()
