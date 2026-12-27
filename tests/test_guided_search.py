"""Meaningful guided movement and eligibility tests; no physical RF claims."""
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import json
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'packages/shared'))
import runtime
from guided_search import GuidedSearch
from physical_experiments import PhysicalExperiments

class GuidedSearchTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.root=Path(self.temp.name)
        self.physical=PhysicalExperiments(self.root); self.service=GuidedSearch(self.root,self.physical); self.index=0
    def tearDown(self): self.temp.cleanup()
    def begin(self,mode='SIMULATED',identity=True,heading=0):
        session=self.service.create({'mode':mode,'orientation_reference':'Door straight ahead; keep antenna facing door','heading_deg':heading})
        config={'mode':mode,'kind':'LOCALIZATION','source_id':'lab-fixed','tracking_band':{'frequency_hz':2402e6,'bandwidth_hz':1e6}}
        if identity: config['source_identity']={'method':'CONTROLLED_FIXTURE','evidence':'Independent fixture on/off schedule'}
        physical=self.physical.create(config)
        if identity: session=self.service.select_source(session['id'],physical['id'])
        return session,physical
    def sample(self,session,power,*,age=0,scatter=1.5,mode=None,gain='manual',position=None):
        self.index+=1; started=datetime.now(timezone.utc)-timedelta(seconds=age)
        mode=mode or session['mode']; token=str(self.index).encode(); sha=hashlib.sha256(token).hexdigest()
        req=self.service.measurement_request(session['id'])
        row={'mode':mode,'source_id':'lab-fixed','captured_utc':started.isoformat(),'ended_utc':started.isoformat(),'capture_sha256':sha,'settings':{'frequency_hz':2400e6,'sample_rate_sps':30.72e6,'rf_bandwidth_hz':18e6,'gain_db':20,'gain_mode':gain},'position':position or req['position'],'power_db':power,'scatter_db':scatter,'source_attribution':req['source_attribution']}
        if mode in ('REAL','REPLAY'):
            folder=self.root/'data/captures';folder.mkdir(exist_ok=True);p=folder/(str(self.index)+'.iq');p.write_bytes(token);row['capture_path']=str(p.relative_to(self.root))
        return self.physical.append(req['session_id'],row)
    def measure(self,session,power):
        for offset in (-.05,0,.05): self.sample(session,power+offset)
        return self.service.advance(session['id'])
    def test_idle_is_not_lost_and_source_requires_evidence(self):
        self.assertEqual(self.service.latest()['state'],'IDLE')
        session,physical=self.begin(identity=False)
        with self.assertRaises(ValueError): self.service.select_source(session['id'],physical['id'])
        self.assertEqual(self.service.latest()['state'],'SOURCE_SELECTION')
    def test_baseline_requires_three_new_captures_and_generated_pose(self):
        session,_=self.begin(); self.sample(session,-70); self.sample(session,-70)
        self.assertEqual(self.service.advance(session['id'])['state'],'INCONCLUSIVE')
        self.sample(session,-70); result=self.service.advance(session['id'])
        self.assertEqual(result['state'],'MOVE_FORWARD');self.assertEqual(result['target'],{'x_m':2.,'y_m':0.})
        with self.assertRaises(ValueError):self.service.measurement_request(session['id'])
        arrived=self.service.arrive(session['id']);self.assertEqual(arrived['position'],result['target'])
        self.assertEqual(arrived['captures_here'],0)
        self.assertEqual(arrived['position_source'],'OPERATOR_DECLARED_LOCAL_DISPLACEMENTS')
    def test_full_warm_cold_left_right_refinement_and_persistence(self):
        session,_=self.begin(); result=self.measure(session,-70)
        self.service.arrive(session['id']); result=self.measure(session,-60)
        self.assertEqual(result['state'],'CONTINUE');self.assertEqual(result['target']['x_m'],4)
        self.service.arrive(session['id']);result=self.measure(session,-70)
        self.assertEqual(result['state'],'RETURN_BEST');self.assertEqual(result['target']['x_m'],2)
        result=self.service.arrive(session['id']);self.assertEqual(result['state'],'SWITCH_AXIS')
        result=self.service.advance(session['id']);self.assertEqual(result['state'],'TRY_LEFT');self.assertEqual(result['target'],{'x_m':2.,'y_m':2.})
        self.service.arrive(session['id']); result=self.measure(session,-70)
        self.assertEqual(result['state'],'RETURN_BEST');self.service.arrive(session['id'])
        result=self.service.advance(session['id']);self.assertEqual(result['state'],'TRY_RIGHT');self.assertEqual(result['target'],{'x_m':2.,'y_m':-2.})
        self.service.arrive(session['id']); result=self.measure(session,-70)
        self.service.arrive(session['id']);result=self.service.advance(session['id'])
        self.assertEqual(result['state'],'MOVE_FORWARD');self.assertEqual(result['step_m'],1.)
        reload=GuidedSearch(self.root).latest();self.assertEqual(reload['id'],session['id']);self.assertEqual(reload['history'],result['history'])
        self.assertFalse(reload['drone_commands_enabled'])
    def test_nonsignificant_change_demands_new_samples_without_moving(self):
        session,_=self.begin();self.measure(session,-70);self.service.arrive(session['id'])
        result=self.measure(session,-69)
        self.assertEqual(result['state'],'INCONCLUSIVE');self.assertIsNone(result['target'])
        self.assertFalse(result['comparison']['significant']);self.assertEqual(result['captures_here'],0)
        self.assertEqual(self.service.advance(session['id'])['state'],'INCONCLUSIVE')
        result=self.measure(session,-60);self.assertEqual(result['state'],'CONTINUE')
    def test_unstable_and_automatic_gain_never_produce_a_move(self):
        session,_=self.begin()
        for _ in range(3):self.sample(session,-70,scatter=8)
        self.assertEqual(self.service.advance(session['id'])['state'],'INCONCLUSIVE')
        session,_=self.begin()
        for _ in range(3):self.sample(session,-70,gain='slow_attack')
        result=self.service.advance(session['id']);self.assertEqual(result['state'],'INCONCLUSIVE');self.assertIsNone(result['target'])
    def test_real_stale_source_never_guides(self):
        session,physical=self.begin(mode='REAL')
        for _ in range(3):self.sample(session,-70,age=90)
        result=self.service.advance(session['id']);self.assertEqual(result['state'],'INCONCLUSIVE');self.assertIsNone(result['target'])
    def test_declared_heading_rotates_local_motion(self):
        session,_=self.begin(heading=90);result=self.measure(session,-70)
        self.assertAlmostEqual(result['target']['x_m'],0);self.assertEqual(result['target']['y_m'],2.)
    def test_old_captures_at_revisited_pose_are_not_reused(self):
        session,_=self.begin();self.measure(session,-70);self.service.arrive(session['id']);self.measure(session,-80)
        result=self.service.arrive(session['id']);self.assertEqual(result['captures_here'],0)
        self.assertEqual(len(result['consumed_capture_sha256']),6)
    def test_persisted_real_movement_expires_without_an_advance(self):
        session,_=self.begin(mode='REAL'); moved=self.measure(session,-70)
        self.assertEqual(moved['state'],'MOVE_FORWARD')
        with patch('physical_experiments.datetime') as clock:
            clock.fromisoformat.side_effect=datetime.fromisoformat
            clock.now.return_value=datetime.now(timezone.utc)+timedelta(seconds=120)
            result=self.service.snapshot(session['id'])
        self.assertEqual(result['state'],'SIGNAL_LOST'); self.assertIsNone(result['target'])
        self.assertIsNone(result['last_measurement']); self.assertIsNone(result['best'])
        self.assertEqual(GuidedSearch(self.root).latest()['state'],'SIGNAL_LOST')
        with self.assertRaises(ValueError): self.service.arrive(session['id'])
        recovered=self.measure(session,-65)
        self.assertEqual(recovered['state'],'MOVE_FORWARD')
        self.assertEqual(recovered['target'],{'x_m':2.,'y_m':0.})

    def test_latest_fresh_capture_does_not_refresh_two_old_captures(self):
        session,_=self.begin(mode='REAL')
        path=self.service._path(session['id']); obj=json.loads(path.read_text())
        obj['measurement_started_utc']=(datetime.now(timezone.utc)-timedelta(seconds=120)).isoformat()
        path.write_text(json.dumps(obj))
        self.sample(session,-70,age=90); self.sample(session,-70,age=90); self.sample(session,-70)
        result=self.service.advance(session['id'])
        self.assertEqual(result['state'],'INCONCLUSIVE'); self.assertIsNone(result['target'])
        self.assertEqual(result['captures_here'],1)

    def test_valid_triplet_can_recover_after_unstable_triplet(self):
        session,_=self.begin()
        for _ in range(3):self.sample(session,-70,scatter=8)
        self.assertEqual(self.service.advance(session['id'])['state'],'INCONCLUSIVE')
        recovered=self.measure(session,-70)
        self.assertEqual(recovered['state'],'MOVE_FORWARD')

    def test_left_axis_peak_refines_without_trying_opposite_direction(self):
        session,_=self.begin(); self.measure(session,-70)
        self.service.arrive(session['id']); self.measure(session,-60)
        self.service.arrive(session['id']); self.measure(session,-70)
        self.service.arrive(session['id']); self.service.advance(session['id'])
        self.service.arrive(session['id']); result=self.measure(session,-50)
        self.assertEqual(result['state'],'CONTINUE')
        self.service.arrive(session['id']); result=self.measure(session,-60)
        self.assertEqual(result['state'],'RETURN_BEST')
        self.assertEqual(result['target'],{'x_m':2.,'y_m':2.})
        result=self.service.arrive(session['id'])
        self.assertEqual(result['state'],'REFINE')

    def test_invalid_actions_modes_and_inputs_are_rejected(self):
        for cfg in ({'mode':'REAL','orientation_reference':''},{'mode':'REAL','orientation_reference':'door','step_m':float('nan')},{'mode':'MIXED','orientation_reference':'door'}):
            with self.assertRaises(ValueError):self.service.create(cfg)
        session,_=self.begin()
        with self.assertRaises(ValueError):self.service.arrive(session['id'])
        with self.assertRaises(ValueError):self.service.snapshot('../session')
        with self.assertRaises(ValueError):self.service.select_source(session['id'],session['physical_session_id'])

if __name__=='__main__':unittest.main()
