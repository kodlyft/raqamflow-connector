import frappe
from frappe.utils import add_days, flt, nowdate

from raqamflow_connector import reads
from raqamflow_connector.tests import fixtures as f
from raqamflow_connector.tests import test_connector as base
from raqamflow_connector.tests.test_connector import gl_balance, sle_qty


class TestBuying(base.TestConnector):
	for name in [n for n in dir(base.TestConnector) if n.startswith("test_")]:
		locals()[name] = None

	def test_purchase_to_payment_with_partial_receipts_bills_and_a_return(self):
		po = self.run_op(
			"purchase_order.create",
			{
				"supplier": self.supplier,
				"schedule_date": add_days(nowdate(), 3),
				"set_warehouse": f.warehouse(),
				"items": [{"item_code": self.item, "qty": 10, "rate": 50}],
				"expected_grand_total": 500,
			},
		)["document"]
		if po["docstatus"] == 0:
			self.skipTest("Purchase Orders need approval on this site")
		row = po["lines"][0]["name"]
		first = self.run_op(
			"purchase_receipt.create",
			{
				"against_purchase_order": po["name"],
				"lines": [{"row": row, "qty": 4, "rate": 50, "item_code": self.item}],
				"expected_grand_total": 200,
			},
		)["document"]
		second = self.run_op(
			"purchase_receipt.create",
			{
				"against_purchase_order": po["name"],
				"lines": [{"row": row, "qty": 3, "rate": 50, "item_code": self.item}],
				"expected_grand_total": 150,
			},
		)["document"]
		self.assertEqual(sle_qty("Purchase Receipt", first["name"]), (1, 4))
		self.assertEqual(sle_qty("Purchase Receipt", second["name"]), (1, 3))
		self.refused(
			"qty_exceeds_remaining",
			self.run_op,
			"purchase_receipt.create",
			{
				"against_purchase_order": po["name"],
				"lines": [{"row": row, "qty": 4, "rate": 50, "item_code": self.item}],
			},
		)
		bill = self.run_op(
			"purchase_invoice.create",
			{
				"against_purchase_receipt": first["name"],
				"lines": [{"row": first["lines"][0]["name"], "qty": 4, "rate": 50}],
				"expected_grand_total": 200,
			},
		)["document"]
		self.assertEqual(sle_qty("Purchase Invoice", bill["name"]), (0, 0))
		self.assertEqual(gl_balance("Purchase Invoice", bill["name"])[1], 0)
		before = sum(
			flt(r["outstanding_amount"])
			for r in reads.outstanding(f.COMPANY, "Supplier", self.supplier)["rows"]
		)
		paid = self.run_op(
			"payment_entry.pay",
			{
				"party": self.supplier,
				"paid_from": f.cash_account(),
				"paid_amount": 120,
				"allocations": [
					{
						"reference_doctype": "Purchase Invoice",
						"reference_name": bill["name"],
						"allocated_amount": 120,
					}
				],
			},
		)["document"]
		self.assertEqual(gl_balance("Payment Entry", paid["name"])[1], 0)
		self.assertEqual(flt(frappe.db.get_value("Purchase Invoice", bill["name"], "outstanding_amount")), 80)
		after = sum(
			flt(r["outstanding_amount"])
			for r in reads.outstanding(f.COMPANY, "Supplier", self.supplier)["rows"]
		)
		self.assertAlmostEqual(before - after, 120, places=2)
		self.refused(
			"over_allocation",
			self.run_op,
			"payment_entry.pay",
			{
				"party": self.supplier,
				"paid_from": f.cash_account(),
				"paid_amount": 100,
				"allocations": [
					{
						"reference_doctype": "Purchase Invoice",
						"reference_name": bill["name"],
						"allocated_amount": 100,
					}
				],
			},
		)
		back = self.run_op(
			"purchase_receipt.return",
			{"return_against": second["name"], "lines": [{"row": second["lines"][0]["name"], "qty": 1}]},
		)["document"]
		self.assertEqual(sle_qty("Purchase Receipt", back["name"]), (1, -1))
		self.cancel("Payment Entry", paid["name"])
		self.assertEqual(
			flt(frappe.db.get_value("Purchase Invoice", bill["name"], "outstanding_amount")), 200
		)
		self.assertEqual(frappe.db.get_value("Payment Entry", paid["name"], "docstatus"), 2)
