import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
import daily_catalog as d
import discovery_journal as j

T = 1797178000000


def page(seq, feed='recent', time=T, variant=0):
    row = ['NewLab/Model', 'a'*40, time, 5, 1, variant, 123]
    return dict(seq=seq, feed=feed, captured=time, payload=json.dumps([row]))


class Journal(unittest.TestCase):
    def test_paginated_resume(self):
        state = {'queue': {}}
        data = [page(i+1) for i in range(102)]
        seen = []
        def fetch(_, after, limit):
            return data[after:after+limit]
        j.replay(state, lambda rows, hot: seen.extend(rows), '', 101, fetch)
        self.assertEqual(state['journal_seq'], 101)
        j.replay(state, lambda rows, hot: seen.extend(rows), '', 101, fetch)
        self.assertEqual(len(seen), 102)
        self.assertEqual(seen[0]['sha'], 'a'*40)

    def test_gap_is_never_silently_ignored(self):
        with self.assertRaisesRegex(RuntimeError,'Missing journal page 1'):
            j.replay({'queue':{}}, None, '', 100, lambda *_:[page(3)])

    def test_trending_and_variants_survive_replay(self):
        state = {'queue': {}}
        def accept(rows, scores):
            d.remember(state, rows, set(), {}, {}, set(), scores)
        j.replay(state, accept, '', 10, lambda *_:[page(1,variant=1)])
        self.assertIn('newlab/model', state['queue'])
        j.replay(state, accept, '', 10, lambda *_:[page(2,'trending'),page(3,'trending',T+86400000)])
        self.assertEqual(state['queue']['newlab/model']['trend'],2)

    def test_cloud_review_does_not_poll_listing(self):
        state = {'queue':{},'seed_ids':[]}
        with patch.object(d,'scan_feeds',side_effect=AssertionError('polled listing')), \
             patch.object(j,'fetch_pages'), patch.object(j,'replay') as replay, \
             patch.object(d,'read',wraps=d.read), patch.object(d,'hydrate'), \
             patch.object(d,'baseline',return_value=({},{})), patch.object(d,'classify_queue'):
            state['seed_ids']=sorted(k for k,v in d.read(d.CAT/'_review/content-decisions.json').items() if v['decision']=='list')
            d.refresh(None,state,d.dt.datetime.now(d.UTC),10,10,'wrangler')
            replay.assert_called_once()
