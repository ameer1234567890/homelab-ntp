"""Chart axis ticks are round numbers (1, 2 or 5 times a power of ten), with one unit per axis."""
import json, os, re, shutil, subprocess, unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
with open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8") as _fh: HTML = _fh.read()

@unittest.skipUnless(shutil.which("node"), "node is not installed: the page's axis logic is not run")
class Ticks(unittest.TestCase):
    code = "\n".join(re.search(p, HTML, re.S).group(0) for p in (r"function niceTicks\(.*?\n  return\{step,ticks\}\}\n", r"const tickUnit=.*?\n", r"function tickLabel\(.*?\n"))
    def run_js(self, expr):
        out = subprocess.run(["node", "-e", self.code + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr); return json.loads(out.stdout)
    def axis(self, lo, hi):
        return self.run_js(f"(()=>{{const t=niceTicks({lo},{hi}),u=tickUnit(Math.max(Math.abs({lo}),Math.abs({hi})));return{{step:t.step,ticks:t.ticks,labels:t.ticks.map(v=>tickLabel(v,t.step,u))}}}})()")

    def test_the_ugly_axis_from_before_is_now_round(self):               # was: 484.7 µs, 1.09 ms, ... evenly spaced between the padded min and max
        a = self.axis(-760.3, 1700); self.assertEqual(a["ticks"], [-500, 0, 500, 1000, 1500]); self.assertEqual(a["labels"], ["-0.5 ms", "0 ms", "0.5 ms", "1.0 ms", "1.5 ms"])
    def test_microseconds(self):
        a = self.axis(-2.6, 5.1); self.assertEqual(a["labels"], ["-2 µs", "0 µs", "2 µs", "4 µs"])
    def test_small_values_get_only_the_decimals_they_need(self):
        self.assertEqual(self.axis(-0.35, 0.55)["labels"], ["-0.2 µs", "0 µs", "0.2 µs", "0.4 µs"])
    def test_large_values_and_a_single_unit_for_the_whole_axis(self):
        a = self.axis(-10000, 250000); self.assertEqual(a["step"], 50000); self.assertEqual(a["labels"], ["0 ms", "50 ms", "100 ms", "150 ms", "200 ms", "250 ms"])
    def test_zero_is_a_tick_whenever_it_is_in_range(self):
        for lo, hi in [(-5, 5), (-0.01, 3), (-9000, 0.5), (-1e6, 2e6), (-17.3, 1.2)]: self.assertIn(0, self.axis(lo, hi)["ticks"], (lo, hi))
    def test_ticks_are_multiples_of_a_1_2_5_step_with_no_floating_point_dust_and_a_sensible_count(self):
        bad = self.run_js("""(()=>{const bad=[];let seed=7;const r=()=>(seed=(seed*16807)%2147483647)/2147483647;
          for(let i=0;i<4000;i++){const lo=-Math.pow(10,r()*8-3)*r(),hi=Math.pow(10,r()*8-3)*(0.05+r()),t=niceTicks(lo,hi),m=t.step/Math.pow(10,Math.floor(Math.log10(t.step)));
            const mant=[1,2,5,10].some(x=>Math.abs(m-x)<1e-6);
            if(!mant||t.ticks.length<2||t.ticks.length>8||t.ticks.some(v=>v<lo-1e-9||v>hi+1e-9)||t.ticks.some((v,k)=>k&&t.ticks[k]-t.ticks[k-1]<=0)||t.ticks.some(v=>Math.abs(v/t.step-Math.round(v/t.step))>1e-9))bad.push([lo,hi,t.step,t.ticks.length])}
          return bad.slice(0,5)})()""")
        self.assertEqual(bad, [])
    def test_labels_on_one_axis_are_distinct_and_read_back_to_the_tick(self):
        bad = self.run_js("""(()=>{const bad=[];for(const [lo,hi] of [[-760.3,1700],[-2.6,5.1],[-0.35,0.55],[-10000,250000],[-3,3],[-33,170],[-1200,1300]]){
            const t=niceTicks(lo,hi),u=tickUnit(Math.max(Math.abs(lo),Math.abs(hi))),L=t.ticks.map(v=>tickLabel(v,t.step,u));
            if(new Set(L).size!==L.length||L.some((s,k)=>Math.abs(parseFloat(s)*u.d-t.ticks[k])>t.step/1e3))bad.push([lo,hi,L])}return bad})()""")
        self.assertEqual(bad, [])
    def test_no_minus_zero_label(self): self.assertNotIn("-0 ", " ".join(self.axis(-5, 5)["labels"]) + " ")
    def test_a_flat_range_does_not_break(self):
        a = self.axis(0, 0); self.assertTrue(a["ticks"]); self.assertTrue(all(isinstance(v, (int, float)) for v in a["ticks"]))
    def test_both_charts_use_the_helpers_and_not_the_old_evenly_spaced_loop(self):
        self.assertEqual(HTML.count("tickLabel(v,nt.step,u)"), 2); self.assertNotIn("lo+(hi-lo)*i/4", HTML)

if __name__ == "__main__": unittest.main()
