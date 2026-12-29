import frappe
from frappe.utils import add_days, flt, nowdate

from raqamflow_connector.tests import fixtures as f
from raqamflow_connector.tests import test_connector as base
from raqamflow_connector.tests.test_connector import gl_balance, op_id, sle_qty


def quarantine_warehouse():
	name = f"RFC Quarantine - {f.ABBR}"
	if not frappe.db.exists("Warehouse", name):
		frappe.set_user("Administrator")
		frappe.get_doc(
			{"doctype": "Warehouse", "warehouse_name": "RFC Quarantine", "company": f.COMPANY}
		).insert(ignore_permissions=True)
		frappe.set_user(f.USER)
	return name


def outstanding(*names):
	return sum(flt(frappe.db.get_value("Sales Invoice", name, "outstanding_amount")) for name in names)


class TestReturns(base.TestConnector):
	for name in [n for n in dir(base.TestConnector) if n.startswith("test_")]:
		locals()[name] = None

	def delivered_and_paid(self):
		so = self.run_op(
			"sales_order.create",
			{
				"customer": self.customer,
				"delivery_date": add_days(nowdate(), 2),
				"set_warehouse": f.warehouse(),
				"items": [{"item_code": self.item, "qty": 3, "rate": 400}],
				"taxes": [
					{
						"charge_type": "Actual",
						"account_head": f.cash_account(),
						"tax_amount": 200,
						"description": "Shipping",
					}
				],
				"expected_grand_total": 1400,
			},
		)["document"]
		if self.awaiting("Sales Order", so, "delivery_note.create", {"against_sales_order": so["name"]}):
			self.skipTest("Sales Orders need approval on this site")
		dn = self.run_op(
			"delivery_note.create", {"against_sales_order": so["name"], "lines": [{"line": 1, "qty": 2}]}
		)["document"]
		si = self.run_op("sales_invoice.create", {"against_delivery_note": dn["name"]})["document"]
		self.run_op(
			"payment_entry.receive",
			{
				"party": self.customer,
				"paid_to": f.cash_account(),
				"paid_amount": flt(si["grand_total"]),
				"allocations": [
					{
						"reference_doctype": "Sales Invoice",
						"reference_name": si["name"],
						"allocated_amount": flt(si["grand_total"]),
					}
				],
			},
		)
		self.assertEqual(outstanding(si["name"]), 0)
		return so, dn, si

	def test_partial_return_restores_stock_once_credits_and_refunds_the_approved_amount(self):
		_so, dn, si = self.delivered_and_paid()
		row = dn["lines"][0]["name"]
		quarantine = quarantine_warehouse()
		back = self.run_op(
			"delivery_note.return",
			{"return_against": dn["name"], "lines": [{"row": row, "qty": 1}], "set_warehouse": quarantine},
		)["document"]
		self.assertEqual(sle_qty("Delivery Note", back["name"]), (1, 1))
		self.assertEqual(
			frappe.db.get_value("Delivery Note Item", {"parent": back["name"]}, "warehouse"), quarantine
		)

		credit_id = op_id("credit")
		credit = self.run_op(
			"sales_invoice.return",
			{"return_against": si["name"], "lines": [{"row": f"dn:{row}", "qty": 1}]},
			credit_id,
		)["document"]
		self.assertEqual(sle_qty("Sales Invoice", credit["name"]), (0, 0))
		self.assertEqual(flt(credit["grand_total"]), -400)
		self.assertEqual(gl_balance("Sales Invoice", credit["name"])[1], 0)
		self.assertEqual(outstanding(si["name"], credit["name"]), -400)
		again = self.run_op(
			"sales_invoice.return",
			{"return_against": si["name"], "lines": [{"row": f"dn:{row}", "qty": 1}]},
			credit_id,
		)
		self.assertTrue(again["replayed"])
		self.assertEqual(again["document"]["name"], credit["name"])

		self.refused(
			"over_refund",
			self.run_op,
			"payment_entry.refund",
			{"credit_note": credit["name"], "paid_from": f.cash_account(), "paid_amount": 401},
		)
		refund_id = op_id("refund")
		refund = self.run_op(
			"payment_entry.refund",
			{"credit_note": credit["name"], "paid_from": f.cash_account(), "paid_amount": 400},
			refund_id,
		)["document"]
		self.assertEqual(gl_balance("Payment Entry", refund["name"])[1], 0)
		self.assertEqual(frappe.db.get_value("Payment Entry", refund["name"], "payment_type"), "Pay")
		self.assertEqual(frappe.db.get_value("Payment Entry", refund["name"], "party"), self.customer)
		self.assertEqual(outstanding(si["name"], credit["name"]), 0)
		replay = self.run_op(
			"payment_entry.refund",
			{"credit_note": credit["name"], "paid_from": f.cash_account(), "paid_amount": 400},
			refund_id,
		)
		self.assertTrue(replay["replayed"])
		self.refused(
			"nothing_to_refund",
			self.run_op,
			"payment_entry.refund",
			{"credit_note": credit["name"], "paid_from": f.cash_account(), "paid_amount": 400},
		)
		self.assertEqual(
			frappe.db.count(
				"Payment Entry", {"docstatus": 1, "party": self.customer, "reference_no": credit["name"]}
			),
			1,
		)

		self.cancel("Payment Entry", refund["name"])
		self.assertEqual(outstanding(si["name"], credit["name"]), -400)
		self.refused(
			"qty_exceeds_remaining",
			self.run_op,
			"delivery_note.return",
			{"return_against": dn["name"], "lines": [{"row": row, "qty": 2}]},
		)

	def test_return_to_origin_credits_the_unpaid_invoice_with_its_charges(self):
		so = self.run_op(
			"sales_order.create",
			{
				"customer": self.customer,
				"delivery_date": add_days(nowdate(), 2),
				"set_warehouse": f.warehouse(),
				"items": [{"item_code": self.item, "qty": 1, "rate": 500}],
				"taxes": [
					{
						"charge_type": "Actual",
						"account_head": f.cash_account(),
						"tax_amount": 150,
						"description": "Shipping",
					}
				],
			},
		)["document"]
		if self.awaiting("Sales Order", so, "delivery_note.create", {"against_sales_order": so["name"]}):
			return
		dn = self.run_op("delivery_note.create", {"against_sales_order": so["name"]})["document"]
		si = self.run_op("sales_invoice.create", {"against_delivery_note": dn["name"]})["document"]
		row = dn["lines"][0]["name"]
		self.run_op("delivery_note.return", {"return_against": dn["name"], "lines": [{"row": row, "qty": 1}]})
		credit = self.run_op(
			"sales_invoice.return",
			{"return_against": si["name"], "lines": [{"row": f"dn:{row}", "qty": 1}], "include_charges": 1},
		)["document"]
		self.assertEqual(flt(credit["grand_total"]), -650)
		self.assertEqual(outstanding(si["name"], credit["name"]), 0)
		self.refused(
			"nothing_to_refund",
			self.run_op,
			"payment_entry.refund",
			{"credit_note": credit["name"], "paid_from": f.cash_account(), "paid_amount": 1},
		)

	def test_refund_needs_a_credit_note_created_through_the_grant(self):
		_so, _dn, si = self.delivered_and_paid()
		self.refused(
			"not_a_credit_note",
			self.run_op,
			"payment_entry.refund",
			{"credit_note": si["name"], "paid_from": f.cash_account(), "paid_amount": 1},
		)

	def test_pre_fulfilment_cancellation_cancels_the_order_only(self):
		so = self.run_op(
			"sales_order.create",
			{
				"customer": self.customer,
				"delivery_date": add_days(nowdate(), 2),
				"set_warehouse": f.warehouse(),
				"items": [{"item_code": self.item, "qty": 1, "rate": 100}],
			},
		)["document"]
		if so["docstatus"] == 0:
			return
		self.cancel("Sales Order", so["name"])
		self.assertEqual(frappe.db.get_value("Sales Order", so["name"], "docstatus"), 2)
