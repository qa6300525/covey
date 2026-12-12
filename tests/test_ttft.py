import io
import json
import queue
import threading
import time
import unittest
from types import SimpleNamespace as NS

from support import make_job
from support.records import saved, state_dir
from support.cards import figures_line, panel_title, trace_panel
from covey.core.trace import ToolTrace
from covey.core.ttft import elapsed, codex_marker
from covey.app.clicks.interaction import Interaction
from covey.backends.codex.rpc import AppServer


class TTFTTests(unittest.TestCase):
    def test_only_valid_first_timing_is_frozen_and_persisted(self):
        trace=ToolTrace()
        for bad in [None, -1, True, float('nan'), float('inf')]:
            self.assertFalse(trace.accept('first_token', {'ttft_seconds':bad,'ttft_source':'codex_delta'}))
        self.assertTrue(trace.accept('first_token', {'ttft_seconds':0,'ttft_source':'codex_delta'}))
        self.assertFalse(trace.accept('first_token', {'ttft_seconds':30,'ttft_source':'codex_delta'}))
        trace.finish()
        restored=ToolTrace.restore(json.loads(json.dumps(trace.snapshot())))
        self.assertEqual(figures_line(restored.snapshot()), 'TTFT 0.00 秒')  # In 任务详情 once ended.
        ended = panel_title(trace_panel(ToolTrace.restore({'started_at':1,'ended_at':99}), False))
        self.assertEqual(ended, '执行过程 · 无执行记录')  # Nothing known, no second line; the time is on the status line.
        self.assertNotIn('TTFT', str(trace_panel(ToolTrace(), True)))  # The status line says 等待模型开始输出.
        self.assertEqual(figures_line({'started_at':1,'ended_at':99,'ttft_seconds':25.5,'ttft_source':'codex_item'}),
                         'TTFT 25.50 秒')

    def test_the_title_never_says_ttft(self):
        # Codex #832 read TTFT 等待首输出 after a command; the 2026-11-02 review moved every figure to 任务详情.
        def title(*events, running=True):
            trace=ToolTrace()
            for kind,data in events:trace.accept(kind,data)
            return panel_title(trace_panel(trace, running))
        note=('progress_note',{'id':'backend-retry','text':'模型请求重试中'})
        self.assertNotIn('TTFT',title(note))
        for output in [('token_usage',{'input_tokens':900,'output_tokens':1432}),
                       ('tool',{'id':'sleep','name':'bash','detail':'sleep 60','status':'running','started_at':time.time()}),
                       ('first_token',{'ttft_seconds':2.0,'ttft_source':'codex_delta'})]:
            self.assertNotIn('TTFT',title(note,output))
            self.assertNotIn('TTFT',title(output,running=False))

    def test_first_token_dispatch_does_not_reuse_lifecycle_latency(self):
        queued=[]
        app = NS(cards=NS(queue_trace=lambda *a:queued.append(a)))
        job=make_job(message_id='job',timings={'backend_requested':10,'first_output':10.01})
        state=state_dir(self)
        Interaction._dispatch_structured_event(app,NS(state_dir=state),job,'first_token',
            {'ttft_seconds':2.35,'ttft_source':'codex_delta'},None)
        self.assertEqual(saved(state,'job')['ttft_seconds'],2.35)
        self.assertEqual(len(queued),1)
        self.assertIn('TTFT 2.35 秒',figures_line(job.tool_trace.snapshot()))

    def test_codex_stream_reader_strips_content_and_ignores_status(self):
        rows=[{'method':m,'params':{'threadId':'root','turnId':'turn','delta':'PRIVATE_CONTENT'}} for m in
              ['item/agentMessage/delta','item/reasoning/textDelta','item/reasoning/summaryTextDelta']]
        self.assertIsNone(codex_marker({'method':'item/started','params':{'delta':'ignore'}}))
        self.assertIsNone(codex_marker({'method':'item/agentMessage/delta','params':{'delta':''}}))
        rpc=AppServer.__new__(AppServer)
        rpc.process=NS(stdout=io.StringIO('\n'.join(json.dumps(r) for r in rows)))
        rpc.events=queue.Queue();rpc.pending={};rpc.lock=threading.RLock()
        rpc._read()
        events=[]
        while not rpc.events.empty():events.append(rpc.events.get())
        self.assertEqual([r['method'] for r in events[:3]],['bridge/modelToken']*3)
        self.assertNotIn('PRIVATE_CONTENT',json.dumps(events))
        self.assertEqual(events[0]['params'],{'threadId':'root','turnId':'turn'})

    def test_an_impossible_first_response_timing_is_no_figure(self):
        # A backend's own half (MASO's: a missing first timing is not replaced by a later turn's) is its extension's test.
        for a,b,c in [(2,1,3),(1,4,3),(None,3,4),(1,float('nan'),4)]:
            self.assertIsNone(elapsed(a,b,c))


if __name__=='__main__':unittest.main()
