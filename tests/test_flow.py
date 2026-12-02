from pathlib import Path
import csv,json,time,tempfile,unittest,asyncio
from dashboard_server import ExperimentController,handle_command
class FlowTests(unittest.TestCase):
 def setUp(self):
  self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.z=self.root/'recordings'/'session'/'zephyr';self.z.mkdir(parents=True)
  self.c=ExperimentController(self.root/'recordings',self.root/'results',True);self.c._running=False;self.c._thread.join()
  self.c.biosync_exe=__file__;self.c.motor.connected=False;self.c.set_config(dict(participant='P001',experiment_mode='test',require_e4=False,condition='Static'))
  self.refresh()
 def tearDown(self):self.c.close();self.temp.cleanup()
 def refresh(self):
  now=time.time()
  for file,header,row in [('hr.csv','wall_time,heart_rate,respiration_rate,hr_low_quality',f'{now},80,12,0'),('ecg.csv','wall_time,ecg_mV',f'{now},.5'),('breathing.csv','wall_time,breathing',f'{now},1')]:
   (self.z/file).write_text(header+'\n'+row+'\n')
  self.c.monitor.attach_latest();self.c.monitor.poll();self.c.monitor.valid_since=time.monotonic()-11
 def e4(self,age=0):
  folder=self.z.parent/'e4';folder.mkdir(exist_ok=True)
  (folder/'live_status.json').write_text(json.dumps(dict(seen={'ppg':time.time()-age,'gsr':time.time()-age},eda_us=2,ppg=list(range(32)))))
  self.c.monitor.e4_cache_at=0;self.c.monitor.e4_readiness();self.c.monitor.e4_stable_since=time.monotonic()-11
 def baseline(self,duration=180):
  self.c.start_baseline();self.c.baseline_started_at-=duration
  self.c.baseline_rates=[12]*3;self.c.baseline_rows=[self.c._row(duration)];self.c.stop_baseline()
 def test_formal_requires_both_devices_and_motor(self):
  self.c.set_config(dict(experiment_mode='formal'))
  self.assertFalse(self.c.preparation_check()['ok'])
  self.e4();self.c.motor.connect('SIM',1)
  self.assertTrue(self.c.preparation_check()['ok'])
  self.e4(age=4);self.assertFalse(self.c.preparation_check()['ok'])
 def test_test_without_tilo_and_e4(self):self.assertTrue(self.c.preparation_check()['ok']);self.assertFalse(self.c.motor.connected)
 def test_completed_interval_files_and_name(self):
  self.baseline();q=self.c.baseline_quality;self.assertTrue(q['success']);folder=Path(self.c.last_saved_path)
  self.assertIn('P001',folder.name);self.c.export_pool.submit(lambda:None).result(timeout=5);self.assertTrue((folder/'sensor_segments'/'ecg.csv').exists())
  meta=json.loads((folder/'baseline_metadata.json').read_text(encoding='utf-8'));self.assertIn('start_time',meta);self.assertFalse(q['packet_loss_verified'])
 def test_early_stop_rejected_in_formal(self):
  self.baseline(30);self.assertFalse(self.c.baseline_quality['success'])
  self.c.set_config(dict(experiment_mode='formal'));self.e4();self.c.motor.connect('SIM',1)
  with self.assertRaises(RuntimeError):self.c.prepare_task()
 def test_navigation_gates(self):
  asyncio.run(handle_command(self.c,json.dumps(dict(command='navigate',target='setup',config=dict(participant='P001',experiment_mode='test',require_e4=False)))))
  self.assertEqual(self.c.flow_step,'setup')
  self.c.set_config(dict(experiment_mode='formal'))
  with self.assertRaises(RuntimeError):asyncio.run(handle_command(self.c,json.dumps(dict(command='navigate',target='baseline',config=dict(participant='P001')))))
 def test_signal_interruption_invalidates_baseline(self):
  self.c.start_baseline();self.c.baseline_started_at-=180;self.c.baseline_rates=[12];self.c.signal_lost=True;self.c.stop_baseline();self.assertFalse(self.c.baseline_quality['success'])
 def test_no_data_baseline_saves_failed_result(self):
  self.c.start_baseline();self.c.stop_baseline();self.assertEqual(self.c.mode,'idle');self.assertFalse(self.c.baseline_quality['success'])
 def test_auto_stop(self):
  self.c.start_baseline();self.c.baseline_deadline=time.monotonic()-.1;self.c.baseline_started_at-=180;self.c.baseline_rates=[12]
  self.c._running=True;import threading;self.c._thread=threading.Thread(target=self.c._loop,daemon=True);self.c._thread.start()
  deadline=time.monotonic()+3
  while self.c.mode!='idle' and time.monotonic()<deadline:time.sleep(.02)
  self.assertEqual(self.c.mode,'idle');self.assertTrue(self.c.baseline_quality['completed'])
if __name__=='__main__':unittest.main()
