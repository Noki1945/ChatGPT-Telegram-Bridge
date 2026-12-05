"""Small, read-only SGO web API adapter. TLS verification stays enabled.

Protocol references: netschoolpy 10.0.0 (PyPI), nm17/netschoolapi and
lentryd/NetSchoolApi. No automatic proxy, role selection or CAPTCHA retries.
"""
import hashlib
import asyncio
import json
import ssl
import time
import os
from collections import Counter
from datetime import date, timedelta
import httpx

DEFAULT_URL = 'https://sgo.spb-school.gazprom.ru'


class GradeError(Exception):
    code = 'unavailable'
    def __init__(self):
        super().__init__(self.code)


class ManualLogin(GradeError):
    code = 'manual_login'


class IncompleteReport(GradeError):
    code = 'incomplete_report'


class SessionExpired(GradeError):
    code = 'session_expired'


def iso(value):
    return date.fromisoformat(str(value).split('T')[0])


def semester(today=None):
    today = today or date.today()
    if today.month >= 9:
        return date(today.year, 9, 1), date(today.year, 12, 31)
    if today.month <= 6:
        return date(today.year, 1, 1), date(today.year, 6, 30)
    raise IncompleteReport()  # Summer: choose explicit school dates, never guess.


class SchoolClient:
    def __init__(self, vault, settings=None, transport=None):
        self.vault, self.settings = vault, settings or {}
        for key in ('url', 'school'):
            if not self.settings.get('_shared_cloud') and os.environ.get('GRADE_'+key.upper()): self.settings[key] = os.environ['GRADE_'+key.upper()]
        url = self.settings.get('url', DEFAULT_URL).rstrip('/')
        if not url.startswith('https://') or httpx.URL(url).path not in ('', '/'):
            raise ValueError('Нужен HTTPS-адрес дневника без пути.')
        self.http = httpx.AsyncClient(base_url=url+'/webapi/', timeout=25,
            headers={'Referer': url+'/', 'User-Agent': 'ChatGPT-Telegram-Bridge-GradeMonitor/1'},
            follow_redirects=False, transport=transport)
        self.session = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self.http.aclose()

    async def request(self, method, path, **kwargs):
        # Explicit allowlist prevents accidental writes to gradebook/profile/mail.
        reports = ('studentgrades', 'studentaveragemark', 'studenttotalmarks', 'studenttotal')
        if method == 'POST' and path not in ('auth/getdata', 'login', *(f'reports/{r}/queue' for r in reports)):
            raise ValueError('Read-only adapter')
        if method == 'GET' and not (path in ('logindata', 'schools/search', 'student/diary/init',
            'years/current', 'grade/assignment/types', 'reports/studentgrades', 'student/diary',
            'context', 'reports/studenttotalmarks', 'reports/studentaveragemark', 'reports/studenttotal', 'earlyaccess') or path.startswith('student/diary/assigns/')):
            raise ValueError('Read-only adapter')
        try:
            r = await self.http.request(method, path, **kwargs)
        except httpx.HTTPError:
            raise GradeError() from None
        if r.status_code in (401, 403) and path not in ('login', 'auth/getdata'):
            raise SessionExpired()
        if path in ('login', 'auth/getdata') and r.status_code in (400, 401, 403, 409, 429):
            raise ManualLogin()
        if 300 <= r.status_code < 400:
            raise SessionExpired()
        if r.status_code in (409, 429):
            if path.startswith('reports/'):
                self.vault.set('grade:reports_after', time.time()+1800)
            raise GradeError()
        if not r.is_success:
            raise GradeError()
        try:
            data = r.json()
        except ValueError:
            raise IncompleteReport() from None
        if isinstance(data, dict) and any(data.get(k) for k in ('captcha', 'captchaRequired')):
            raise ManualLogin()
        if isinstance(data, dict) and data.get('errorMessage'):
            if path in ('login', 'auth/getdata'): raise ManualLogin()
            raise GradeError()
        return data

    async def identify(self):
        data = await self.request('GET', 'student/diary/init')
        students = data.get('students')
        # Deliberately refuse parent/multi-child accounts; no automatic role switch.
        items = list(students.values()) if isinstance(students, dict) else students
        if not isinstance(items, list) or len(items) != 1 or not items[0].get('studentId'):
            raise ManualLogin()
        student = items[0]['studentId']
        pinned = self.vault.get('grade:student')
        if pinned is not None and pinned != student:
            raise ManualLogin()
        self.session['student'] = student
        self.vault.set('grade:student', student)
        year = await self.request('GET', 'years/current')
        if not isinstance(year, dict) or not year.get('id'):
            raise IncompleteReport()
        self.session['year'] = year['id']
        return data

    async def authorize(self):
        if self.vault.get('grade:blocked', False):
            raise ManualLogin()
        saved = self.vault.get('grade:session', {})
        if saved.get('at'):
            self.session = saved
            self.http.headers['at'] = str(saved['at'])
            for name, value in saved.get('cookies', {}).items():
                self.http.cookies.set(name, value)
            try:
                await self.identify()
                self.save_session()
                return
            except SessionExpired:
                self.http.headers.pop('at', None)
                self.http.cookies.clear()
                self.session = {}
        credentials = self.vault.get('grade:credentials', {})
        if os.environ.get('GRADE_LOGIN') and os.environ.get('GRADE_PASSWORD'):
            credentials = {'login': os.environ['GRADE_LOGIN'], 'password': os.environ['GRADE_PASSWORD']}
        if not credentials.get('login') or not credentials.get('password'):
            raise ManualLogin()
        try:
            await self.login(credentials)
        except ManualLogin:
            self.vault.set('grade:blocked', True)
            raise

    async def login(self, credentials):
        await self.request('GET', 'logindata')
        school = self.settings.get('school', '')
        if not school:
            raise ManualLogin()
        if str(school).isdigit():
            school_id = int(school)
        else:
            items = await self.request('GET', 'schools/search', params={'name': school})
            if not isinstance(items, list):
                raise IncompleteReport()
            matches = [s for s in items if school.casefold() in str(s.get('shortName') or s.get('name', '')).casefold()]
            if len(matches) != 1:
                if len(items) != 1:
                    raise ManualLogin()
                matches = items
            school_id = matches[0]['id']
        meta = await self.request('POST', 'auth/getdata')
        if not isinstance(meta, dict) or not isinstance(meta.get('salt'), str):
            raise IncompleteReport()
        password = credentials['password']
        try:
            digest = hashlib.md5(password.encode('windows-1251')).hexdigest()
        except UnicodeError:
            raise ManualLogin() from None
        pw2 = hashlib.md5((meta['salt']+digest).encode()).hexdigest()
        payload = {k: v for k, v in meta.items() if k != 'salt'}
        payload.update(loginType=1, scid=school_id, un=credentials['login'], pw=pw2[:len(password)], pw2=pw2)
        result = await self.request('POST', 'login', data=payload)
        if not isinstance(result, dict) or not result.get('at') or 'choose' in str(result.get('entryPoint', '')):
            raise ManualLogin()
        self.http.headers['at'] = str(result['at'])
        self.session = {'at': result['at']}
        await self.identify()
        self.save_session()

    def save_session(self):
        self.session['cookies'] = {cookie.name: cookie.value for cookie in self.http.cookies.jar}
        self.vault.set('grade:session', self.session)

    async def probe(self):
        await self.authorize()
        info = await self.request('GET', 'reports/studentgrades')
        types = await self.request('GET', 'grade/assignment/types', params={'all': 'false'})
        today = date.today()
        monday = today-timedelta(days=today.weekday())
        data = await self.week(monday, monday+timedelta(days=6))
        return {'authorized': True, 'report_filters': [f.get('filterId') for f in info.get('filterSources', [])],
            'assignment_types': len(types), 'week_days': len(data['weekDays']),
            'assignment_fields': sorted({k for d in data['weekDays'] for l in d['lessons'] for a in l.get('assignments', []) for k in a})}

    async def report(self, name, overrides=None):
        """Read-only report generation via the site's normal SignalR queue.

        Unlike the reference wrapper this verifies TLS and never disables checks.
        POST only builds a report; no diary/grade/profile mutations exist here.
        """
        from websockets.asyncio.client import connect
        if self.vault.get('grade:reports_after', 0) > time.time():
            raise GradeError()
        if name not in ('studentgrades', 'studentaveragemark', 'studenttotalmarks', 'studenttotal'):
            raise ValueError('Unsupported report')
        meta = await self.request('GET', 'reports/'+name)
        selected = []
        for f in meta.get('filterSources', []):
            key = f['filterId']; value = (overrides or {}).get(key, f.get('defaultValue'))
            item = next((i for i in f.get('items', []) if str(i.get('value')) == str(value)), {})
            selected.append({'filterId': key, 'filterValue': str(value) if value is not None else '', 'filterText': item.get('title', '')})
        context = await self.request('GET', 'context')
        base = str(self.http.base_url).split('/webapi/')[0]
        cookies = '; '.join(c.name+'='+c.value for c in self.http.cookies.jar)
        payload = {'selectedData': selected, 'params': [
            {'name': 'SCHOOLYEARID', 'value': str(self.session['year'])},
            {'name': 'SERVERTIMEZONE', 'value': 3},
            {'name': 'FULLSCHOOLNAME', 'value': context.get('organizationName', '')},
            {'name': 'DATEFORMAT', 'value': context.get('dateFormat', '')}]}
        try:
            # Only grants access to the report transport, never changes school data.
            await self.request('GET', 'earlyaccess', params={'accessKey': 'irtechsignalr'})
            async with asyncio.timeout(90):
                async with connect(base.replace('https://', 'wss://')+'/webapi/signalr/queueHub?at='+str(self.session['at']),
                    origin=base, ssl=ssl.create_default_context(), additional_headers={'Cookie': cookies}, proxy=None,
                    max_size=2_000_000) as ws:
                    await ws.send('{"protocol":"json","version":1}\x1e')
                    handshake = await ws.recv()
                    if 'error' in handshake:
                        raise IncompleteReport()
                    queued = await self.request('POST', 'reports/'+name+'/queue', json=payload)
                    await ws.send(json.dumps({'type': 1, 'invocationId': '0', 'target': 'startTaskAsync',
                        'arguments': [queued['taskId'], queued['queueKey']]})+'\x1e')
                    pending = ''
                    async for raw in ws:
                        pending += raw.decode() if isinstance(raw, bytes) else raw
                        while '\x1e' in pending:
                            frame, pending = pending.split('\x1e', 1)
                            if not frame:
                                continue
                            obj = json.loads(frame)
                            if obj.get('target') == 'complete':
                                args = obj.get('arguments') or []
                                file_id = args[0].get('data') if args and isinstance(args[0], dict) else None
                                if not file_id or not str(file_id).replace('-', '').isalnum():
                                    raise IncompleteReport()
                                r = await self.http.get('files/'+str(file_id))
                                if not r.is_success or len(r.content) > 2_000_000:
                                    raise IncompleteReport()
                                return r.text
        except GradeError:
            raise
        except Exception:
            raise IncompleteReport() from None
        raise IncompleteReport()

    async def week(self, start, end):
        data = await self.request('GET', 'student/diary', params={'studentId': self.session['student'],
            'yearId': self.session['year'], 'weekStart': start.isoformat(), 'weekEnd': end.isoformat()})
        if not isinstance(data, dict) or not isinstance(data.get('weekDays'), list):
            raise IncompleteReport()
        try:
            if iso(data['weekStart']) > start or iso(data['weekEnd']) < end:
                raise IncompleteReport()
            for d in data['weekDays']:
                if not isinstance(d.get('lessons'), list) or not start <= iso(d['date']) <= end:
                    raise IncompleteReport()
        except (KeyError, ValueError, TypeError):
            raise IncompleteReport() from None
        return data

    async def snapshot(self):
        from .reports import finals, period_averages, period_counts, assigned, reconcile, subject_match, rows
        from .core import decimal
        await self.authorize()
        meta = await self.request('GET', 'reports/studentgrades')
        filters = {f['filterId']: f for f in meta.get('filterSources', [])}
        ranges = filters.get('period', {}).get('range')
        if not ranges:
            raise IncompleteReport()
        start, end = iso(ranges['start']), iso(ranges['end'])
        term = filters.get('TERMID', {})
        selected = next((i for i in term.get('items', []) if str(i.get('value')) == str(term.get('defaultValue'))), {})
        if self.settings.get('start') and self.settings.get('end'):
            start, end = iso(self.settings['start']), iso(self.settings['end'])
        elif 'полугод' not in selected.get('title', '').casefold():
            raise IncompleteReport()  # Explicit dates required for quarter-based schools.
        if not start <= date.today() <= end or (end-start).days > 220:
            raise IncompleteReport()
        total = finals(await self.report('studenttotalmarks'))
        period_report = await self.report('studenttotal')
        official = period_averages(period_report, total)
        official_counts = period_counts(period_report, total)
        groups = {}
        for r in rows(period_report):
            if r and r[0].split('/', 1)[0] in total:
                groups.setdefault(r[0].split('/', 1)[0], []).append(r[0])
        subjects = {name: {'name': name, 'marks': [], 'official_weighted': official.get(name), 'finals': marks}
            for name, marks in total.items()}
        types = {str(t['id']): t.get('name', '') for t in await self.request('GET', 'grade/assignment/types', params={'all': 'false'})}
        seen = set(); raw_names = {}; class_name = None
        current = start
        while current <= min(end, date.today()):
            stop = min(current+timedelta(days=6), end, date.today())
            data = await self.week(current, stop)
            if class_name and data.get('className') != class_name:
                raise IncompleteReport()
            class_name = data.get('className')
            for day in data['weekDays']:
                for lesson in day['lessons']:
                    raw_name = lesson.get('subjectName')
                    name = raw_name if raw_name in subjects else subject_match(raw_name or '', subjects)
                    for a in lesson.get('assignments', []):
                        mark = a.get('mark')
                        value = mark.get('mark') if isinstance(mark, dict) else mark
                        if str(value) not in ('1', '2', '3', '4', '5'):
                            continue
                        if not name or not a.get('id'):
                            raise IncompleteReport()
                        raw_names.setdefault(name, set()).add(raw_name)
                        mark_id = (mark.get('id') or None) if isinstance(mark, dict) else None
                        key = 'a:'+str(a['id'])  # Assignment identity survives missing/new mark IDs.
                        if key in seen:
                            raise IncompleteReport()
                        seen.add(key)
                        weight = a.get('weight')
                        if weight is not None and (decimal(weight) <= 0 or decimal(weight) > 10000):
                            raise IncompleteReport()
                        subjects[name]['marks'].append({'key': key, 'id': mark_id, 'assignment_id': a['id'],
                            'value': str(value), 'weight': str(weight) if weight is not None else None,
                            'lesson_date': iso(day['date']).isoformat(), 'set_date': None,
                            'type': types.get(str(a.get('typeId')), '')})
            current = stop+timedelta(days=1)
        # Cross-check EVERY subject against one independent report, not N report jobs.
        warnings = []
        date_cache = self.vault.get('grade:dates', {})
        date_budget = int(self.settings.get('date_reports', 1))
        for name, s in subjects.items():
            if Counter(m['value'] for m in s['marks']) != official_counts[name]:
                raise IncompleteReport()
            if not s['marks']:
                # Official average with no diary grades signals an incomplete diary.
                if s['official_weighted'] is not None:
                    raise IncompleteReport()
                continue
            options = [i for i in filters.get('SGID', {}).get('items', [])
                if i.get('title', '').casefold() in [g.casefold() for g in groups.get(name, [])]]
            if len(options) != len(groups.get(name, [])) or not options:
                raise IncompleteReport()
            for m in s['marks']:
                cached = date_cache.get(m['key'])
                if cached and cached.get('value') == m['value'] and cached.get('lesson_date') == m['lesson_date']:
                    m['set_date'] = cached.get('set_date')
            if any(m['set_date'] is None for m in s['marks']) and len(options) <= date_budget:
                records = []
                for option in options:
                    records.extend(assigned(await self.report('studentgrades', {'SGID': option['value']})))
                date_budget -= len(options)
                reconcile(s['marks'], records)
                date_cache.update({m['key']: {'value': m['value'], 'lesson_date': m['lesson_date'], 'set_date': m['set_date']} for m in s['marks']})
            s['marks'].sort(key=lambda m: (m['lesson_date'], m['key']))
            if any(m['set_date'] is None for m in s['marks']):
                if not warnings: warnings.append('Часть дат выставления ещё не получена; даты уроков сохранены.')
        self.save_session()
        self.vault.set('grade:dates', date_cache)
        return {'period': start.isoformat()+'/'+end.isoformat(), 'subjects': sorted(subjects.values(), key=lambda s: s['name']),
            'warnings': warnings, 'complete': True}
