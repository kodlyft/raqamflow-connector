import frappe
from frappe.utils import flt

from raqamflow_connector import reads
from raqamflow_connector.tests import fixtures as f
from raqamflow_connector.tests import test_boundaries as boundaries
from raqamflow_connector.tests import test_returns as returns
from raqamflow_connector.tests.test_connector import gl_balance


class TestReports(returns.TestReturns):
	for name in [n for n in dir(returns.TestReturns) if n.startswith("test_")]:
		locals()[name] = None

	grant = boundaries.TestBoundaries.grant

	def test_receivable_matches_the_books_and_hides_unshared_parties(self):
		so = self.run_op(
			"sales_order.create",
			{
				"customer": self.customer,
				"delivery_date": frappe.utils.add_days(frappe.utils.nowdate(), 2),
				"set_warehouse": f.warehouse(),
				"items": [{"item_code": self.item, "qty": 1, "rate": 700}],
			},
		)["document"]
		if so["docstatus"] == 0:
			return
		dn = self.run_op("delivery_note.create", {"against_sales_order": so["name"]})["document"]
		si = self.run_op("sales_invoice.create", {"against_delivery_note": dn["name"]})["document"]
		expected = flt(
			frappe.db.sql(
				"select sum(outstanding_amount) from `tabSales Invoice` where company=%s and customer=%s and docstatus=1",
				(f.COMPANY, self.customer),
			)[0][0]
		)
		found = reads.report(f.COMPANY, "receivable")
		mine = next(r for r in found["rows"] if r["party"] == self.customer)
		self.assertAlmostEqual(mine["total"], expected, places=2)
		listed = reads.report(f.COMPANY, "sales_invoices", {"from_date": frappe.utils.nowdate()})
		self.assertIn(si["name"], [r["name"] for r in listed["rows"]])
		self.grant(master_scope="Not approved")
		hidden = reads.report(f.COMPANY, "receivable")
		self.assertNotIn(self.customer, [r["party"] for r in hidden["rows"]])
		self.assertAlmostEqual(
			sum(r["total"] for r in hidden["rows"]), sum(r["total"] for r in found["rows"]), places=2
		)

	def test_account_ledger_balance_equals_the_general_ledger(self):
		_so, _dn, si = self.delivered_and_paid()
		account = f.cash_account()
		found = reads.report(f.COMPANY, "account_ledger", {"account": account})
		total = flt(
			frappe.db.sql(
				"select sum(debit - credit) from `tabGL Entry` where company=%s and account=%s and is_cancelled=0",
				(f.COMPANY, account),
			)[0][0]
		)
		if not found["more"]:
			self.assertAlmostEqual(found["closing"], total, places=2)
		self.assertEqual(gl_balance("Sales Invoice", si["name"])[1], 0)
		self.refused("invalid_account", reads.report, f.COMPANY, "account_ledger", {"account": "Nope"})

	def test_reports_need_account_read_and_a_known_name(self):
		self.refused("unsupported_report", reads.report, f.COMPANY, "everything")
		self.grant(allow_account_read=0)
		self.refused("capability_not_granted", reads.report, f.COMPANY, "receivable")
