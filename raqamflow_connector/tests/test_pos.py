import frappe
from frappe.utils import flt

from raqamflow_connector.tests import fixtures as f
from raqamflow_connector.tests import test_connector as base
from raqamflow_connector.tests.test_connector import gl_balance, op_id, sle_qty


class TestPos(base.TestConnector):
	for name in [n for n in dir(base.TestConnector) if n.startswith("test_")]:
		locals()[name] = None

	def sale(self, operation_id=None):
		profile = f"RFC POS {f.ABBR}"
		if not frappe.db.exists("POS Profile", profile):
			self.skipTest("POS Profile fixture unavailable on this site")
		return self.run_op(
			"pos_invoice.create",
			{
				"customer": self.customer,
				"pos_profile": profile,
				"items": [{"item_code": self.item, "qty": 3, "rate": 100}],
				"payments": [{"mode_of_payment": "Cash", "amount": 300}],
				"expected_grand_total": 300,
			},
			operation_id,
		)

	def test_pos_sale_is_posted_once_and_returned_with_its_cash_refund(self):
		key = op_id("pos")
		first = self.sale(key)["document"]
		again = self.sale(key)
		self.assertTrue(again["replayed"])
		self.assertEqual(again["document"]["name"], first["name"])
		self.assertEqual(sle_qty("Sales Invoice", first["name"]), (1, -3))
		row = first["lines"][0]["name"]
		back = self.run_op(
			"sales_invoice.return", {"return_against": first["name"], "lines": [{"row": row, "qty": 1}]}
		)["document"]
		self.assertEqual(back["is_pos"], 1)
		self.assertEqual(flt(back["grand_total"]), -100)
		self.assertEqual(sle_qty("Sales Invoice", back["name"]), (1, 1))
		self.assertEqual(gl_balance("Sales Invoice", back["name"])[1], 0)
		paid = frappe.get_all("Sales Invoice Payment", filters={"parent": back["name"]}, pluck="amount")
		self.assertAlmostEqual(sum(flt(p) for p in paid), -100, places=2)
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", back["name"], "outstanding_amount")), 0)
		self.refused(
			"qty_exceeds_remaining",
			self.run_op,
			"sales_invoice.return",
			{"return_against": first["name"], "lines": [{"row": row, "qty": 3}]},
		)

	def test_pos_payment_above_the_total_is_refused(self):
		profile = f"RFC POS {f.ABBR}"
		if not frappe.db.exists("POS Profile", profile):
			self.skipTest("POS Profile fixture unavailable on this site")
		self.refused(
			"payment_exceeds_total",
			self.run_op,
			"pos_invoice.create",
			{
				"customer": self.customer,
				"pos_profile": profile,
				"items": [{"item_code": self.item, "qty": 1, "rate": 100}],
				"payments": [{"mode_of_payment": "Cash", "amount": 150}],
			},
		)

	def card_mode(self):
		frappe.set_user("Administrator")
		profile = f"RFC POS {f.ABBR}"
		if not frappe.db.exists("Mode of Payment", "RFC Card"):
			frappe.get_doc(
				{
					"doctype": "Mode of Payment",
					"mode_of_payment": "RFC Card",
					"type": "Bank",
					"accounts": [{"company": f.COMPANY, "default_account": f.cash_account(f.COMPANY)}],
				}
			).insert(ignore_permissions=True)
		doc = frappe.get_doc("POS Profile", profile)
		if not any(p.mode_of_payment == "RFC Card" for p in doc.payments):
			doc.append("payments", {"mode_of_payment": "RFC Card"})
			doc.save(ignore_permissions=True)
		frappe.set_user(f.USER)
		return profile

	def test_refund_tender_must_be_one_the_sale_was_paid_with_and_within_it(self):
		if not frappe.db.exists("POS Profile", f"RFC POS {f.ABBR}"):
			self.skipTest("POS Profile fixture unavailable on this site")
		profile = self.card_mode()
		cash_only = self.sale()["document"]
		self.refused(
			"refund_mode_not_on_sale",
			self.run_op,
			"sales_invoice.return",
			{
				"return_against": cash_only["name"],
				"lines": [{"row": cash_only["lines"][0]["name"], "qty": 1}],
				"refund_mode": "RFC Card",
			},
		)
		split = self.run_op(
			"pos_invoice.create",
			{
				"customer": self.customer,
				"pos_profile": profile,
				"items": [{"item_code": self.item, "qty": 3, "rate": 100}],
				"payments": [
					{"mode_of_payment": "Cash", "amount": 200},
					{"mode_of_payment": "RFC Card", "amount": 100},
				],
				"expected_grand_total": 300,
			},
		)["document"]
		row = split["lines"][0]["name"]
		self.refused(
			"refund_mode_required",
			self.run_op,
			"sales_invoice.return",
			{"return_against": split["name"], "lines": [{"row": row, "qty": 1}]},
		)
		self.refused(
			"refund_exceeds_tender",
			self.run_op,
			"sales_invoice.return",
			{"return_against": split["name"], "lines": [{"row": row, "qty": 2}], "refund_mode": "RFC Card"},
		)
		back = self.run_op(
			"sales_invoice.return",
			{"return_against": split["name"], "lines": [{"row": row, "qty": 1}], "refund_mode": "RFC Card"},
		)["document"]
		paid = frappe.get_all(
			"Sales Invoice Payment", filters={"parent": back["name"]}, fields=["mode_of_payment", "amount"]
		)
		self.assertEqual([(p.mode_of_payment, flt(p.amount)) for p in paid], [("RFC Card", -100)])
		self.refused(
			"refund_exceeds_tender",
			self.run_op,
			"sales_invoice.return",
			{"return_against": split["name"], "lines": [{"row": row, "qty": 1}], "refund_mode": "RFC Card"},
		)
