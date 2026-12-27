"""Archived observations remain dated and cannot become selectable sources."""
from pathlib import Path
import sys
import tempfile
import unittest
import json
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'packages/shared'))
import runtime
from radio_history import RadioHistory
class RadioHistoryTests(unittest.TestCase):
 def test_deduplicated_persistent_energy_is_not_device_identity(self):
  with tempfile.TemporaryDirectory() as d:
   h=RadioHistory(d);r={'latest':{'captured_utc':'2026-01-01T00:00:00Z','capture_id':'one','candidates':[{'center_hz':2402e6,'width_hz':1e6}]}}
   a=h.observe(r,{});self.assertEqual(len(h.observe(r,{})),1);self.assertFalse(a[0]['source_selectable']);self.assertEqual(a[0]['protocol'],'UNKNOWN');self.assertEqual(len(RadioHistory(d).events),1)
 def test_fallback_does_not_refresh_capture_date(self):
  with tempfile.TemporaryDirectory() as d:
   p=Path(d)/'data/pluto/capture-one';p.mkdir(parents=True);(p/'analysis.json').write_text(json.dumps({'captured_utc':'2026-01-01T00:00:00Z','spectrum':{'frequency_hz':[1,2]}}));obj=RadioHistory(d).last_sdr();self.assertEqual(obj['captured_utc'],'2026-01-01T00:00:00Z');self.assertEqual(obj['display_provenance'],'ARCHIVED_REAL_NOT_LIVE')
 def test_wifi_cache_does_not_get_invented_rf_timestamp(self):
  with tempfile.TemporaryDirectory() as d:
   row=RadioHistory(d).observe({}, {'devices':[{'id':'one','kind':'WIFI_ACCESS_POINT','observed_at_utc':'2026-01-01T00:00:00Z','rssi_dbm':-60}]})[0];self.assertIsNone(row['last_seen_utc']);self.assertEqual(row['retrieved_utc'],'2026-01-01T00:00:00Z')
