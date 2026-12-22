"""The bank figures: a weekly Deposit Report fills the days after the last statement, and nothing else."""
import json, os, subprocess, sys, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REPORT = """Deposit Report (Example)
Customer,Example LLC
Accounts,000000

Date,ABA Routing #,Currency,Account Number,Account Name,BAI Type,BAI Code,CR Amount,DB Amount,Serial Num,Ref Num,Description
11/30/2026,1,USD,000000,Operating,Miscellaneous ACH Credit,169,$999.00,,,1,ANTHEM BLUE CA5C 1 HELIXONA INC HCCLAIMPMT
12/01/2026,1,USD,000000,Operating,Miscellaneous ACH Credit,169,"$1,200.50",,,2,NORIDIAN S. CA 2 HELIXONA HCCLAIMPMT
12/01/2026,1,USD,000000,Operating,Credit (Any Type),108,$300.00,,,3,vDeposit #12
12/02/2026,1,USD,000000,Operating,Miscellaneous Fees,698,,$20.00,,4,Wire Transfer Fee
12/04/2026,1,USD,000000,Operating,Miscellaneous ACH Credit,169,$50.00,,,5,GLOBAL PAYMENTS 5 HELIXONA GLOBAL DEP
REPORT TOTALS,,,,,,,"$2,549.50",$20.00,,,,
"""

def cell(date, amount, cat="insurance", source="Cigna"):
    return dict(month=date[:7], week=date, date=date, cat=cat, source=source, n=1, amount=amount)


class DepositReport(unittest.TestCase):
    def build(self, cells, **bank):
        d = tempfile.mkdtemp(); self.addCleanup(lambda: __import__("shutil").rmtree(d))
        with open(os.path.join(d, "data.js"), "w") as f:
            f.write("window.BILLING_DATA = " + json.dumps({"bank": dict(months=["2026-11"], statementTotals={"2026-11": {"deposits": 500.0, "debits": 400.0}}, cells=cells, **bank)}) + ";\n")
        with open(os.path.join(d, "report.csv"), "w") as f: f.write(REPORT)
        subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "build_bank.py"), os.path.join(d, "report.csv"), "--merge", os.path.join(d, "data.js"), "--out", os.path.join(d, "bank.json")], check=True, capture_output=True)
        return json.load(open(os.path.join(d, "bank.json")))

    def test_it_adds_only_the_days_after_the_last_statement(self):
        b = self.build([cell("2026-11-30", 500.0)])
        self.assertEqual((b["statementEnd"], b["lastDate"], b["months"]), ("2026-11-30", "2026-12-04", ["2026-11"]))
        by = {(c["date"], c["cat"]): c["amount"] for c in b["cells"]}
        self.assertEqual(by, {("2026-11-30", "insurance"): 500.0, ("2026-12-01", "insurance"): 1200.5, ("2026-12-01", "checks"): 300.0, ("2026-12-04", "patient_card"): 50.0})
        self.assertEqual(b["statementTotals"], {"2026-11": {"deposits": 500.0, "debits": 400.0}})     # the fee is not a deposit, and money out stays per statement
        self.assertNotIn("000000", json.dumps(b))                                                      # no account number in what is published

    def test_a_weekly_report_keeps_the_weeks_before_it(self):
        b = self.build([cell("2026-11-30", 500.0), cell("2026-11-27", 40.0), cell("2026-12-08", 66.0)], statementEnd="2026-11-20")
        by = {c["date"]: c["amount"] for c in b["cells"] if c["date"] in ("2026-11-27", "2026-12-08")}
        self.assertEqual(by, {"2026-11-27": 40.0, "2026-12-08": 66.0})       # days after the statement that this report does not cover

    def test_a_newer_report_replaces_the_earlier_one(self):
        b = self.build([cell("2026-11-30", 500.0), cell("2026-12-01", 77.0), cell("2026-12-03", 88.0)], statementEnd="2026-11-30")
        self.assertEqual(round(sum(c["amount"] for c in b["cells"] if c["date"] > "2026-11-30"), 2), 1550.5)


if __name__ == "__main__":
    unittest.main()
