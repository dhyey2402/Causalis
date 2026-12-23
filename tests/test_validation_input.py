from unittest import TestCase
from scripts.validate_observations import compare


class HeldOutTests(TestCase):
    def setUp(self):
        self.report=dict(id="test",version="4.0",config=dict(closure_date="2026-12-15", start_time_ist="17:30",warmup_min=45),
                         strategies=[dict(id="closure",probes=dict(during_closure=dict(minute=75,od=dict(reachable=True,travel_min=8))))],
                         od_endpoints=dict(origin=dict(id="A"),destination=dict(id="B")))
        self.row=dict(policy="closure",phase="during_closure",kind="od",time_ist="2026-12-15 18:00",origin="A",destination="B",observed_minutes="10")

    def test_signed_errors(self):
        result=compare(self.report,[self.row])
        self.assertEqual(result["mae_min"],2)
        self.assertEqual(result["bias_min"],-2)

    def test_reject_bad_comparisons(self):
        for rows in ([],[self.row,self.row],[dict(self.row,destination="C")],[dict(self.row,time_ist="2026-12-15 17:00")],[dict(self.row,observed_minutes="NaN")]):
            with self.assertRaises(ValueError):
                compare(self.report,rows)
