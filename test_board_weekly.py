import contextlib
import datetime as dt
import io
import json
import os
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

import board_weekly as board


def stamp(day, hour=12):
    return format(dt.datetime(2026, 10, day, hour, tzinfo=board.KST).timestamp(), '.6f')


class BoardTests(unittest.TestCase):
    def test_repair_skips_redrafting_but_keeps_complete_independent_audit(self):
        repair={'failures':[{'sourceKey':self.key,'failure':'invalid due'}],'previous_items':[self.item]}
        with patch.object(board,'summarize_batch') as drafting,patch.object(board,'audit_with_repair',return_value=[self.item]) as audit:
            self.assertEqual(board.summarize(self.sources,[],self.cfg,self.period,repair),[self.item])
        drafting.assert_not_called()
        self.assertEqual(audit.call_args.args[0],self.sources)
        self.assertEqual(audit.call_args.args[-1],[self.item])

    def test_pdf_completion_cannot_hide_dated_followup(self):
        import copy
        source=copy.deepcopy(self.sources)
        source[self.key]['messages'].append({'evidence_id':'FOLLOW','ts':stamp(22),'user':'UTEST1',
            'text':'현재는 PDF로 먼저 공유드립니다. 관련 내용은 *11/23(월)에 추가로 공유*드리겠습니다.'})
        source[self.key]['current_ids'].append('FOLLOW')
        item=copy.deepcopy(self.item)
        review={'sourceReviews':[{'sourceKey':self.key,'items':[item],'exclusionReason':'','exclusionEvidenceId':''}]}
        with self.assertRaises(board.CoverageAuditError) as error:
            board.validate_source_reviews(review,source,self.cfg)
        self.assertTrue(any('requiredFollowup' in f for f in error.exception.failures))
        item['due']='2026-11-23';item['next']=['11/23 적용 방식 추가 공유'];item['evidenceIds'].append('FOLLOW')
        self.assertEqual(board.validate_source_reviews(review,source,self.cfg),[item])

    def test_audit_repairs_all_dispositions_without_duplicating_private_drafts(self):
        import copy
        second=copy.deepcopy(self.sources[self.key]);second_key=self.key+'-second'
        sources={**self.sources,second_key:second}
        bad={'sourceReviews':[{'sourceKey':key,'items':[],'exclusionReason':'참고 알림',
                              'exclusionEvidenceId':''} for key in sources]}
        with self.assertRaises(board.CoverageAuditError) as caught:
            board.validate_source_reviews(bad,sources)
        self.assertEqual(len(caught.exception.failures),2)
        output=io.StringIO()
        with patch.object(board,'summarize_batch',side_effect=[caught.exception,[]]) as model,contextlib.redirect_stdout(output):
            self.assertEqual(board.audit_with_repair(sources,[],self.cfg,self.period,None,[]),[])
        repair=model.call_args.args[4]
        self.assertEqual(len(repair['failures']),2)
        self.assertNotIn('previous_items',repair)
        self.assertNotIn('source_reviews',repair)
        self.assertNotIn(self.key,output.getvalue())
        self.assertIn('2 check(s)',output.getvalue())

    def test_unrepaired_audit_never_returns_a_partial_success(self):
        failure=board.CoverageAuditError([{'sourceKey':self.key,'failure':'missing anchor'}],{'sourceReviews':[]})
        with patch.object(board,'summarize_batch',side_effect=failure) as model,contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(board.CoverageAuditError):
                board.audit_with_repair(self.sources,[],self.cfg,self.period,None,[])
        self.assertEqual(model.call_count,3)

    def test_coverage_audit_rejects_unreviewed_cross_thread_and_invented_evidence(self):
        import copy
        result={'sourceReviews':[{'sourceKey':self.key,'items':[self.item],
                                 'exclusionReason':'','exclusionEvidenceId':''}]}
        self.assertEqual(board.validate_source_reviews(result,self.sources,self.cfg),[self.item])
        missing=copy.deepcopy(result);missing['sourceReviews']=[]
        cross=copy.deepcopy(result);cross['sourceReviews'][0]['items'][0]['sourceKey']='another-thread'
        invented=copy.deepcopy(result);invented['sourceReviews'][0]['items'][0]['evidenceIds']=['UNKNOWN']
        owner=copy.deepcopy(result);owner['sourceReviews'][0]['items'][0]['roleFacts']=[]
        for invalid in [missing,cross,invented,owner]:
            with self.subTest(invalid=invalid),self.assertRaises(board.Stop):
                board.validate_source_reviews(invalid,self.sources,self.cfg)

    def test_coverage_exclusion_resolves_anchor_from_real_source(self):
        review={'sourceKey':self.key,'items':[],'exclusionReason':'업무가 아닌 참고 안내','exclusionEvidenceId':'E1'}
        self.assertEqual(board.validate_source_reviews({'sourceReviews':[review]},self.sources),[])
        review['exclusionEvidenceId']='INVENTED'
        with self.assertRaises(board.Stop):
            board.validate_source_reviews({'sourceReviews':[review]},self.sources)
        review['exclusionEvidenceId']='E1'
        with self.assertRaises(board.Stop):
            board.validate_source_reviews({'sourceReviews':[review]},self.sources,self.cfg)

    def test_week_assignments_cannot_disappear_inside_one_summary(self):
        import copy
        self.sources[self.key]['messages'][0]['text']='3주차: <@UTEST1>\n4주차: <@UTEST2>'
        self.item.update(title='인스타그램 3주차',roleFacts=[{'kind':'owner','actor':'UTEST1','sourceId':'E1','quote':'3주차: <@UTEST1>'}])
        review={'sourceKey':self.key,'items':[self.item],'exclusionReason':'','exclusionEvidenceId':''}
        with self.assertRaises(board.CoverageAuditError) as caught:
            board.validate_source_reviews({'sourceReviews':[review]},self.sources,self.cfg)
        self.assertEqual(caught.exception.failures[0]['requiredAssignment'],
                         {'week':'4','actor':'UTEST2','sourceId':'E1'})
        self.assertNotIn('UTEST2',str(caught.exception))
        fourth=copy.deepcopy(self.item);fourth.update(title='인스타그램 4주차',owners=['UTEST2'],roleFacts=[
            {'kind':'owner','actor':'UTEST2','sourceId':'E1','quote':'4주차: <@UTEST2>'}])
        review['items'].append(fourth)
        self.assertEqual(len(board.validate_source_reviews({'sourceReviews':[review]},self.sources,self.cfg)),2)

    def test_required_week_assignments_use_latest_explicit_current_assignment(self):
        source={'messages':[
            {'evidence_id':'OLD','text':'4주차: <@UTEST1>'},
            {'evidence_id':'E1','text':'3주차: <@UTEST1>\n4주차: <@UTEST1>'},
            {'evidence_id':'E2','text':'4주차: <@UTEST2>'}], 'current_ids':['E1','E2']}
        self.assertEqual(board.required_week_assignments(source,self.cfg),[
            {'week':'3','actor':'UTEST1','sourceId':'E1'},
            {'week':'4','actor':'UTEST2','sourceId':'E2'}])

    def test_week_assignment_syntax_matches_owner_proofs_and_excludes_meeting_mentions(self):
        for text in ['4주차 - <@UTEST2>', '*4주차* : <@UTEST2>', '4주차 담당: <@UTEST2>', '4주차 <@UTEST2>']:
            source={'messages':[{'evidence_id':'E1','user':'UTEST0','text':text}], 'current_ids':['E1']}
            self.assertEqual(board.required_week_assignments(source,self.cfg),[
                {'week':'4','actor':'UTEST2','sourceId':'E1'}])
            self.assertTrue(board.owner_proof_catalog({'one':source},self.cfg))
        self.assertEqual(board.explicit_week_assignments('4주차 회의에서 <@UTEST2> 님께 질문했습니다.'),[])

    def test_explicit_cut_assignment_and_author_delivery_prove_ownership(self):
        messages={'E1':{'user':'UTEST0','text':'라이프스타일 컷: <@UTEST1>'},
                  'E2':{'user':'UTEST2','text':'배너 작업하여 전달드립니다.'}}
        for actor,eid,quote in [('UTEST1','E1',messages['E1']['text']),('UTEST2','E2',messages['E2']['text'])]:
            self.assertTrue(board.direct_role({'kind':'owner','actor':actor,'sourceId':eid,'quote':quote},messages))
        self.assertFalse(board.direct_role({'kind':'owner','actor':'UTEST1','sourceId':'E2','quote':messages['E2']['text']},messages))

    def test_summary_independent_audit_can_restore_an_omitted_assignment(self):
        import copy
        audited=copy.deepcopy(self.item)
        audited.pop('owners');audited['ownerProofIds']=['P1']
        audited['roleFacts']=[f for f in audited['roleFacts'] if f['kind']!='owner']
        def response(value):
            return {'status':'completed','output':[{'content':[{'type':'output_text','text':json.dumps(value)}]}]}
        with patch.dict(os.environ,{'OPENAI_API_KEY':'synthetic'}),patch.object(board,'http_json',side_effect=[
                response({'items':[]}),response({'items':[audited],'exclusionReason':'','exclusionEvidenceId':''})]) as request:
            items=board.summarize(self.sources,[],self.cfg,self.period)
        self.assertEqual(items[0]['owners'],self.item['owners']);self.assertEqual(request.call_count,2)
        self.assertTrue(board.direct_role(items[0]['roleFacts'][-1],{m['evidence_id']:m for m in self.sources[self.key]['messages']}))
        self.assertEqual(json.loads(request.call_args.args[2]['input'])['proposedItems'],[])
        schema=request.call_args.args[2]['text']['format']['schema']
        self.assertEqual(schema['required'],['items','exclusionReason','exclusionEvidenceId'])
        self.assertNotIn('itemIndexes',json.dumps(schema))

    def test_owner_proof_selection_preserves_exact_quotes_and_rejects_unknown_ids(self):
        import copy
        source={'messages':[{'evidence_id':'E1','user':'UTEST0','text':
            '3주차: <@UTEST1>\n4주차: <@UTEST2>\ncc <@UTEST3> 참고'}]}
        proofs=board.owner_proof_catalog({'one':source},self.cfg)
        self.assertEqual({f['actor'] for f in proofs.values()},{'UTEST1','UTEST2'})
        selected=next(k for k,f in proofs.items() if f['actor']=='UTEST2')
        item=copy.deepcopy(self.item);item.pop('owners');item['ownerProofIds']=[selected]
        result=board.resolve_owner_proofs({'items':[item]},proofs)['items'][0]
        self.assertEqual(result['owners'],['UTEST2'])
        self.assertEqual(result['roleFacts'][-1]['quote'],'4주차: <@UTEST2>')
        self.assertNotIn('ownerProofIds',result)
        item=copy.deepcopy(self.item);item['ownerProofIds']=['INVENTED']
        with self.assertRaises(board.Stop):board.resolve_owner_proofs({'items':[item]},proofs)

    def test_unassigned_choice_never_becomes_an_owner(self):
        import copy
        item=copy.deepcopy(self.item);item['ownerProofIds']=['UNASSIGNED']
        resolved=board.resolve_owner_proofs({'items':[item]}, {})['items'][0]
        self.assertEqual(resolved['owners'],[])
        self.assertFalse(any(f['kind']=='owner' for f in resolved['roleFacts']))

    def test_owner_choices_stay_closed_in_long_threads_and_duplicate_quotes_use_latest_anchor(self):
        source={'messages':[{'evidence_id':'E'+str(i),'user':'UTEST1',
            'text':'제가 배너 '+str(i)+' 작업합니다.'} for i in range(700)]}
        schema=board.coverage_schema({'one':source},[],self.cfg)
        fields=schema['properties']['items']['items']['properties']
        self.assertEqual(len(fields['ownerProofIds']['items']['enum']),701)
        self.assertIn('UNASSIGNED',fields['ownerProofIds']['items']['enum'])
        self.assertNotIn('enum',fields['evidenceIds']['items'])
        source['messages'][-1]['text']=source['messages'][0]['text']
        proofs=board.owner_proof_catalog({'one':source},self.cfg)
        self.assertEqual(len(proofs),699)
        self.assertEqual(proofs['P1']['sourceId'],'E699')

    def test_owner_proof_catalog_recovers_assignment_line_without_cc_context(self):
        source={'messages':[{'evidence_id':'E1','user':'UTEST0','text':
            '<@UTEST1> 배너 작업 부탁드립니다.\ncc <@UTEST2> 참고'},
            {'evidence_id':'E2','user':'UTEST2','text':'배너 작업하여 전달드립니다.'}]}
        proofs=board.owner_proof_catalog({'one':source},self.cfg)
        self.assertEqual({f['actor'] for f in proofs.values()},{'UTEST1','UTEST2'})
        self.assertTrue(all(board.direct_role(f,{m['evidence_id']:m for m in source['messages']}) for f in proofs.values()))

    def test_audits_are_isolated_and_evidence_ids_are_closed_per_thread(self):
        import copy
        other=copy.deepcopy(self.sources[self.key]);other_key='COTHER:'+stamp(13)
        for message in other['messages']:
            message['evidence_id']='OTHER-'+message['evidence_id']
        other['current_ids']=['OTHER-E1','OTHER-E2']
        sources={**self.sources,other_key:other}
        proposed=[self.item,{**self.item,'sourceKey':other_key}]
        calls=[]
        def check(one,active,cfg,period,repair,rows):
            key=next(iter(one));self.assertEqual(len(one),1)
            self.assertTrue(all(row['sourceKey']==key for row in rows))
            schema=board.coverage_schema(one,active,cfg)
            allowed=schema['properties']['items']['items']['properties']['evidenceIds']['items']['enum']
            self.assertEqual(allowed,[m['evidence_id'] for m in one[key]['messages']])
            calls.append(key);return rows
        with patch.object(board,'summarize_batch',return_value=proposed),patch.object(board,'audit_with_repair',side_effect=check),contextlib.redirect_stdout(io.StringIO()):
            result=board.summarize(sources,[],self.cfg,self.period)
        self.assertEqual(set(calls),set(sources));self.assertEqual(result,proposed)
        with self.assertRaises(board.Stop):board.coverage_schema(sources,[],self.cfg)

    def test_single_source_audit_schema_stays_below_enum_budget_for_long_threads(self):
        def count(value):
            if isinstance(value,dict):return len(value.get('enum',[]))+sum(count(v) for k,v in value.items() if k!='enum')
            if isinstance(value,list):return sum(count(v) for v in value)
            return 0
        for n in [100,200,700,1200]:
            source={'messages':[{'evidence_id':'E'+str(i)} for i in range(n)]}
            schema=board.coverage_schema({'one-thread':source},[],self.cfg)
            self.assertLess(count(schema),1000)
            self.assertEqual(schema['properties']['items']['items']['properties']['sourceKey']['enum'],['one-thread'])

    def test_summary_receives_corrected_link_and_full_current_baseline(self):
        baseline={'id':'existing','title':'합성 업무','owner':'수정 담당','localEdited':True,
                  'link':'https://example.slack.com/archives/CTEST/p1792722090384809',
                  'issue':'변경된 범위','next':'변경된 후속 작업','decision':'변경된 요청',
                  'due':'2026-11-04','dueNote':'합의 일정','reviewed':'yes'}
        response={'status':'completed','output':[{'content':[{'type':'output_text','text':'{"items":[]}'}]}]}
        with patch.dict(os.environ,{'OPENAI_API_KEY':'synthetic'}), patch.object(board,'http_json',return_value=response) as request:
            board.summarize_batch(self.sources,[baseline],self.cfg,self.period)
        existing=json.loads(request.call_args.args[2]['input'])['context']['existing'][0]
        self.assertEqual(existing,baseline)

    def test_unverifiable_row_does_not_block_valid_rows_or_invent_roles_dates_or_completion(self):
        import copy
        bad = copy.deepcopy(self.item)
        bad.update(title='확인할 별도 업무', evidenceIds=['UNKNOWN'], status='완료', progress='100')
        rows, review, deferred = board.reviewed_fallback([self.item, bad], self.sources, [], self.cfg, self.start, self.end)
        self.assertEqual((len(rows), review, deferred), (2, 1, 0))
        self.assertEqual(rows[0]['status'], '진행 중')
        self.assertEqual(rows[1]['status'], '확인 필요')
        self.assertEqual(rows[1]['owner'], '확인 필요')
        self.assertEqual(rows[1]['due'], '')
        self.assertEqual(rows[1]['progress'], '')
        self.assertEqual(rows[1]['evidence'][0]['ts'], stamp(16))
        self.assertEqual(rows[1]['sourceTaskId'], None)

    def test_old_only_row_is_deferred_without_fabricating_current_evidence(self):
        for m in self.sources[self.key]['messages']:
            m['ts'] = stamp(1)
        rows, review, deferred = board.reviewed_fallback([self.item], self.sources, [], self.cfg, self.start, self.end)
        self.assertEqual((rows, review, deferred), ([], 0, 1))

    def test_duplicate_draft_keeps_one_valid_row(self):
        rows, review, deferred = board.reviewed_fallback([self.item, self.item], self.sources, [], self.cfg, self.start, self.end)
        self.assertEqual((len(rows), review, deferred), (1, 0, 0))

    def test_large_source_pool_is_batched_without_omitting_or_splitting_threads(self):
        sources = {str(n): {'channel_id': 'CTEST', 'thread_ts': str(n), 'messages': [{'text': '가' * 70000}]}
                   for n in range(5)}
        batches = board.source_batches(sources, [], self.cfg, {'start':'2026-10-19','end':'2026-10-25'})
        self.assertGreater(len(batches), 1)
        self.assertEqual([k for b in batches for k in b], list(sources))
        self.assertTrue(all(source is sources[k] for b in batches for k, source in b.items()))
        with self.assertRaises(board.Stop):
            board.source_batches({'large': {'messages':[{'text':'가'*250000}]}}, [], self.cfg, {})

    def test_approved_recovery_is_explicit_date_bound_and_does_not_change_normal_manual_mode(self):
        now = dt.datetime(2026,10,26,9,15,tzinfo=board.KST)
        env = dict(GITHUB_EVENT_NAME='workflow_dispatch', BOARD_PHASE='recover', BOARD_ENABLED='true',
                   PUBLISH='true', BOARD_RECOVERY_DATE='2026-10-26')
        self.assertTrue(board.publication_enabled(env, now))
        self.assertFalse(board.publication_enabled(dict(env, BOARD_PHASE='validate'), now))
        self.assertFalse(board.publication_enabled(dict(env, BOARD_RECOVERY_DATE='2026-10-19'), now))
        self.assertFalse(board.publication_enabled(env, now.replace(hour=10)))
        with self.assertRaises(board.Stop):
            board.ensure_write_window(now, now.date())
        board.ensure_write_window(now, now.date(), recovery=True)
    def test_large_evidence_pool_stays_below_structured_output_enum_limit(self):
        source={'messages':[{'evidence_id':'E'+str(n)} for n in range(1200)]}
        schema=board.board_schema({'synthetic-thread':source},[],self.cfg)
        def enum_count(value):
            if isinstance(value,dict):
                return len(value.get('enum',[]))+sum(enum_count(v) for k,v in value.items() if k!='enum')
            if isinstance(value,list):
                return sum(enum_count(v) for v in value)
            return 0
        self.assertLess(enum_count(schema),1000)

    def test_slack_rate_spacing_is_preserved_per_method(self):
        slack = board.Slack('synthetic', 'user')
        with patch.object(board, 'http_json', return_value={'ok':True}), \
                patch.object(board.time, 'monotonic', return_value=10.0), \
                patch.object(board.time, 'sleep') as sleep:
            slack.call('conversations.info', {'channel':'CTEST'})
            slack.call('conversations.history', {'channel':'CTEST'})
            slack.call('conversations.history', {'channel':'CTEST'})
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0, 0, 1.3])

    def test_workboard_uses_the_approved_automation_identity_header(self):
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value.read.return_value = b'{"ok":true}'
        with patch.object(board.urllib.request, 'build_opener', return_value=opener):
            board.http_json('https://example.workers.dev/api/status', 'synthetic', service='Workboard')
            self.assertEqual(opener.open.call_args.args[0].get_header('User-agent'),
                             'AGL-Design-Workboard-Automation/1.0')
            board.http_json('https://slack.com/api/auth.test', 'synthetic', service='Slack')
            self.assertIsNone(opener.open.call_args.args[0].get_header('User-agent'))

    def test_workboard_diagnostics_expose_only_safe_fixed_codes(self):
        for raw, expected in [(b'error code: 1010\n', 'cloudflare_edge_1010'),
                              (b'{"error":"automation_identity_denied"}', 'automation_identity_denied'),
                              (b'{"error":"PRIVATE_SOURCE_CANARY"}', 'unclassified_rejection'),
                              (b'PRIVATE_SOURCE_CANARY', 'unclassified_rejection')]:
            error = urllib.error.HTTPError('https://example.invalid', 403, 'Denied', {}, io.BytesIO(raw))
            self.assertEqual(board.workboard_error_code(error), expected)

    def setUp(self):
        self.cfg = {'team_id': 'TTEST', 'bot_user_id': 'UBOT', 'workspace_url': 'https://example.slack.com',
            'core_channel_ids': ['CTEST'], 'notice_channel_id': 'CTEST', 'group_id': 'SGROUP',
            'designers': [{'id': 'UTEST' + str(i), 'name': '테스트 담당자 ' + str(i), 'aliases': []} for i in range(8)],
            'collaborators': [{'id': 'UCOLLAB', 'name': '테스트 협업자'}], 'project_keywords': [],
            'excluded_user_ids': [], 'excluded_channel_patterns': []}
        self.now = dt.datetime(2026, 10, 19, 8, tzinfo=board.KST)
        self.period, self.start, self.end, self.monday = board.report_period(self.now)
        self.key = 'CTEST:' + stamp(13)
        self.sources = {self.key: {'channel_id': 'CTEST', 'thread_ts': stamp(13),
            'messages': [{'evidence_id': 'E1', 'ts': stamp(13), 'user': 'UTEST0',
                          'text': '<@UTEST1> 배너 제작 부탁드립니다. 10/16 마감입니다.'},
                         {'evidence_id': 'E2', 'ts': stamp(16), 'user': 'UTEST1',
                          'text': '제가 배너 제작을 진행했습니다. 진행률 80%입니다.'}], 'current_ids': ['E1', 'E2']}}
        self.item = {'title': '합성 배너 업무', 'sourceTaskId': '', 'sourceKey': self.key,
            'owners': ['UTEST1'], 'requester': 'UTEST0', 'collaborators': [], 'chapters': ['온라인'],
            'status': '진행 중', 'progress': '', 'due': '2026-10-16', 'dueNote': '',
            'issue': ['배너 제작 진행'], 'next': ['검토 요청'], 'decision': [], 'evidenceIds': ['E1', 'E2'],
            'roleFacts': [{'kind': 'owner', 'actor': 'UTEST1', 'sourceId': 'E1',
                           'quote': '<@UTEST1> 배너 제작 부탁드립니다.'},
                          {'kind': 'requester', 'actor': 'UTEST0', 'sourceId': 'E1',
                           'quote': '<@UTEST1> 배너 제작 부탁드립니다.'}],
            'completionFact': {'sourceId': '', 'quote': ''}, 'progressFact': {'sourceId': '', 'quote': ''}}

    def payload(self, active=None):
        return board.task_payloads([self.item], self.sources, active or [], self.cfg, self.start, self.end)[0]

    def test_followup_date_belongs_to_the_same_action_not_another_deadline(self):
        source = {'current_ids': ['E1'], 'messages': [{'evidence_id': 'E1', 'ts': stamp(16),
                  'text': '차주 월요일(10/19)에는 출고될 수 있도록 금일 중으로 자료를 공유드리겠습니다.'}]}
        self.assertEqual(board.required_followups(source), [])
        source['messages'][0]['text'] = '12월 1주차이며 자료는 확정 시 공유드리겠습니다.'
        self.assertEqual(board.required_followups(source), [], 'week number is not a calendar day')
        source['messages'][0]['text'] = '10/19 기획안 공유 → 10/21 제작 착수 예정'
        self.assertEqual(board.required_followups(source), [], 'different actions across an arrow cannot become a promise')
        source['messages'][0]['text'] = '10/19(월)에 추가 공유드리겠습니다.'
        self.assertEqual(board.required_followups(source)[0]['day'], 19)
        source['messages'][0]['text'] = '10/16 금일 중 자료를 공유드리겠습니다.'
        self.assertEqual(board.required_followups(source)[0]['day'], 16)
        source['messages'][0]['text'] = '10/17 내일 중 자료를 전달드리겠습니다.'
        self.assertEqual(board.required_followups(source)[0]['day'], 17)

    def test_followup_dates_support_korean_and_numeric_formats(self):
        import copy
        sources = copy.deepcopy(self.sources)
        source = sources[self.key]
        source['messages'][1]['text'] = '11/23(월)에 추가 공유드리겠습니다.'
        item = copy.deepcopy(self.item)
        item['next'] = ['11월 23일 추가 공유']
        result = {'sourceReviews': [{'sourceKey': self.key, 'items': [item],
                  'exclusionReason': '', 'exclusionEvidenceId': ''}]}
        for value in ['11월 23일 추가 공유', '2026년 11월 23일 추가 공유', '11. 23. 추가 공유', '2026-11-23 추가 공유']:
            item['next'] = [value]
            self.assertEqual(board.validate_source_reviews(result, sources), [item])
        item['next'] = ['11월 24일 추가 공유']
        with self.assertRaises(board.CoverageAuditError):
            board.validate_source_reviews(result, sources)
        source['messages'][1]['text'] = '11월 23일에 추가 공유드리겠습니다.'
        self.assertEqual(board.required_followups(source)[0]['day'], 23)
        item['next'] = ['11월 23일 추가 공유']
        item['evidenceIds'] = ['E1']
        with self.assertRaises(board.CoverageAuditError):
            board.validate_source_reviews(result, sources)

    def test_large_human_rename_uses_history_without_model_id(self):
        old = {'id': 'saved', 'title': '브랜드 경험 개선안', 'localEdited': True,
               'link': self.cfg['workspace_url'] + '/archives/CTEST/p' + stamp(13).replace('.', ''),
               'identityHistory': [{'title': self.item['title'], 'issue': '이전 내용'}]}
        row = self.payload([old])
        self.assertEqual(row['sourceTaskId'], 'saved')
        self.assertEqual(row['title'], old['title'])
        self.assertEqual(board.baseline_context([old])[0]['identityHistory'], old['identityHistory'])
        old['id'] = 'other'
        duplicate = dict(old, id='saved')
        rows = board.task_payloads([self.item], self.sources, [old, duplicate], self.cfg, self.start, self.end)
        self.assertIsNone(rows[0]['sourceTaskId'], 'ambiguous history must not choose either task')

    def test_separate_scope_requires_exact_current_source_quote(self):
        import copy
        sources = copy.deepcopy(self.sources)
        sources[self.key]['messages'][1]['text'] += ' 별도 패키지 신규 제작 부탁드립니다.'
        item = dict(self.item, title='신규 패키지', newTaskLabel='패키지',
                    newTaskFact={'sourceId': 'E2', 'quote': '별도 패키지 신규 제작 부탁드립니다.'})
        old = {'id': 'saved', 'title': '브랜드 배너',
               'link': self.cfg['workspace_url'] + '/archives/CTEST/p' + stamp(13).replace('.', '')}
        def build():
            return board.task_payloads([item], sources, [old], self.cfg, self.start, self.end)[0]
        self.assertEqual(build()['newTaskProof']['ts'], stamp(16))
        item['newTaskFact']['quote'] = '별도 패키지 신규 제작해주세요.'
        self.assertNotIn('newTaskProof', build(), 'invented quotation cannot authorize a new row')
        item['newTaskFact']['quote'] = '별도 패키지 신규 제작 부탁드립니다.'
        old['identityHistory'] = [{'title': '기존 패키지'}]
        self.assertNotIn('newTaskProof', build(), 'renamed scope is not a separate deliverable')

    def test_previous_monday_0900_through_sunday_fractional_second(self):
        self.assertEqual(self.period, {'start': '2026-10-12', 'end': '2026-10-18'})
        self.assertEqual(self.start, dt.datetime(2026, 10, 12, 9, tzinfo=board.KST))
        self.assertEqual(self.end, dt.datetime(2026, 10, 19, tzinfo=board.KST))
        for now in (self.now, self.now + dt.timedelta(days=1)):
            self.assertEqual(board.report_period(now)[0], self.period)
        last = self.end.timestamp() - 0.1
        self.sources[self.key]['messages'][1]['ts'] = format(last, '.6f')
        self.payload()
        self.sources[self.key]['messages'][1]['ts'] = format(self.end.timestamp(), '.6f')
        self.item['evidenceIds'] = ['E2']
        with self.assertRaises(board.Stop):
            self.payload()

    def test_old_context_is_not_current_evidence_but_does_not_invalidate_current_citation(self):
        self.sources[self.key]['messages'][1]['ts'] = stamp(1)
        result = self.payload()
        self.assertEqual(len(result['evidence']), 1)
        self.assertEqual(result['evidence'][0]['ts'], self.sources[self.key]['messages'][0]['ts'])
        self.item['evidenceIds'] = ['E2']
        with self.assertRaises(board.Stop):
            self.payload()

    def test_manual_never_publishes_even_with_flags_true(self):
        for event in ('workflow_dispatch', 'push', ''):
            self.assertFalse(board.publication_enabled({'GITHUB_EVENT_NAME': event, 'BOARD_ENABLED': 'true', 'PUBLISH': 'true'}))
        self.assertTrue(board.publication_enabled({'GITHUB_EVENT_NAME': 'schedule', 'BOARD_ENABLED': 'true', 'PUBLISH': 'true'}))
        self.assertFalse(board.publication_enabled({'GITHUB_EVENT_NAME': 'schedule', 'PUBLISH': 'true'}))
        api = board.BoardAPI('https://example.workers.dev', publish=False)
        with patch.object(api, 'token') as token:
            for operation in ('commit', 'notice-intent', 'notice-result'):
                with self.assertRaises(board.Stop):
                    api.call(operation, {})
            token.assert_not_called()

    def test_notice_keeps_configured_group_and_person_mentions(self):
        mentions = '<!subteam^SGROUP> <@UREVIEWER> <@UCEO>'
        with patch.dict(board.os.environ, {'SLACK_GROUP_MENTION': mentions}):
            text = board.notice_text(self.cfg, self.period, 'https://example.workers.dev')
        self.assertEqual(text.count('<!subteam^SGROUP>'), 1)
        self.assertEqual(text.count('<@UREVIEWER>'), 1)
        self.assertEqual(text.count('<@UCEO>'), 1)
        self.assertTrue(text.startswith('*[디자인팀 주간 업무 보고] 담당별 업무 현황 대시보드 점검 안내*\n<!subteam^SGROUP>'))
        self.assertIn('• *수정 기한:* 금일 10:00 전까지', text)
        self.assertIn('|담당별 업무 현황 대시보드 바로가기>', text)

    def test_draft_repair_identifies_all_bad_rows_and_cross_row_duplicates(self):
        import copy
        wrong = copy.deepcopy(self.item)
        wrong['title'] = '연결 확인 대상'
        wrong['evidenceIds'] = ['UNKNOWN']
        tasks, failures = board.validate_draft([self.item, wrong, self.item], self.sources, [], self.cfg, self.start, self.end)
        self.assertEqual(len(tasks), 1)
        self.assertEqual([f['item_index'] for f in failures], [1, 2])
        self.assertIn('another source', failures[0]['failure'])
        self.assertIn('Duplicate', failures[1]['failure'])

    def test_time_cutoffs_prevent_late_writes_and_wrong_day(self):
        board.ensure_write_window(self.now, self.monday)
        for now in (self.now.replace(hour=8, minute=30), self.now.replace(hour=7, minute=29), self.now + dt.timedelta(days=1)):
            with self.assertRaises(board.Stop):
                board.ensure_write_window(now, self.monday)
        with self.assertRaises(board.Stop):
            board.report_period(self.now + dt.timedelta(days=1), True)

    def test_pagination_exhausts_all_pages_and_rejects_incomplete_or_repeated_cursor(self):
        slack = board.Slack('test', 'user')
        with patch.object(slack, 'call', side_effect=[{'messages': [1], 'response_metadata': {'next_cursor': 'next'}},
                                                    {'messages': [2]}]) as call:
            self.assertEqual(slack.pages('conversations.history', {'channel': 'CTEST'}), [1, 2])
            self.assertEqual(call.call_args.args[1]['cursor'], 'next')
            self.assertEqual(call.call_args.args[1]['limit'], 999)
        for responses in ([{'messages': [], 'has_more': True}],
                          [{'messages': [], 'response_metadata': {'next_cursor': 'same'}}] * 2):
            with patch.object(slack, 'call', side_effect=responses), self.assertRaises(board.Stop):
                slack.pages('conversations.history', {})
        with patch.object(slack, 'call', return_value={'messages': [], 'response_metadata': {'next_cursor': 'next'}}), self.assertRaises(board.Stop):
            slack.pages('conversations.history', {}, max_pages=1)

    def test_user_collection_methods_and_dm_sources_are_blocked(self):
        slack = board.Slack('test', 'user')
        with patch.object(board, 'http_json') as http:
            for method in ('search.all', 'search.messages', 'conversations.open', 'users.conversations'):
                with self.assertRaises(board.Stop):
                    slack.call(method)
            with self.assertRaises(board.Stop):
                slack.call('chat.scheduleMessage', {}, write=True)
            http.assert_not_called()
        for info in ({'id': 'DTEST', 'is_im': True}, {'id': 'GTEST', 'is_mpim': True},
                     {'id': 'GTEST', 'is_private': True}):
            with self.assertRaises(board.Stop):
                board.check_channel(info)
        self.assertEqual(board.check_channel({'id': 'CTEST', 'is_private': False}), 'public_channel')

    def test_all_public_roots_scanned_for_fresh_replies_then_relevance_filtered(self):
        slack = MagicMock()
        old = stamp(1)
        current = stamp(15)
        def pages(method, params, key='messages'):
            if method == 'conversations.list':
                self.assertEqual(params['types'], 'public_channel')
                return [{'id': 'CTEST'}, {'id': 'CPROJECT'}]
            if method == 'conversations.history':
                self.assertNotIn('oldest', params)
                return [{'ts': old, 'text': '오래된 디자인 요청', 'reply_count': 1, 'latest_reply': current}]
            return [{'ts': old, 'user': 'UOTHER', 'text': '오래된 배너 디자인 요청'},
                    {'ts': current, 'user': 'UTEST2', 'text': '제가 배너 제작을 진행했습니다.'}]
        slack.pages.side_effect = pages
        slack.call.side_effect = lambda method, params: {'channel': {'id': params['channel'], 'is_private': False}}
        sources, coverage = board.collect_sources(slack, self.cfg, {'tasks': [], 'activeTasks': []}, self.start, self.end)
        self.assertEqual(len(sources), 2)
        self.assertTrue(coverage['complete'])
        self.assertTrue(all(row['current_ids'] for row in sources.values()))
        self.assertTrue(all(len(row['messages']) == 2 for row in sources.values()))

    def test_reference_parsing_prefers_original_thread_and_supports_store_fields(self):
        task = {'link': 'https://example.slack.com/archives/CTEST/p' + stamp(15).replace('.', '')
                        + '?thread_ts=' + stamp(1) + '&cid=CTEST',
                'automationEvidence': [{'channelId': 'CTEST', 'ts': stamp(15)}]}
        self.assertEqual(board.source_references(task), {('CTEST', stamp(1))})

    def test_carried_reply_is_resolved_through_its_actual_root(self):
        slack = MagicMock()
        root, reply = stamp(1), stamp(15)
        def pages(method, params, key='messages'):
            if method == 'conversations.list':
                return [{'id':'CTEST'}]
            if method == 'conversations.history':
                self.assertNotIn('oldest',params)
                return [{'ts':root,'reply_count':1,'latest_reply':reply}]
            self.assertEqual(params['ts'],root)
            return [{'ts':root,'user':'UTEST0','text':'배너 제작 요청'},
                    {'ts':reply,'thread_ts':root,'user':'UTEST1','text':'제가 배너 제작을 진행했습니다.'}]
        slack.pages.side_effect=pages
        slack.call.return_value={'channel':{'id':'CTEST','is_private':False}}
        task={'id':'old','status':'진행 중','title':'배너','link':'https://example.slack.com/archives/CTEST/p'+reply.replace('.','')}
        sources,coverage=board.collect_sources(slack,self.cfg,{'activeTasks':[task]},self.start,self.end)
        self.assertTrue(coverage['complete'])
        self.assertIn(reply,sources['CTEST:'+root]['reference_aliases'])
        self.assertEqual(sum(call.args[0]=='conversations.replies' for call in slack.pages.call_args_list),1)

    def test_manual_snapshot_followups_after_period_are_not_reused_as_earlier_evidence(self):
        slack=MagicMock()
        slack.pages.side_effect=lambda method,params,key='messages': [{'id':'CTEST'}] if method=='conversations.list' else []
        slack.call.return_value={'channel':{'id':'CTEST','is_private':False}}
        task={'status':'진행 중','title':'배너','link':'https://example.slack.com/archives/CTEST/p'+stamp(19).replace('.','')}
        sources,coverage=board.collect_sources(slack,self.cfg,{'activeTasks':[task]},self.start,self.end)
        self.assertEqual(sources,{})
        self.assertEqual(coverage['referencesAfterCutoffExcluded'],1)
        self.assertTrue(coverage['complete'])
        self.assertFalse(any(call.args[0]=='conversations.replies' for call in slack.pages.call_args_list))
        task = {'sourceLinks': ['https://example.slack.com/archives/CTEST/p' + stamp(1).replace('.', '')]}
        self.assertEqual(board.source_references(task), {('CTEST', stamp(1))})

    def test_direct_assignments_work_but_cc_and_invented_quotes_become_unknown(self):
        self.assertEqual(self.payload()['owner'], '테스트 담당자 1')
        self.sources[self.key]['messages'][0]['text'] = 'cc <@UTEST1> 배너 제작 현황 참고'
        self.item['roleFacts'][0]['quote'] = 'cc <@UTEST1> 배너 제작 현황 참고'
        self.item['due'] = ''
        payload = self.payload()
        self.assertEqual(payload['owner'], '확인 필요')
        self.assertEqual(payload['requester'], '확인 필요')

    def test_collaborators_need_direct_source_proof(self):
        self.item['collaborators'] = ['UCOLLAB']
        self.assertEqual(self.payload()['collaborators'], '')
        self.sources[self.key]['messages'][1]['text'] = '<@UCOLLAB> 배너 제작 협업 부탁드립니다.'
        self.item['roleFacts'].append({'kind': 'collaborator', 'actor': 'UCOLLAB', 'sourceId': 'E2',
                                      'quote': '<@UCOLLAB> 배너 제작 협업 부탁드립니다.'})
        self.assertEqual(self.payload()['collaborators'], '테스트 협업자')

    def test_completion_must_be_current_and_not_cherry_pick_pending_approval(self):
        self.item['status'] = '완료'
        self.item['completionFact'] = {'sourceId': 'E2', 'quote': '전체 게시 완료했습니다.'}
        self.sources[self.key]['messages'][1]['text'] = '전체 게시 완료했습니다.'
        self.assertEqual(self.payload()['status'], '완료')
        self.sources[self.key]['messages'][1]['text'] = '전체 게시 완료했습니다. 승인 대기'
        self.assertEqual(self.payload()['status'], '확인 필요')
        self.assertIn('확인 필요', self.payload()['verification'])
        self.sources[self.key]['messages'][1]['text'] = '전체 게시 완료했습니다.'
        self.sources[self.key]['messages'][1]['ts'] = stamp(1)
        self.item['evidenceIds'] = ['E1']
        self.assertEqual(self.payload()['status'], '확인 필요')

    def test_progress_cannot_be_inferred(self):
        self.item['progress'] = '80'
        self.assertEqual(self.payload()['progress'], '')
        self.item['progressFact'] = {'sourceId': 'E2', 'quote': '진행률 80%입니다.'}
        self.assertEqual(self.payload()['progress'], '80')
        self.item['progress'] = '90'
        self.assertEqual(self.payload()['progress'], '')

    def test_unevidenced_due_is_blank_and_marked_for_review(self):
        self.item['due'] = '2026-10-31'
        result = self.payload()
        self.assertEqual(result['due'], '')
        self.assertIn('확인 필요', result['dueNote'])

    def test_ambiguous_completion_and_date_do_not_block_board_draft(self):
        self.item.update(status='완료', progress='100',
                         completionFact={'sourceId': '', 'quote': ''})
        for due in ('확인 필요', '2026-02-30', '2026-10-31'):
            with self.subTest(due=due):
                self.item['due'] = due
                tasks, failures = board.validate_draft(
                    [self.item], self.sources, [], self.cfg, self.start, self.end)
                self.assertEqual(failures, [])
                self.assertEqual(len(tasks), 1)
                self.assertEqual(tasks[0]['status'], '확인 필요')
                self.assertEqual(tasks[0]['progress'], '')
                self.assertEqual(tasks[0]['due'], '')
                self.assertIn('확인 필요', tasks[0]['dueNote'])
                self.assertIn('전체 완료의 명시적 근거', tasks[0]['verification'])
                self.assertEqual(len(tasks[0]['evidence']), 2)

    def test_undated_completion_does_not_invent_a_completion_date(self):
        self.item.update(status='완료', completionFact={
            'sourceId': 'E2', 'quote': '전체 게시 완료했습니다.'})
        self.sources[self.key]['messages'][1]['text'] = '전체 게시 완료했습니다.'
        tasks, failures = board.validate_draft(
            [self.item], self.sources, [], self.cfg, self.start, self.end)
        self.assertEqual(failures, [])
        self.assertEqual(tasks[0]['status'], '완료')
        self.assertNotIn('completedDate', tasks[0])
        self.assertNotIn('completed_date', tasks[0])

    def test_ambiguous_fields_do_not_bypass_unknown_source_evidence(self):
        self.item.update(status='완료', due='확인 필요', evidenceIds=['UNKNOWN'])
        tasks, failures = board.validate_draft(
            [self.item], self.sources, [], self.cfg, self.start, self.end)
        self.assertEqual(tasks, [])
        self.assertEqual(len(failures), 1)
        self.assertIn('another source', failures[0]['failure'])

    def test_newer_pending_stage_clears_completion_and_unsupported_progress(self):
        self.item.update(status='완료', progress='100', completionFact={'sourceId':'E1','quote':'전체 게시 완료했습니다.'})
        self.sources[self.key]['messages'][0]['text'] = '전체 게시 완료했습니다.'
        self.sources[self.key]['messages'][1]['text'] = '승인 대기'
        result = self.payload()
        self.assertEqual(result['status'], '확인 필요')
        self.assertEqual(result['progress'], '')

    def test_design_delivery_does_not_require_downstream_product_setting(self):
        text = '최종 수정 완료하여 HTML 전달드립니다. 상품 셋팅 확인 부탁드립니다.'
        self.item.update(status='완료', completionScope='design',
                         completionFact={'sourceId':'E2', 'quote':text})
        self.sources[self.key]['messages'][1]['text'] = text
        self.assertEqual(self.payload()['status'], '완료')
        self.sources[self.key]['messages'][1]['text'] += ' 디자인 수정 대기'
        self.assertEqual(self.payload()['status'], '확인 필요')

    def test_joint_assignment_by_verified_name(self):
        messages = {'E1':dict(user='UALPHA', text='저와 가람님 함께 진행하겠습니다.')}
        directory = [dict(id='UALPHA',name='이하루'),dict(id='UBETA',name='김가람')]
        for actor in ('UALPHA','UBETA'):
            fact = dict(kind='owner',actor=actor,sourceId='E1',quote=messages['E1']['text'])
            self.assertTrue(board.direct_role(fact,messages,directory))

    def test_existing_task_matching_repairs_bad_links_without_creating_duplicates(self):
        self.item['sourceTaskId'] = 'old-task'
        old = {'id': 'old-task', 'title': self.item['title'], 'link': 'https://example.slack.com/archives/CTEST/p' + stamp(13).replace('.', '')}
        self.assertEqual(self.payload([old])['sourceTaskId'], 'old-task')
        old['link'] = 'https://example.slack.com/archives/CTEST/p' + stamp(1).replace('.', '')
        with self.assertRaises(board.Stop):
            self.payload([old])
        rows, review, deferred = board.reviewed_fallback([self.item], self.sources, [old], self.cfg, self.start, self.end)
        self.assertEqual((rows, review, deferred), ([], 0, 1))
        old['link'] = 'https://example.slack.com/archives/CTEST/p' + stamp(13).replace('.', '')
        self.item['title'] = '별개의 새 산출물'
        with self.assertRaises(board.Stop):
            self.payload([old])

    def test_same_deliverable_rename_keeps_canonical_title_and_existing_id(self):
        old = {'id':'old-task', 'title':'합성 배너 업무', 'link':'https://example.slack.com/archives/CTEST/p'+stamp(13).replace('.','')}
        self.item.update(sourceTaskId='old-task', title='합성 배너 업무 수정·배포')
        row=self.payload([old])
        self.assertEqual(row['sourceTaskId'], 'old-task')
        self.assertEqual(row['title'], old['title'])
        self.item.update(sourceTaskId='', title=old['title'])
        self.assertEqual(self.payload([old])['sourceTaskId'], 'old-task')
        self.assertFalse(board.same_deliverable_title('SNS 11월 1주차 제작', 'SNS 11월 2주차 제작'))
        self.assertFalse(board.same_deliverable_title('합성 배너 디자인', '합성 썸네일 디자인'))

    def test_concise_fields_and_sensitive_sources(self):
        self.item['issue'] = ['첫 항목', '둘째 항목', '셋째 항목', '넷째 항목']
        with self.assertRaises(board.Stop):
            self.payload()
        self.assertFalse(board.visible_message({'text': 'API_KEY=private-value', 'user': 'UTEST1'}, self.cfg))
        self.assertFalse(board.visible_message({'text': '휴가 신청합니다.', 'user': 'UTEST1'}, self.cfg))
        self.assertFalse(board.visible_message({'text': '디자인 업무', 'bot_id': 'BBOT'}, self.cfg))

    def test_weekly_status_recap_is_not_a_new_task_source(self):
        recap = '#브랜드 디자인챕터 주간 업무 진행 현황 - <@UCEO>\n전주 11/16~11/20 | 금주 11/23~11/27\n① 샘플 패키지 검수·확인 대기'
        self.assertFalse(board.visible_message({'text': recap, 'user': 'UTEST1'}, self.cfg))
        self.assertFalse(board.visible_message({'text': '** #브랜드 디자인 챕터 주간 업무 진행 현황 | 금주 계획', 'user': 'UTEST1'}, self.cfg))
        self.assertTrue(board.visible_message({'text': '샘플 패키지 검수 요청', 'user': 'UTEST1'}, self.cfg))
        self.assertTrue(board.visible_message({'text': '아래 주간 업무 진행 현황을 참고해 패키지 시안을 수정해 주세요.', 'user': 'UTEST1'}, self.cfg))

    def test_meeting_recaps_not_individual_requests(self):
        for text in ['<@UTEST1> (cc. <@UTEST2>)\n마케팅 챕터 주간업무 (12월 21일 주차) 계획 공유드립니다.',
                     ':mega: *마케팅 챕터 주간회의 공유 (1월 4일 주차)*',
                     '#(공유) 12월 마지막주 주간회의 미참석에 따른 업무 공유',
                     '#(공유) 대시보드 회의·마케팅챕터 주간회의 정리']:
            self.assertTrue(board.weekly_digest(text))
        for text in ['마케팅 챕터 주간회의용 배너 디자인 요청', '마케팅 챕터 신제품 패키지 제작 요청',
                     '마케팅 챕터 주간회의에서 논의한 시안 수정 요청']:
            self.assertFalse(board.weekly_digest(text))

    def test_board_roster_excludes_old_config_members(self):
        keep = self.cfg['designers'][0]
        filtered = board.current_team(self.cfg, {'teamRoster': [keep['name']]})
        self.assertEqual(filtered['designers'], [keep])
        self.assertEqual(len(self.cfg['designers']), 8)

    def test_dated_weekly_status_recaps_are_excluded(self):
        for heading in [
            '#(공유) 브랜드 디자인챕터 12월 4주차 주간 업무 - <@UCEO>',
            '**#(공유) 브랜드 디자인챕터 12월 4주차 주간 업무**',
            '#[공유] 브랜드 디자인 챕터 2027년 1월 1주차 주간업무',
            '#브랜드 디자인챕터 3월 2주차 주간 업무',
            '*#브랜드 디자인챕터 11월 5주차 주간 업무 진행 현황*',
            '#브랜드 디자인 챕터 2026년 12월 1주차 주간 업무 진행 현황',
            '** #브랜드 디자인챕터 12월 주간 업무 진행 현황 | 금주 계획',
            '#브랜드 디자인챕터 5주차 주간 업무 진행 현황',
        ]:
            with self.subTest(heading=heading):
                self.assertFalse(board.visible_message({'text': heading + '\n패키지 디자인 제작', 'user': 'UTEST1'}, self.cfg))
        self.assertTrue(board.visible_message({'text': '#브랜드 디자인챕터 주간 업무 배너 제작 요청', 'user': 'UTEST1'}, self.cfg))
        self.assertTrue(board.visible_message({'text': '패키지 디자인 요청\n#브랜드 디자인챕터 11월 5주차 주간 업무 진행 현황 참고', 'user': 'UTEST1'}, self.cfg))

    def test_weekly_status_thread_replies_are_not_collected_as_new_tasks(self):
        slack = MagicMock()
        root, reply = stamp(1), stamp(15)
        recap = '#(공유) 브랜드 디자인챕터 12월 4주차 주간 업무 - <@UCEO>'
        def pages(method, params, key='messages'):
            if method == 'conversations.list':
                return [{'id': 'CTEST'}]
            if method == 'conversations.history':
                return [{'ts': root, 'user': 'UTEST1', 'text': recap,
                         'reply_count': 1, 'latest_reply': reply}]
            return [{'ts': root, 'user': 'UTEST1', 'text': recap},
                    {'ts': reply, 'thread_ts': root, 'user': 'UTEST2',
                     'text': '패키지 디자인 수정을 진행하겠습니다.'}]
        slack.pages.side_effect = pages
        slack.call.return_value = {'channel': {'id': 'CTEST', 'is_private': False}}
        sources, coverage = board.collect_sources(
            slack, self.cfg, {'activeTasks': []}, self.start, self.end)
        self.assertEqual(sources, {})
        self.assertEqual(coverage['threadCount'], 0)

    def notice_state(self, state='none'):
        return {'status': 'committed', 'runId': '123', 'period': self.period, 'notice': {'state': state}}

    def notice_clients(self):
        api = MagicMock()
        api.base = 'https://example.workers.dev'
        api.call.return_value = {'shouldSend': True}
        bot = MagicMock()
        bot.pages.return_value = []
        bot.call.return_value = {'ok': True, 'scheduled_message_id': 'QTEST', 'channel': 'CTEST',
                                'post_at': int(self.now.replace(hour=9).timestamp())}
        return api, bot

    @patch.dict(os.environ, {'GITHUB_RUN_ID': '456'})
    def test_notice_intent_precedes_slack_and_retry_execution_identity_is_separate(self):
        api, bot = self.notice_clients()
        calls = []
        api.call.side_effect = lambda operation, data: calls.append(operation) or {'shouldSend': True}
        receipt = bot.call.return_value
        bot.call.side_effect = lambda *args, **kwargs: calls.append(args[0]) or receipt
        self.assertEqual(board.schedule_notice(api, bot, self.cfg, self.notice_state(), self.monday, self.now), 'scheduled')
        self.assertEqual(calls, ['notice-intent', 'chat.scheduleMessage', 'notice-result'])
        for call in api.call.call_args_list:
            self.assertEqual(call.args[1]['runId'], '123')
            self.assertEqual(call.args[1]['executionRunId'], '456')
        self.assertNotIn('metadata', bot.call.call_args.args[1])

    @patch.dict(os.environ, {'GITHUB_RUN_ID': '456'})
    def test_notice_ambiguous_result_is_recorded_once_and_never_retried(self):
        api, bot = self.notice_clients()
        bot.call.side_effect = board.Stop('Uncertain')
        with self.assertRaises(board.Stop):
            board.schedule_notice(api, bot, self.cfg, self.notice_state(), self.monday, self.now)
        self.assertEqual(bot.call.call_count, 1)
        self.assertEqual(api.call.call_args.args[1]['outcome'], 'unknown')
        for state in ('pending', 'unknown', 'rejected'):
            api, bot = self.notice_clients()
            with self.assertRaises(board.Stop):
                board.schedule_notice(api, bot, self.cfg, self.notice_state(state), self.monday, self.now)
            bot.call.assert_not_called()
        api, bot = self.notice_clients()
        self.assertEqual(board.schedule_notice(api, bot, self.cfg, self.notice_state('accepted'), self.monday, self.now), 'already_accepted')
        bot.call.assert_not_called()

    @patch.dict(os.environ, {'GITHUB_RUN_ID': '456'})
    def test_existing_scheduled_receipt_is_reconciled_without_second_message(self):
        api, bot = self.notice_clients()
        text = board.notice_text(self.cfg, self.period, api.base)
        bot.pages.side_effect = [[{'id': 'QEXISTING', 'post_at': int(self.now.replace(hour=9).timestamp()), 'text': text}], []]
        self.assertEqual(board.schedule_notice(api, bot, self.cfg, self.notice_state(), self.monday, self.now), 'existing_receipt_recorded')
        bot.call.assert_not_called()
        self.assertEqual(api.call.call_args.args[1]['scheduledMessageId'], 'QEXISTING')

    @patch.dict(os.environ, {'GITHUB_RUN_ID': '456'})
    def test_posted_notice_and_time_cutoff_never_create_new_schedule(self):
        api, bot = self.notice_clients()
        text = board.notice_text(self.cfg, self.period, api.base)
        bot.pages.side_effect = [[], [{'ts': stamp(19, 7), 'text': text, 'user': 'UBOT'}]]
        with self.assertRaises(board.Stop):
            board.schedule_notice(api, bot, self.cfg, self.notice_state(), self.monday, self.now)
        api.call.assert_not_called()
        bot.call.assert_not_called()
        api, bot = self.notice_clients()
        with self.assertRaises(board.Stop):
            board.schedule_notice(api, bot, self.cfg, self.notice_state(), self.monday, self.now.replace(minute=58))
        api.call.assert_not_called()

    def test_preflight_needs_neither_user_token_nor_openai_and_logs_no_source(self):
        env = {'BOARD_CONFIG': json.dumps(self.cfg), 'WORKBOARD_URL': 'https://example.workers.dev',
               'SLACK_BOT_TOKEN': 'synthetic', 'BOARD_PHASE': 'preflight', 'GITHUB_EVENT_NAME': 'workflow_dispatch'}
        api = MagicMock()
        api.call.side_effect = [{'revision': 'rev', 'meta': {'defaultWeek': '2026-10-12'},
                                'tasks': [{'title': 'PRIVATE_SOURCE_CANARY'}], 'activeTasks': []},
                               {'status': 'not_found'}]
        bot = MagicMock()
        bot.call.side_effect = [{'team_id': 'TTEST', 'user_id': 'UBOT'}, {'ok': True, 'messages': [{'text': 'PRIVATE_SOURCE_CANARY'}]}]
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(board, 'BoardAPI', return_value=api), \
                patch.object(board, 'Slack', return_value=bot), patch.object(board, 'summarize') as model, \
                contextlib.redirect_stdout(output):
            board.execute(self.now)
        self.assertNotIn('PRIVATE_SOURCE_CANARY', output.getvalue())
        self.assertIn('Task total: 1', output.getvalue())
        self.assertEqual([c.args[0] for c in api.call.call_args_list], ['snapshot', 'status'])
        self.assertEqual([c.args[0] for c in bot.call.call_args_list], ['auth.test', 'conversations.history'])
        model.assert_not_called()

    def test_validate_manual_cannot_commit_even_with_true_publish_env(self):
        env = {'BOARD_CONFIG': json.dumps(self.cfg), 'WORKBOARD_URL': 'https://example.workers.dev',
            'SLACK_BOT_TOKEN': 'synthetic', 'SLACK_USER_TOKEN': 'synthetic-user', 'OPENAI_API_KEY': 'synthetic-api',
            'BOARD_PHASE': 'validate', 'GITHUB_EVENT_NAME': 'workflow_dispatch', 'BOARD_ENABLED': 'true', 'PUBLISH': 'true'}
        api = MagicMock()
        api.call.side_effect = [{'status': 'not_found'}, {'revision': 'r', 'tasks': [], 'activeTasks': []}]
        user, bot = MagicMock(), MagicMock()
        user.call.return_value = {'team_id': 'TTEST', 'user_id': 'UAUTH'}
        bot.call.return_value = {'team_id': 'TTEST', 'user_id': 'UBOT'}
        output = io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.object(board, 'BoardAPI', return_value=api) as ctor, \
                patch.object(board, 'Slack', side_effect=[bot, user]), \
                patch.object(board, 'collect_sources', return_value=(self.sources, {'complete': True})), \
                patch.object(board, 'summarize', return_value=[self.item]), contextlib.redirect_stdout(output):
            board.execute(self.now)
        self.assertFalse(ctor.call_args.args[1])
        self.assertEqual([c.args[0] for c in api.call.call_args_list], ['status', 'snapshot'])
        self.assertIn('no board or Slack writes', output.getvalue())

    def test_oidc_audience_and_redirect_guard(self):
        api = board.BoardAPI('https://example.workers.dev')
        env = {'ACTIONS_ID_TOKEN_REQUEST_URL': 'https://test.actions.githubusercontent.com/idtoken?x=1',
               'ACTIONS_ID_TOKEN_REQUEST_TOKEN': 'synthetic-token'}
        with patch.dict(os.environ, env), patch.object(board, 'http_json', return_value={'value': 'aaa.bbb.ccc'}) as request:
            self.assertEqual(api.token(), 'aaa.bbb.ccc')
            self.assertIn('audience=https%3A%2F%2Fexample.workers.dev%2Fautomation', request.call_args.args[0])
        req = board.urllib.request.Request('https://slack.com/api/auth.test')
        with self.assertRaises(urllib.error.HTTPError):
            board.NoRedirect().redirect_request(req, None, 302, '', {}, 'https://untrusted.example')

    def test_server_error_is_ambiguous_without_source_logging_or_write_retry(self):
        error = urllib.error.HTTPError('https://slack.com/api/chat.scheduleMessage', 500, 'PRIVATE_SOURCE_CANARY', {}, None)
        opener = MagicMock()
        opener.open.side_effect = error
        with patch.object(board.urllib.request, 'build_opener', return_value=opener), self.assertRaises(board.Stop) as stopped:
            board.http_json('https://slack.com/api/chat.scheduleMessage', 'synthetic', {'text': 'PRIVATE_SOURCE_CANARY'}, 'Slack')
        self.assertNotIsInstance(stopped.exception, board.Rejected)
        self.assertNotIn('PRIVATE_SOURCE_CANARY', str(stopped.exception))
        self.assertEqual(opener.open.call_count, 1)

    @patch.dict(os.environ, {'GITHUB_RUN_ID': '456'})
    def test_notice_cutoff_is_rechecked_after_slow_receipt_reads(self):
        api, bot = self.notice_clients()
        with patch.object(board.time, 'monotonic', side_effect=[0, 61]), self.assertRaises(board.Stop):
            board.schedule_notice(api, bot, self.cfg, self.notice_state(), self.monday, self.now.replace(minute=57))
        api.call.assert_not_called()
        bot.call.assert_not_called()


if __name__ == '__main__':
    unittest.main()
