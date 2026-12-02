import time, pathlib, unittest, asyncio,json
from test_flow import FlowTests
from dashboard_server import BioSyncMonitor,handle_command
class UsabilityTests(FlowTests):
 def test_test_can_navigate_with_invalid_signals_but_cannot_record(self):
  self.c.monitor.signal_times.clear()
  self.assertTrue(self.c.preparation_check()['ok'])
  asyncio.run(handle_command(self.c,json.dumps(dict(command='navigate',target='baseline',config=dict(participant='P001',experiment_mode='test',require_e4=False,use_tilo=False)))))
  self.assertEqual(self.c.flow_step,'baseline')
  with self.assertRaises(RuntimeError):self.c.start_baseline()
 def test_no_tilo_forces_static(self):
  self.c.set_config(dict(experiment_mode='test',use_tilo=False,condition='Motion'))
  self.assertEqual(self.c.config.condition,'Static')
 def test_receiving_is_distinct_from_valid(self):
  self.c.monitor.latest['hr']=0
  result=self.c.monitor.readiness()
  self.assertTrue(result['receiving']);self.assertFalse(result['ready']);self.assertEqual(result['status'],'poor')
 def test_new_session_is_discovered_automatically(self):
  new=self.root/'recordings'/'2026-10-05_01-00-00'/'zephyr';new.mkdir(parents=True)
  (new/'hr.csv').write_text(f'wall_time,heart_rate,respiration_rate,hr_low_quality\n{time.time()},85,14,0\n')
  self.c.monitor.next_discovery=0;self.c.monitor.poll()
  self.assertEqual(self.c.monitor.session_dir,new.parent);self.assertEqual(self.c.monitor.latest['hr'],85)
 def test_recording_does_not_switch_session(self):
  old=self.c.monitor.session_dir;new=self.root/'recordings'/'2026-10-05_01-00-00'/'zephyr';new.mkdir(parents=True)
  self.c.monitor.auto_discover=False;self.c.monitor.next_discovery=0;self.c.monitor.poll();self.assertEqual(self.c.monitor.session_dir,old)
if __name__=='__main__':unittest.main()
