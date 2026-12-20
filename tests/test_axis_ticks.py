"""Chart axis ticks are round numbers (1, 2 or 5 times a power of ten), with one unit per axis."""
import json, os, re, shutil, subprocess, unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
def _page():
    """The dashboard as the browser receives it: the markup (index.html), its script (app.js) and its styles (style.css)."""
    out = []
    for name in ("index.html", "app.js", "style.css"):
        with open(os.path.join(ROOT, "static", name), encoding="utf-8") as fh: out.append(fh.read())
    return "\n".join(out)
HTML = _page()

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

@unittest.skipUnless(shutil.which("node"), "node is not installed: the page's symlog logic is not run")
class Symlog(unittest.TestCase):
    code = "\n".join(re.search(p, HTML, re.S).group(0) for p in (r"const SYMLOG_C=.*?\n", r"const symlog=.*?\n", r"function symlogLabel\(.*?\n", r"function symlogTicks\(.*?\n  return out\.map.*?\}\n"))
    def run_js(self, expr):
        out = subprocess.run(["node", "-e", self.code + f"\nconsole.log(JSON.stringify({expr}))"], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr); return json.loads(out.stdout)
    def ticks(self, lo, hi, height=206):                        # a plot `height` px tall, scale as the page builds it (padded in scaled space)
        return self.run_js(f"(()=>{{const pad=(symlog({hi})-symlog({lo}))*.15,a=symlog({lo})-pad,b=symlog({hi})+pad,Y=v=>{height}*(1-(symlog(v)-a)/(b-a));return symlogTicks(symlogInv(a),symlogInv(b),Y)}})()")

    def test_zero_maps_to_zero_and_the_scale_is_odd_and_increasing(self):
        r = self.run_js("[symlog(0),symlog(5)+symlog(-5),[-1e6,-300,-10,-1,0,1,10,300,1e6].map(symlog)]")
        self.assertEqual(r[0], 0); self.assertEqual(r[1], 0); self.assertEqual(r[2], sorted(r[2]))
        self.assertEqual(len(set(r[2])), len(r[2]))
    def test_it_is_close_to_linear_near_zero_and_compresses_far_out(self):
        near, far = self.run_js("[symlog(1)/symlog(0.5), symlog(2e5)/symlog(1e5)]")
        self.assertAlmostEqual(near, 2, delta=0.1)               # doubling a tiny offset about doubles its distance from zero
        self.assertLess(far, 1.1)                                # doubling a huge one barely moves it
    def test_the_threshold_is_where_it_turns_logarithmic(self): self.assertAlmostEqual(self.run_js("symlog(SYMLOG_C)"), 0.30103, places=4)   # log10(2)
    def test_the_inverse_gets_back_the_value(self):
        errs = self.run_js("[-2e5,-1234.5,-10,-0.3,0,0.3,10,1234.5,2e5,3e7].map(v=>Math.abs(symlogInv(symlog(v))-v)/Math.max(1,Math.abs(v)))")
        self.assertTrue(all(e < 1e-9 for e in errs), errs)
    def test_labels(self):
        got = self.run_js("[0,1,10,-100,500,1000,-2000,50000,1e6,2.5e6].map(symlogLabel)")
        self.assertEqual(got, ["0 µs", "1 µs", "10 µs", "-100 µs", "500 µs", "1 ms", "-2 ms", "50 ms", "1 s", "2.5 s"])
    def test_ticks_are_zero_and_decades_when_the_range_is_wide(self):
        t = self.ticks(-300, 212000); vals = [x["v"] for x in t]
        for want in (0, 100, 1000, 10000, 100000, -100): self.assertIn(want, vals)
        self.assertEqual([x["label"] for x in t if x["v"] == 1000], ["1 ms"])
    def test_zero_is_always_a_tick(self):
        for lo, hi in [(-5, 9), (-300, 212000), (-1e6, 3e5), (-2, 2), (-60, 4000)]: self.assertIn(0, [x["v"] for x in self.ticks(lo, hi)], (lo, hi))
    def test_ticks_stay_inside_the_axis_and_never_crowd_each_other(self):
        bad = self.run_js("""(()=>{const bad=[];for(const [lo,hi,H] of [[-300,212000,206],[-5,9,206],[-1e6,3e5,206],[-3000,3000,120],[-300,212000,400]]){
            const pad=(symlog(hi)-symlog(lo))*.15,a=symlog(lo)-pad,b=symlog(hi)+pad,Y=v=>H*(1-(symlog(v)-a)/(b-a)),t=symlogTicks(symlogInv(a),symlogInv(b),Y).map(x=>x.v);
            for(const v of t){const y=Y(v);if(y<-1e-6||y>H+1e-6)bad.push(['outside',lo,hi,v])}
            for(let i=0;i<t.length;i++)for(let j=i+1;j<t.length;j++)if(Math.abs(Y(t[i])-Y(t[j]))<24-1e-9)bad.push(['crowded',lo,hi,t[i],t[j]])}return bad})()""")
        self.assertEqual(bad, [])
    def test_a_taller_chart_gets_more_ticks(self): self.assertGreater(len(self.ticks(-300, 212000, 400)), len(self.ticks(-300, 212000, 120)))
    def test_ticks_are_only_zero_and_1_2_5_times_a_power_of_ten(self):
        for x in self.ticks(-1e6, 3e5, 600):
            a = abs(x["v"]); m = a / 10 ** len(str(int(a))[:-1]) if a else 0
            self.assertIn(m, (0, 1, 2, 5), x)

class SymlogToggle(unittest.TestCase):
    def test_markup(self):
        for needle in ('id="sScale"', 'data-s="linear"', 'data-s="symlog"', 'id="sScaleNote"'): self.assertIn(needle, HTML)
    def test_linear_is_the_default_and_the_choice_is_remembered(self):
        self.assertIn("sScale='linear'", HTML); self.assertIn("localStorage.getItem('sourceScale')==='symlog'", HTML); self.assertIn("localStorage.setItem('sourceScale',sScale)", HTML)
    def test_storage_failures_are_survived(self):                     # private mode or blocked storage must not break the page
        self.assertRegex(HTML, r"try\{if\(localStorage\.getItem\('sourceScale'\)==='symlog'\)sScale='symlog'\}catch\(e\)\{\}")
        self.assertRegex(HTML, r"try\{localStorage\.setItem\('sourceScale',sScale\)\}catch\(err\)\{\}")
    def test_the_chart_scales_values_through_one_function_so_every_mark_agrees(self):
        self.assertIn("Y=v=>T+(h-T-B)*(1-(tf(v)-lo)/(hi-lo))", HTML)    # grid, zero line, lines, dots and hover markers all go through Y

if __name__ == "__main__": unittest.main()
