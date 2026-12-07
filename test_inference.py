import unittest
import board_weekly as b
class InferenceTests(unittest.TestCase):
 def test_names(self):
  directory=[{'id':'UA','name':'곽송아'},{'id':'UB','name':'오서진'}]
  for text, expected in [('담당자: 곽송아',True),('곽송아: PDP 제작',True),('참고: 곽송아',False),('cc. 곽송아',False),('곽송아 의견 참고',False),('곽송아연구소: 제작',False)]:
   with self.subTest(text=text):
    fact={'kind':'owner','actor':'UA','sourceId':'E1','quote':text}
    self.assertEqual(b.direct_role(fact,{'E1':{'text':text,'user':'UC'}},directory),expected)
 def test_chapters(self):
  for text,result in [('감사제 PDP 배너 제작',['온라인']),('패키지 카톤 수정',['오프라인']),('패키지와 PDP 제작',['공통']),('업무 협의',['확인 필요'])]:self.assertEqual(b.inferred_chapters(text),result)
 def test_dates(self):
  message={'ts':str(b.dt.datetime(2026,12,7,tzinfo=b.KST).timestamp())}
  for text,want in [('11/20 최종 제작 완료했습니다.','2026-11-20'),('어제 최종 제작 완료했습니다.','2026-12-06'),('최종 제작 완료했습니다.',''),('12/8까지 최종 제작 완료 예정입니다.',''),('11/20 최종 제작 완료, 12/1 수정 완료했습니다.','')]:
   with self.subTest(text=text):self.assertEqual(b.actual_completion_date(message,text),want)
 def test_digests(self):
  self.assertTrue(b.reference_digest('*곽송아* · 이번 주 4건 마무리 · :robot_face:\nPDP 제작'))
  self.assertFalse(b.reference_digest('곽송아: PDP 제작 요청드립니다.'))
