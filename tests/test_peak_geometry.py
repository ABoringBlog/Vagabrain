import unittest,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from memory_planner import decoder_peak_bytes, DeviceProbe, MemoryProbe, ModelSpec, make_plan, GIB, MIB
class Peak(unittest.TestCase):
    def test_cpu_full_bytes_match_cpp_strip_formula(self):
        self.assertEqual(decoder_peak_bytes(512,512),512*512*(2*9*256+4*(2*256+3*128)))
    def test_near_two_gib_does_not_admit_unbounded_decode(self):
        spec=ModelSpec("pixelwave",12701058080,3375*MIB,320*MIB,512,512,4)
        dev=DeviceProbe("Windows",4,MemoryProbe(8*GIB,6*GIB,"test"))
        p=make_plan(dev,spec,2304*MIB)
        self.assertTrue(p.bounded_cpu)
        self.assertTrue(p.vae_exact_halo_required)
if __name__=="__main__": unittest.main()

