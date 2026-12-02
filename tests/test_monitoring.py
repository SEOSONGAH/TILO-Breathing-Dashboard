import unittest,time,json
from test_flow import FlowTests
class MonitoringTests(FlowTests):
 def test_display_reduction_preserves_peak(self):
  values=[0.0]*750;values[401]=10;values[402]=-8
  shown=self.c.display_wave(values)
  self.assertLessEqual(len(shown),300);self.assertEqual(max(shown),10);self.assertEqual(min(shown),-8);self.assertEqual(len(values),750)
 def test_countdown_and_completion_history(self):
  self.baseline();self.c.prepare_task();self.c.start_task(dict(participant_id='P001',task_type='mental',session_id='counter',planned_duration_s=180))
  self.c.started_at-=30;progress=self.c.task_progress();self.assertAlmostEqual(progress['remaining_s'],150,delta=1)
  self.c.task_event(dict(session_id='counter',type='response',trial_no=1));self.assertEqual(self.c.task_progress()['answered'],1)
  self.c.finish_task(dict(session_id='counter',end_reason='timeout',trials=[]))
  self.assertEqual(self.c.completed_sessions[-1]['status'],'completed');self.assertFalse(self.c.task_progress()['running'])
 def test_interrupted_not_counted_as_complete(self):
  self.c.remember_session(dict(participant='P001',condition='Static',task_end_reason='operator_stop'),self.root/'one')
  self.assertEqual(self.c.completed_sessions[-1]['status'],'interrupted')
  self.c.remember_session(dict(participant='P001',condition='Static',task_end_reason='timeout',signal_lost=True),self.root/'two')
  self.assertEqual(self.c.completed_sessions[-1]['status'],'review')
 def test_export_is_outside_recording_lock(self):
  import threading
  gate=threading.Event();original=self.c.save_interval
  def slow(*args):gate.wait(2);return original(*args)
  self.c.save_interval=slow;start=time.perf_counter();self.baseline();self.assertLess(time.perf_counter()-start,1)
  self.assertEqual(self.c.state()['exports'][-1]['status'],'saving');gate.set();self.c.export_pool.submit(lambda:None).result(timeout=5)
  self.assertEqual(self.c.state()['exports'][-1]['status'],'saved')
 def test_log_delay_count(self):
  self.c.observe_log();self.c.last_record_tick-=.4;self.c.observe_log();self.assertEqual(self.c.log_timing['delayed_intervals'],1)
if __name__=='__main__':unittest.main()
