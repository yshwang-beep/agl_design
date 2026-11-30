"""Maintain eight weeks of bot-owned Slack Monday 09:05 KST reservations."""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

KST = dt.timezone(dt.timedelta(hours=9))
CHANNEL = 'C03HP4CBHAQ'
GROUP = '<!subteam^S09FW5GBM7G>'
URL = 'https://agl-design-workboard.agl-design-workboard-cloud.workers.dev'
TITLE = '[디자인팀 주간 업무 보고] 담당별 업무 현황 확인 요청'


def notice_text(today):
    monday = today - dt.timedelta(days=today.weekday())
    start, end = monday - dt.timedelta(days=7), monday - dt.timedelta(days=1)
    label = start.strftime('%Y.%m.%d') + '(월) – ' + end.strftime('%m.%d') + '(일)'
    return ('*' + TITLE + '* ' + GROUP
            + '\n\n주간 업무 보고를 위해 *담당별 업무 현황 대시보드가 업데이트되었습니다.*'
            + '\n\n주간 미팅 전, 담당 업무의 진행 현황과 보고 내용에 누락이나 오류가 없는지 확인하고 필요한 사항을 수정해 주세요.'
            + '\n\n1. *보고 기간:* ' + label
            + '\n2. *수정 기한:* 금일 10:00 전까지'
            + '\n3. *주요 점검 항목*'
            + '\n\n• 업무별 진행 상태 및 진척도'
            + '\n• 주요 이슈 및 특이사항'
            + '\n• 다음 액션(Next Action)'
            + '\n• 의사결정 및 협의 요청 사항'
            + '\n\n🔗 <' + URL + '|담당별 업무 현황 대시보드 바로가기>')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def api(method, params=None, write=False):
    if (write and method != 'chat.scheduleMessage') or (not write and method not in {'auth.test', 'conversations.history', 'chat.scheduledMessages.list'}):
        raise RuntimeError('Slack method is outside reminder reservation scope.')
    endpoint = 'https://slack.com/api/' + method
    payload = json.dumps(params or {}).encode() if write else None
    if not write:
        endpoint += '?' + urllib.parse.urlencode(params or {})
    request = urllib.request.Request(endpoint, data=payload, headers={
        'Authorization': 'Bearer ' + os.environ['SLACK_BOT_TOKEN'],
        'Content-Type': 'application/json; charset=utf-8'})
    # Never automatically retry a write with an uncertain outcome.
    for attempt in range(4):
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=60) as response:
                result = json.load(response)
            if not result.get('ok'):
                raise RuntimeError('Slack operation rejected: ' + (result.get('error') if result.get('error') in {'missing_scope','not_in_channel','channel_not_found','invalid_auth','token_revoked','account_inactive','ratelimited','restricted_action'} else 'request_rejected'))
            return result
        except urllib.error.HTTPError as error:
            if not write and error.code == 429 and attempt < 3:
                delay = int(error.headers.get('Retry-After', '30'))
                if 0 <= delay <= 60:
                    time.sleep(delay + 1)
                    continue
            raise RuntimeError('Slack HTTP request failed; verify delivery before retrying.') from None


def same_notice(actual, expected):
    # Slack stores Unicode emoji using its colon shortcode.
    normalize = lambda value: value.replace('🔗', ':link:').replace('\r\n', '\n').strip()
    return normalize(actual) == normalize(expected)


def targets(now, weeks=8):
    monday = now.date() - dt.timedelta(days=now.weekday())
    first = dt.datetime.combine(monday, dt.time(9, 5), KST)
    if first.timestamp() < now.timestamp() + 180:
        first += dt.timedelta(days=7)
    return [first + dt.timedelta(weeks=n) for n in range(weeks)]


def pages(method, params, key):
    rows, cursor, seen = [], None, set()
    for _ in range(100):
        result = api(method, dict(params, limit=100, **({'cursor': cursor} if cursor else {})))
        if not isinstance(result.get(key), list):
            raise RuntimeError('Slack list response was incomplete.')
        rows.extend(result[key])
        cursor = result.get('response_metadata', {}).get('next_cursor')
        if not cursor:
            return rows
        if cursor in seen:
            raise RuntimeError('Slack pagination repeated; no partial dedup allowed.')
        seen.add(cursor)
    raise RuntimeError('Slack pagination limit reached; no partial dedup allowed.')


def receipt_for(rows, when):
    expected, stamp = notice_text(when.date()), int(when.timestamp())
    relevant = [r for r in rows if r.get('channel_id') == CHANNEL and
                (same_notice(r.get('text', ''), expected) or
                 (int(r.get('post_at', 0)) == stamp and TITLE in r.get('text', '')))]
    if not relevant:
        return None
    if len(relevant) != 1 or int(relevant[0].get('post_at', 0)) != stamp or not same_notice(relevant[0].get('text', ''), expected):
        raise RuntimeError('Conflicting or duplicate Slack reservations; no extra reservation created.')
    if not relevant[0].get('id'):
        raise RuntimeError('Slack reservation receipt missing.')
    return relevant[0]


def run(now=None, clock=None):
    clock = clock or (lambda: dt.datetime.now(KST))
    now = now or clock()
    cfg = json.loads(os.environ['BOARD_CONFIG'])
    identity = api('auth.test')
    if identity.get('team_id') != cfg['team_id'] or identity.get('user_id') != cfg['bot_user_id']:
        raise RuntimeError('Unexpected bot identity.')
    if CHANNEL not in cfg['core_channel_ids']:
        raise RuntimeError('Unexpected reminder destination.')
    # Only this bot's API reservations are listed. Do not copy or expose message bodies.
    pending = pages('chat.scheduledMessages.list', {'channel': CHANNEL}, 'scheduled_messages')
    upcoming = targets(now)
    posted = []
    if any(t.date() == now.date() for t in upcoming):
        start = dt.datetime.combine(now.date(), dt.time(), KST)
        posted = pages('conversations.history', {'channel': CHANNEL, 'oldest': str(start.timestamp())}, 'messages')
    plan = []
    for when in upcoming:
        delivered = any(m.get('user') == cfg['bot_user_id'] and same_notice(m.get('text', ''), notice_text(when.date())) for m in posted)
        receipt = receipt_for(pending, when)
        # Never add another reservation if today's approved reminder is already posted.
        if delivered and receipt:
            raise RuntimeError('Reminder already posted but a pending copy exists; manual reconciliation required.')
        plan.append((when, receipt, delivered))
    publish = os.environ.get('GITHUB_EVENT_NAME') == 'schedule' or os.environ.get('REMINDER_REGISTER') == 'true'
    if not publish:
        print('PASS: Read-only reservation preflight; weeks=' + str(len(plan)) + '; existing=' + str(sum(bool(r) for _, r, _ in plan)) + '. No Slack writes.')
        return
    created = 0
    for when, receipt, delivered in plan:
        if receipt or delivered:
            continue
        if when.timestamp() < clock().timestamp() + 120:
            raise RuntimeError('Reservation is too close to delivery time; no immediate message sent.')
        sent = api('chat.scheduleMessage', {'channel': CHANNEL, 'post_at': int(when.timestamp()),
                   'text': notice_text(when.date()), 'unfurl_links': False, 'unfurl_media': False}, write=True)
        if sent.get('channel') != CHANNEL or int(sent.get('post_at', 0)) != int(when.timestamp()) or not sent.get('scheduled_message_id'):
            raise RuntimeError('Slack reservation outcome uncertain; inspect receipts before retrying.')
        created += 1
    verified = pages('chat.scheduledMessages.list', {'channel': CHANNEL}, 'scheduled_messages')
    for when, _, delivered in plan:
        if delivered:
            continue
        receipt = receipt_for(verified, when)
        if not receipt:
            raise RuntimeError('Slack reservation readback failed; inspect receipts before retrying.')
        print('PASS: Slack reserved ' + when.strftime('%Y-%m-%d %H:%M KST') + '; receipt=' + str(receipt['id']))
    print('PASS: Reservation bank verified; weeks=' + str(len(plan)) + '; created=' + str(created) + '; reused=' + str(len(plan)-created) + '. No immediate posts.')


def self_test():
    import copy
    import io
    from contextlib import redirect_stdout
    def quiet_run(*args, **kwargs):
        with redirect_stdout(io.StringIO()):
            return run(*args, **kwargs)
    from unittest.mock import patch
    now = dt.datetime(2026, 11, 30, 10, 0, tzinfo=KST)
    upcoming = targets(now)
    assert upcoming[0] == dt.datetime(2026, 12, 7, 9, 5, tzinfo=KST)
    assert upcoming[-1] == dt.datetime(2027, 1, 25, 9, 5, tzinfo=KST)
    assert all(t.weekday() == 0 and t.time() == dt.time(9, 5) for t in upcoming)
    assert targets(now.replace(hour=8))[0].date() == now.date()
    assert targets(now.replace(hour=9, minute=4))[0].date() == dt.date(2026, 12, 7)
    assert '2026.11.30(월) – 12.06(일)' in notice_text(upcoming[0].date())
    assert '2025.12.29(월) – 01.04(일)' in notice_text(dt.date(2026, 1, 5))
    assert same_notice(notice_text(now.date()).replace('🔗', ':link:'), notice_text(now.date()))
    assert GROUP in notice_text(now.date()) and '<@' not in notice_text(now.date())
    cfg = {'team_id': 'TEST', 'bot_user_id': 'BOT', 'core_channel_ids': [CHANNEL]}
    env = {'BOARD_CONFIG': json.dumps(cfg), 'GITHUB_EVENT_NAME': 'workflow_dispatch', 'REMINDER_REGISTER': 'true'}
    rows, writes = [], []
    def fake(method, params=None, write=False):
        if method == 'auth.test': return {'team_id': 'TEST', 'user_id': 'BOT'}
        if method == 'chat.scheduledMessages.list': return {'scheduled_messages': copy.deepcopy(rows)}
        if method == 'conversations.history': return {'messages': []}
        assert method == 'chat.scheduleMessage' and write
        assert 'metadata' not in params
        writes.append(params)
        ident = 'Q' + str(len(rows) + 1)
        rows.append({'id': ident, 'channel_id': CHANNEL, 'post_at': params['post_at'], 'text': params['text'].replace('🔗', ':link:')})
        return {'channel': CHANNEL, 'post_at': params['post_at'], 'scheduled_message_id': ident}
    with patch.dict(os.environ, env), patch(__name__ + '.api', side_effect=fake):
        quiet_run(now, clock=lambda: now)
        assert len(rows) == len(writes) == 8
        quiet_run(now, clock=lambda: now)
        assert len(writes) == 8, 'repeated registration must create no duplicates'
        saved = copy.deepcopy(rows)
        rows[0]['post_at'] += 60
        try: quiet_run(now, clock=lambda: now)
        except RuntimeError: pass
        else: raise AssertionError('wrong delivery time must fail closed')
        assert len(writes) == 8
        rows[:] = saved
        rows.append(copy.deepcopy(rows[0]))
        try: quiet_run(now, clock=lambda: now)
        except RuntimeError: pass
        else: raise AssertionError('duplicate receipts must fail closed')
        assert len(writes) == 8
        rows[:] = []
        with patch.dict(os.environ, {'REMINDER_REGISTER': ''}):
            quiet_run(now, clock=lambda: now)
        assert len(writes) == 8, 'manual preflight is read-only'
    # A write timeout may have been accepted by Slack: stop, never retry the write.
    attempted = []
    def uncertain(method, params=None, write=False):
        if write:
            attempted.append(method)
            raise RuntimeError('Uncertain outcome')
        return fake(method, params, write)
    rows[:] = []
    with patch.dict(os.environ, env), patch(__name__ + '.api', side_effect=uncertain):
        try: quiet_run(now, clock=lambda: now)
        except RuntimeError: pass
        else: raise AssertionError('uncertain write must stop')
        assert attempted == ['chat.scheduleMessage']
    print('PASS: Dates, 8-week coverage, repeated registration, emoji normalization, conflict guards, read-only mode and uncertain-write stop.')


if __name__ == '__main__':
    try:
        self_test() if '--self-test' in sys.argv else run()
    except Exception as error:
        message = str(error) if isinstance(error, RuntimeError) else 'Reservation maintenance failed; no private details logged.'
        print('STOP: ' + message + ' Inspect pending reservations before retrying.', file=sys.stderr)
        sys.exit(1)
