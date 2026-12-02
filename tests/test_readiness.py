import csv,json,pathlib,tempfile,time,unittest,urllib.request,urllib.error
from dashboard_server import ExperimentController,BioSyncMonitor,start_static_server
class ReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name)
        self.session=self.root/'recordings'/'session';self.z=self.session/'zephyr';self.z.mkdir(parents=True)
    def tearDown(self):self.tmp.cleanup()
    def write(self,age=0,hr=80,quality=0):
        now=time.time()-age
        for name,header,row in [('hr.csv','wall_time,lsl_time,heart_rate,respiration_rate,hr_low_quality',f'{now},1,{hr},12,{quality}'),('breathing.csv','wall_time,lsl_time,breathing',f'{now},1,2'),('ecg.csv','wall_time,lsl_time,ecg_mV',f'{now},1,0.5')]:
            (self.z/name).write_text(header+'\n'+row+'\n',encoding='utf-8')
    def monitor(self):
        m=BioSyncMonitor(self.root/'recordings');m.attach_latest();m.poll();return m
    def test_old_file_cannot_pass(self):
        self.write(age=100);m=self.monitor();self.assertFalse(m.readiness()['valid']);self.assertFalse(m.alive)
    def test_zero_hr_and_bad_quality_cannot_pass(self):
        for hr,q in [(0,0),(80,1)]:
            self.write(hr=hr,quality=q);m=self.monitor();self.assertFalse(m.readiness()['valid'])
    def test_requires_all_signals_and_stable_window(self):
        self.write();m=self.monitor();self.assertTrue(m.readiness()['valid']);self.assertFalse(m.readiness()['ready'])
        m.valid_since=time.monotonic()-11;self.assertTrue(m.readiness()['ready'])
        m.signal_times['ecg']=time.time()-4;self.assertFalse(m.readiness()['ready']);self.assertIsNone(m.valid_since)
    def test_task_handshake_and_result(self):
        self.write();c=ExperimentController(self.root/'recordings',self.root/'results',simulation=True)
        c.set_config(dict(experiment_mode="test",require_e4=False));c._running=False;c._thread.join();c.monitor.attach_latest();c.monitor.poll();c.monitor.valid_since=time.monotonic()-11
        c.baseline_rr=12;c.baseline_source='measured';c.target_rr=12;c.cycle_duration=5
        c.baseline_session=str(c.monitor.session_dir);c.baseline_participant=c.config.participant
        s=start_static_server(self.root,'127.0.0.1',0,c,self.root/'missing-task.html');url=f'http://127.0.0.1:{s.server_port}'
        def post(endpoint,data):
            request=urllib.request.Request(url+endpoint,data=json.dumps(data).encode(),headers={'Content-Type':'application/json'})
            with urllib.request.urlopen(request) as r:return json.load(r)
        payload=dict(session_id='task-test',participant_id='pilot',task_type='mental')
        try:
            with self.assertRaises(urllib.error.HTTPError):post('/api/task-start',payload)
            c.prepare_task();started=post('/api/task-start',payload);self.assertEqual(c.mode,'test')
            self.assertEqual(post('/api/task-start',payload),started)
            post('/api/task-event',dict(session_id='task-test',type='stimulus_onset'))
            with self.assertRaises(urllib.error.HTTPError):post('/api/task-end',dict(session_id='wrong'))
            post('/api/task-end',dict(session_id='task-test',trials=[{'rt_ms':200}],end_reason='timeout'))
            self.assertEqual(c.mode,'idle');self.assertTrue((c.test_dir/'task_results.json').exists());self.assertTrue((c.test_dir/'metadata.json').exists())
            self.assertIn('task_end',(c.test_dir/'events.jsonl').read_text())
        finally:s.shutdown();s.server_close();c.close()
    def test_changed_participant_invalidates_baseline(self):
        c=ExperimentController(self.root/'recordings',self.root/'results',simulation=True)
        try:
            c.baseline_rr=12;c.baseline_source='measured';c.set_config({'participant':'P002'});self.assertIsNone(c.baseline_rr)
        finally:c.close()
if __name__=='__main__':unittest.main()
