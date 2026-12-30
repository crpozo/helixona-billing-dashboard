"""The layouts of the eCW reports that let the page apply its filters to them: denials by month, payer and service,
aging by payer, provider and service, and the schedule with every status by day. All names and figures are made up."""
import csv, datetime, os, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts")); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_data, fixtures


def text(path, head, rows):
    with open(path, "w", newline="") as f:
        w = csv.writer(f, delimiter="\t"); w.writerow(head); w.writerows(rows)


class Reports(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "r.csv")

    def test_denials_by_month_payer_and_service(self):
        rows = [["November_2026", "Sample Blue Plan", "IV : IV Therapy", fixtures.patient(1), 0, 3],
                ["November_2026", "Sample Blue Plan", "IV : IV Therapy", fixtures.patient(2), 0, 2],
                ["November_2026", "Cigna Healthcare", "NP : New Patient", fixtures.patient(1), 50, 1],
                ["December_2026", "Sample Blue Plan", "NP : New Patient", fixtures.patient(3), 0, 4]]
        text(self.path, ["Month", "Payer Name", "Visit Type", "Patient Name", "Denial Amount", "Denial Count"], rows)
        N = build_data.build_denials(self.path, "2026-12-15")
        self.assertEqual(N["total"], [50.0, 10, 3])
        self.assertEqual(N["keys"], ["month", "payer", "visit"])
        self.assertIn(["2026-11", "Sample Blue Plan", "IV Therapy", 0.0, 5], N["cells"])
        self.assertEqual(sum(c[4] for c in N["cells"]), 10)
        self.assertEqual(N["byVisit"]["New Patient"][1:], [5, 2]); self.assertEqual(N["byMonth"]["2026-12"][1], 4)
        self.assertNotIn("Person", str(N))                       # no patient in what is published

    def test_aging_by_payer_provider_and_service(self):
        b = build_data.AGING_BUCKETS
        head = ["Patient Name", "Payer", "Appointment / Servicing Provider", "Visit Type", "Claim Amount", "Aggregated Claim Count"] + b + ["Balance"]
        def row(i, payer, prov, visit, bucket, amount):
            v = [0] * len(b); v[bucket] = amount
            return [fixtures.patient(i), payer, prov, visit, amount * 2, 1] + v + [amount]
        text(self.path, head, [row(1, "Sample Blue Plan", "Sample, Doctor ", "IV : IV Therapy", 0, 100), row(2, "Sample Blue Plan", "Sample, Doctor ", "IV : IV Therapy", 6, 300),
                               row(2, "Cigna Healthcare", "Sample, Nurse ", "NP : New Patient", 3, 50)])
        A = build_data.build_aging(self.path, "2026-12-15")
        self.assertEqual(A["keys"], ["payer", "provider", "visit"]); self.assertEqual(len(A["cells"]), 2)
        blue = next(c for c in A["cells"] if c[0] == "Sample Blue Plan")
        self.assertEqual(blue[:3], ["Sample Blue Plan", "Sample, Doctor", "IV Therapy"]); self.assertEqual(blue[3 + A["measures"].index("balance")], 400)
        self.assertEqual(sum(c[3 + A["measures"].index("balance")] for c in A["cells"]), A["total"][A["measures"].index("balance")])
        self.assertEqual(A["byPayer"]["Cigna Healthcare"][A["measures"].index("b3")], 50)
        self.assertNotIn("Person", str(A))

    def test_the_schedule_by_day_keeps_every_status(self):
        want = fixtures.visits_daily(os.path.join(self.tmp.name, "vd.xlsx"))
        D = build_data.visits_daily(os.path.join(self.tmp.name, "vd.xlsx"))
        self.assertEqual(sum(c[3] for c in D["cells"]), 60)                                   # ten days, six appointments a day, cancelled included
        kept = [c for c in D["cells"] if D["statusKind"][c[2]] == "kept"]
        self.assertEqual(sum(c[3] for c in kept), want["attended"]); self.assertEqual(sum(c[4] for c in D["cells"]), want["locked"])
        self.assertIn("cancelled", D["statusKind"]); self.assertEqual(D["scheduled"]["all"], 6)
        j = D["journey"]["all"]["New Patient"]; self.assertEqual(j[0], len({i for i in range(6) if i % 4 == 1})); self.assertLessEqual(j[1], j[0])
        self.assertNotIn("Person", str(D))


if __name__ == "__main__":
    unittest.main()


class Packaging(unittest.TestCase):
    def test_every_script_the_pipeline_runs_is_packaged_with_it(self):
        import re
        deploy = open(os.path.join(ROOT, "aws", "deploy.sh")).read()
        packaged = set(re.findall(r"scripts/(\w+\.py)", next(l for l in deploy.splitlines() if l.startswith("cp scripts/"))))
        used = set(re.findall(r'SCRIPTS, "(\w+\.py)"', open(os.path.join(ROOT, "aws", "pipeline", "handler.py")).read()))
        for name in sorted(packaged):           # and what those scripts import from one another
            used |= {m + ".py" for m in re.findall(r"^\s*(?:from|import) (build_\w+)", open(os.path.join(ROOT, "scripts", name)).read(), re.M)}
        self.assertEqual(sorted(used - packaged), [])
