import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'services/localization-engine'))
from mission_evidence import MissionEvidence


def stamp(t):return datetime.fromtimestamp(t,timezone.utc).isoformat()
def pose(t=100,**kwargs):
    return dict(dict(timestamp_s=t,x_m=2,y_m=3,frame_id='local-enu',source='test telemetry',provenance='MEASURED_TELEMETRY',position_sigma_m=.3),**kwargs)
def channel(t=100,power=-65):
    return {'mode':'REAL','status':'MEASURED_RF_ENERGY','frequency_hz':2412e6,'source_created_utc':stamp(t-.5),'source_ended_utc':stamp(t+.5),
            'power_dbfs_rms':power,'weak_signals':{'candidates':[{'frequency_hz':2412.1e6,'estimated_noise_excess_db':7.}]}}
def bearings():
    rows=[]
    for i,(x,y,a,p) in enumerate([(0,0,45,-70),(20,0,315,-45),(0,20,135,-80)]):
        rows.append(dict(timestamp_s=100+i,x_m=x,y_m=y,bearing_deg=a,sigma_deg=2,position_sigma_m=.5,
                         frame_id='local-enu',mode='REAL',calibrated=True,power_db=p))
    return dict(source_key='reference-1',source_association='CONTROLLED_REFERENCE',frame_id='local-enu',bearings=rows)


class MissionEvidenceTests(unittest.TestCase):
    def test_receiver_pose_is_not_emitter_and_callbacks_are_deduplicated(self):
        m=MissionEvidence();m.ingest_pose(pose())
        s={'mode':'REAL','channels':[channel()]}
        self.assertEqual(m.observe_monitor(s),1)
        self.assertEqual(m.observe_monitor(s),0)
        out=m.snapshot();o=out['observations'][0]
        self.assertEqual(o['receiver_pose']['x_m'],2)
        self.assertIsNone(o['emitter_position'])
        self.assertEqual(out['human_presence'],'UNKNOWN')
        self.assertEqual(out['zones'],[])
        out['poses'].clear();self.assertEqual(len(m.snapshot()['poses']),1)
        json.dumps(out,allow_nan=False)

    def test_no_or_stale_pose_never_creates_location(self):
        m=MissionEvidence();m.observe_monitor({'mode':'REAL','channels':[channel()]})
        m.ingest_pose(pose(110));m.observe_monitor({'mode':'REAL','channels':[channel(101)]})
        out=m.snapshot()
        self.assertEqual(out['spatial_status'],'NO_SYNCHRONIZED_POSE')
        self.assertTrue(all(o['receiver_pose'] is None for o in out['observations']))

    def test_fixed_source_varying_power_converges_only_with_calibrated_bearings(self):
        m=MissionEvidence();result=m.ingest_bearings(bearings())
        self.assertEqual(result['status'],'RF_CONVERGENCE_TO_INSPECT')
        self.assertAlmostEqual(result['localization']['position']['x_m'],10)
        self.assertAlmostEqual(result['localization']['position']['y_m'],10)
        self.assertEqual(result['human_presence'],'UNKNOWN')
        self.assertIsNone(result['persons'])
        self.assertEqual(result['association_verification'],'OPERATOR_DECLARED_NOT_INDEPENDENTLY_VERIFIED')
        self.assertGreater(min(result['localization']['ellipse_95_axes_m']),.5)
        self.assertEqual(m.snapshot()['counts']['zones_to_inspect'],1)

    def test_parallel_or_inconsistent_geometry_not_inspection_zone(self):
        m=MissionEvidence();request=bearings()
        for row in request['bearings']:row['bearing_deg']=45
        self.assertEqual(m.ingest_bearings(request)['status'],'INDETERMINATE')
        request=bearings();request['bearings'][2]['bearing_deg']=270
        self.assertEqual(m.ingest_bearings(request)['status'],'INDETERMINATE')
        self.assertEqual(m.snapshot()['counts']['zones_to_inspect'],0)

    def test_invalid_or_frequency_only_association_is_rejected(self):
        modifications=[lambda r:r.update(source_association='SAME_FREQUENCY'),
                       lambda r:r['bearings'][0].update(mode='SIMULATED'),
                       lambda r:r['bearings'][0].update(calibrated=False),
                       lambda r:r['bearings'][0].update(frame_id='other'),
                       lambda r:r['bearings'][1].update(timestamp_s=100),
                       lambda r:r['bearings'][1].update(x_m=float('nan')),
                       lambda r:r['bearings'][1].update(x_m=0,y_m=0),
                       lambda r:r.update(source_key='aa:bb:cc:dd:ee:ff')]
        for change in modifications:
            r=bearings();change(r)
            with self.subTest(r=r),self.assertRaises(ValueError):MissionEvidence().ingest_bearings(r)

    def test_pose_frame_time_provenance_and_bounds(self):
        m=MissionEvidence();m.ingest_pose(pose())
        for item in [pose(100),pose(99),pose(101,frame_id='other'),pose(101,x_m=float('inf')),
                     pose(101,provenance='SIMULATED'),pose(101,position_sigma_m=-1)]:
            with self.subTest(item=item),self.assertRaises(ValueError):m.ingest_pose(item)
        for value in [float('nan'),2,0,True]:
            with self.assertRaises(ValueError):MissionEvidence(value)
        with self.assertRaises(ValueError):m.observe_monitor({'mode':'SIMULATED','channels':[]})
        with self.assertRaises(ValueError):m.ingest_bearings(dict(bearings(),frame_id='other'))

    def test_bounded_history_and_invalid_timestamps_skipped(self):
        m=MissionEvidence()
        for t in range(600):m.ingest_pose(pose(t))
        for t in range(600):m.observe_monitor({'mode':'REAL','channels':[channel(t)]})
        out=m.snapshot();self.assertEqual(len(out['poses']),500);self.assertEqual(len(out['observations']),200)
        bad=channel(700);bad['source_ended_utc']='2000-01-01T00:00:00'
        self.assertEqual(m.observe_monitor({'mode':'REAL','channels':[bad]}),0)
        for i in range(25):
            request=bearings();request['source_key']='reference-'+str(i);m.ingest_bearings(request)
        self.assertEqual(len(m.snapshot()['zones']),20)

if __name__=='__main__':unittest.main()
