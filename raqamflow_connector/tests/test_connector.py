import uuid
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, nowdate

from raqamflow_connector import access, egress, events, operations, reads
from raqamflow_connector.tests import fixtures as f


def op_id(label="op"):
	return f"rfc:{label}:{uuid.uuid4().hex}"


def gl_balance(doctype, name):
	rows = frappe.get_all(
		"GL Entry",
		filters={"voucher_type": doctype, "voucher_no": name, "is_cancelled": 0},
		fields=["debit", "credit"],
	)
	return len(rows), round(sum(flt(r.debit) - flt(r.credit) for r in rows), 6)


def sle_qty(doctype, name):
	rows = frappe.get_all(
		"Stock Ledger Entry",
		filters={"voucher_type": doctype, "voucher_no": name, "is_cancelled": 0},
		fields=["actual_qty"],
	)
	return len(rows), sum(flt(r.actual_qty) for r in rows)


class TestConnector(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		f.ensure_all()
		cls.item = f.item(f.ITEM)
		cls.customer = f.party("Customer", f.CUSTOMER)
		cls.supplier = f.party("Supplier", f.SUPPLIER)

	def setUp(self):
		frappe.set_user("Administrator")
		f.setup_access()
		frappe.set_user(f.USER)

	def tearDown(self):
		frappe.set_user("Administrator")

	def destination(self, company=f.COMPANY):
		row = next(r for r in access.settings().access if r.company == company)
		return access.settings().instance_id, row.name

	def run_op(self, operation_type, payload, operation_id=None, company=f.COMPANY):
		instance, grant = self.destination(company)
		return operations.run(
			operation_id or op_id(), operation_type, company, payload, None, instance, grant
		)

	def cancel(self, doctype, name):
		original = frappe.db.get_value(
			"RaqamFlow Operation", {"result_doctype": doctype, "result_name": name}, "operation_id"
		)
		return self.run_op(
			"document.cancel", {"doctype": doctype, "name": name, "original_operation": original}
		)

	def refused(self, code, fn, *args, **kwargs):
		with self.assertRaises(access.Refusal) as ctx:
			fn(*args, **kwargs)
		self.assertEqual(ctx.exception.code, code, ctx.exception.detail)
		return ctx.exception

	def invoice_payload(self, qty=2, rate=250, **extra):
		return {
			"customer": self.customer,
			"posting_date": nowdate(),
			"due_date": add_days(nowdate(), 30),
			"items": [{"item_code": self.item, "qty": qty, "rate": rate, "warehouse": f.warehouse()}],
			**extra,
		}

	def test_capabilities_report_granted_and_permitted_writes_only(self):
		frappe.set_user("Administrator")
		f.setup_access(allow_payments=0)
		frappe.set_user(f.USER)
		view = access.capability_view(access.company_row(f.COMPANY))
		self.assertTrue(view["writes"]["sales_invoice.create"]["available"])
		self.assertFalse(view["writes"]["payment_entry.receive"]["granted"])
		self.assertFalse(view["writes"]["payment_entry.receive"]["available"])

	def test_retry_after_commit_returns_the_same_invoice(self):
		operation_id = op_id("si")
		payload = self.invoice_payload()
		first = self.run_op("sales_invoice.create", payload, operation_id)
		second = self.run_op("sales_invoice.create", payload, operation_id)
		self.assertFalse(first["replayed"])
		self.assertTrue(second["replayed"])
		self.assertEqual(first["document"]["name"], second["document"]["name"])
		self.assertEqual(frappe.db.count("RaqamFlow Operation", {"operation_id": operation_id}), 1)
		count, balance = gl_balance("Sales Invoice", first["document"]["name"])
		self.assertGreater(count, 0)
		self.assertEqual(balance, 0)

	def test_reused_operation_id_with_changed_payload_is_refused(self):
		operation_id = op_id("reuse")
		self.run_op("sales_invoice.create", self.invoice_payload(qty=1), operation_id)
		self.refused(
			"operation_id_reused",
			self.run_op,
			"sales_invoice.create",
			self.invoice_payload(qty=3),
			operation_id,
		)

	def test_rejected_operation_leaves_nothing_and_can_be_retried(self):
		operation_id = op_id("reject")
		bad = self.invoice_payload()
		bad["items"][0]["item_code"] = "RFC-NO-SUCH-ITEM"
		self.refused("unknown_items", self.run_op, "sales_invoice.create", bad, operation_id)
		self.assertFalse(frappe.db.exists("RaqamFlow Operation", {"operation_id": operation_id}))
		result = self.run_op("sales_invoice.create", self.invoice_payload(), operation_id)
		self.assertEqual(result["document"]["docstatus"], 1)

	def test_erpnext_validation_failure_rolls_back_receipt(self):
		operation_id = op_id("erpval")
		payload = self.invoice_payload()
		payload["debit_to"] = "No Such Account - RFCT"
		error = self.refused("invalid_link", self.run_op, "sales_invoice.create", payload, operation_id)
		self.assertIn("detail", error.detail)
		self.assertFalse(frappe.db.exists("RaqamFlow Operation", {"operation_id": operation_id}))

	def test_other_tenant_cannot_post_to_a_company_it_was_not_granted(self):
		frappe.set_user(f.OTHER_USER)
		self.refused("company_not_granted", self.run_op, "sales_invoice.create", self.invoice_payload())

	def test_operation_ids_are_scoped_to_the_integration_user(self):
		operation_id = op_id("scope")
		mine = self.run_op("sales_invoice.create", self.invoice_payload(qty=1), operation_id)
		frappe.set_user(f.OTHER_USER)
		payload = self.invoice_payload(qty=1)
		payload["items"][0]["warehouse"] = f.warehouse(f.OTHER_ABBR)
		theirs = self.run_op("sales_invoice.create", payload, operation_id, company=f.OTHER_COMPANY)
		self.assertNotEqual(mine["document"]["name"], theirs["document"]["name"])
		self.assertEqual(
			operations.status(operation_id, f.OTHER_COMPANY)["document"]["name"], theirs["document"]["name"]
		)

	def test_paused_company_refuses_writes_but_reports_capabilities(self):
		frappe.set_user("Administrator")
		settings = frappe.get_doc("RaqamFlow Connector Settings")
		settings.access[0].paused = 1
		settings.save()
		frappe.set_user(f.USER)
		self.refused("paused", self.run_op, "sales_invoice.create", self.invoice_payload())
		self.assertTrue(access.capability_view(access.company_row(f.COMPANY))["paused"])

	def test_write_switch_off_refuses_the_operation(self):
		frappe.set_user("Administrator")
		f.setup_access(allow_sales_invoices=0)
		frappe.set_user(f.USER)
		self.refused("capability_not_granted", self.run_op, "sales_invoice.create", self.invoice_payload())

	def test_disabled_connector_refuses_everything(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("RaqamFlow Connector Settings", "enabled", 0)
		access.clear_cache()
		frappe.set_user(f.USER)
		self.refused("connector_disabled", self.run_op, "sales_invoice.create", self.invoice_payload())

	def test_unknown_fields_and_operations_are_refused(self):
		payload = self.invoice_payload()
		payload["docstatus"] = 1
		self.refused("unknown_fields", self.run_op, "sales_invoice.create", payload)
		self.refused("unsupported_operation", self.run_op, "journal_entry.create", {})
		self.refused("invalid_operation_id", operations.run, "x", "sales_invoice.create", f.COMPANY, payload)

	def test_expected_total_mismatch_is_refused_and_prices_are_kept(self):
		self.refused(
			"total_mismatch",
			self.run_op,
			"sales_invoice.create",
			self.invoice_payload(qty=2, rate=250, expected_grand_total=999),
		)
		result = self.run_op(
			"sales_invoice.create", self.invoice_payload(qty=2, rate=250, expected_grand_total=500)
		)
		self.assertEqual(flt(result["document"]["grand_total"]), 500)

	def awaiting(self, doctype, created, next_op, payload):
		from raqamflow_connector.documents import needs_approval

		if not needs_approval(doctype):
			return False
		self.assertTrue(created["awaiting_approval"])
		self.assertEqual(created["docstatus"], 0)
		self.refused("source_not_submitted", self.run_op, next_op, payload)
		return True

	def test_order_to_cash_moves_stock_once_and_settles_outstanding(self):
		so = self.run_op(
			"sales_order.create",
			{
				"customer": self.customer,
				"delivery_date": add_days(nowdate(), 2),
				"po_no": "SHOPIFY-1001",
				"set_warehouse": f.warehouse(),
				"items": [{"item_code": self.item, "qty": 5, "rate": 300}],
				"expected_grand_total": 1500,
			},
		)["document"]
		if self.awaiting("Sales Order", so, "delivery_note.create", {"against_sales_order": so["name"]}):
			return
		dn1 = self.run_op(
			"delivery_note.create",
			{"against_sales_order": so["name"], "lines": [{"line": 1, "qty": 3}], "lr_no": "TRK-1"},
		)["document"]
		dn2 = self.run_op("delivery_note.create", {"against_sales_order": so["name"]})["document"]
		self.assertEqual(sle_qty("Delivery Note", dn1["name"]), (1, -3))
		self.assertEqual(sle_qty("Delivery Note", dn2["name"]), (1, -2))
		self.refused(
			"nothing_to_deliver", self.run_op, "delivery_note.create", {"against_sales_order": so["name"]}
		)

		si = self.run_op("sales_invoice.create", {"against_delivery_note": dn1["name"]})["document"]
		self.assertEqual(sle_qty("Sales Invoice", si["name"]), (0, 0))
		self.assertEqual(gl_balance("Sales Invoice", si["name"])[1], 0)
		self.refused(
			"update_stock_conflicts_with_delivery_note",
			self.run_op,
			"sales_invoice.create",
			{"against_delivery_note": dn2["name"], "update_stock": 1},
		)

		account = f.cash_account()
		self.run_op(
			"payment_entry.receive",
			{
				"party": self.customer,
				"paid_to": account,
				"paid_amount": 400,
				"reference_no": "CASH-1",
				"allocations": [
					{
						"reference_doctype": "Sales Invoice",
						"reference_name": si["name"],
						"allocated_amount": 400,
					}
				],
			},
		)
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si["name"], "outstanding_amount")), 500)
		self.refused(
			"over_allocation",
			self.run_op,
			"payment_entry.receive",
			{
				"party": self.customer,
				"paid_to": account,
				"paid_amount": 600,
				"allocations": [
					{
						"reference_doctype": "Sales Invoice",
						"reference_name": si["name"],
						"allocated_amount": 600,
					}
				],
			},
		)
		final = self.run_op(
			"payment_entry.receive",
			{
				"party": self.customer,
				"paid_to": account,
				"paid_amount": 500,
				"allocations": [
					{
						"reference_doctype": "Sales Invoice",
						"reference_name": si["name"],
						"allocated_amount": 500,
					}
				],
			},
		)["document"]
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si["name"], "outstanding_amount")), 0)
		self.assertEqual(gl_balance("Payment Entry", final["name"])[1], 0)

		self.cancel("Payment Entry", final["name"])
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si["name"], "outstanding_amount")), 500)

		ret = self.run_op(
			"delivery_note.return", {"return_against": dn2["name"], "lines": [{"line": 1, "qty": 1}]}
		)["document"]
		self.assertEqual(sle_qty("Delivery Note", ret["name"]), (1, 1))

	def test_credit_note_against_invoice_reduces_outstanding(self):
		si = self.run_op("sales_invoice.create", self.invoice_payload(qty=4, rate=100, update_stock=1))[
			"document"
		]
		self.assertEqual(sle_qty("Sales Invoice", si["name"]), (1, -4))
		note = self.run_op(
			"sales_invoice.return", {"return_against": si["name"], "lines": [{"line": 1, "qty": 1}]}
		)["document"]
		self.assertEqual(sle_qty("Sales Invoice", note["name"]), (1, 1))
		self.assertEqual(flt(frappe.db.get_value("Sales Invoice", si["name"], "outstanding_amount")), 300)
		self.refused(
			"qty_exceeds_remaining",
			self.run_op,
			"sales_invoice.return",
			{"return_against": si["name"], "lines": [{"line": 1, "qty": 9}]},
		)

	def test_batch_items_are_refused_for_stock_operations(self):
		batch = frappe.db.get_value("Item", {"item_name": f.BATCH_ITEM, "description": f.TAG})
		if not batch:
			self.skipTest("batch tracking disabled on this site")
		payload = self.invoice_payload(update_stock=1)
		payload["items"][0]["item_code"] = batch
		self.refused("batch_serial_unsupported", self.run_op, "sales_invoice.create", payload)

	def test_cancel_is_limited_to_documents_raqamflow_created(self):
		frappe.set_user("Administrator")
		outside = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": f.COMPANY,
				"customer": self.customer,
				"due_date": add_days(nowdate(), 5),
				"items": [{"item_code": self.item, "qty": 1, "rate": 10}],
			}
		)
		outside.insert()
		outside.submit()
		frappe.set_user(f.USER)
		self.refused(
			"not_created_by_raqamflow",
			self.run_op,
			"document.cancel",
			{"doctype": "Sales Invoice", "name": outside.name, "original_operation": op_id("fake")},
		)

	def test_events_carry_origin_and_acknowledge_per_company_grant(self):
		frappe.db.delete("RaqamFlow Event", {"consumer": f.USER})
		operation_id = op_id("event")
		result = self.run_op("sales_invoice.create", self.invoice_payload(qty=1), operation_id)
		pulled = events.pull(f.COMPANY)
		self.assertEqual(pulled["grant_id"], self.destination()[1])
		mine = [e for e in pulled["events"] if e["name"] == result["document"]["name"]]
		self.assertEqual(len(mine), 1)
		self.assertEqual(mine[0]["type"], "sales_invoice.submitted")
		self.assertEqual(mine[0]["origin_operation"], operation_id)
		self.assertEqual(mine[0]["company"], f.COMPANY)
		frappe.set_user(f.OTHER_USER)
		self.assertFalse(
			[e for e in events.pull(f.OTHER_COMPANY)["events"] if e["name"] == result["document"]["name"]]
		)
		self.refused("company_not_granted", events.pull, f.COMPANY)
		events.ack(f.OTHER_COMPANY, [mine[0]["event_id"]])
		frappe.set_user(f.USER)
		self.assertTrue([e for e in events.pull(f.COMPANY)["events"] if e["event_id"] == mine[0]["event_id"]])
		events.ack(f.COMPANY, [mine[0]["event_id"]])
		self.assertFalse(
			[e for e in events.pull(f.COMPANY)["events"] if e["event_id"] == mine[0]["event_id"]]
		)

	def test_one_user_with_two_companies_gets_separate_streams(self):
		frappe.set_user("Administrator")
		settings = frappe.get_doc("RaqamFlow Connector Settings")
		for row in settings.access:
			row.integration_user = f.USER
		settings.save(ignore_permissions=True)
		from raqamflow_connector import setup

		setup.apply_recommended_permissions(f.USER)
		frappe.db.delete("RaqamFlow Event", {"consumer": f.USER})
		frappe.set_user(f.USER)
		first = self.run_op("sales_invoice.create", self.invoice_payload(qty=1))["document"]["name"]
		payload = self.invoice_payload(qty=1)
		payload["items"][0]["warehouse"] = f.warehouse(f.OTHER_ABBR)
		second = self.run_op("sales_invoice.create", payload, company=f.OTHER_COMPANY)["document"]["name"]
		own = {e["name"] for e in events.pull(f.COMPANY)["events"]}
		other = {e["name"] for e in events.pull(f.OTHER_COMPANY)["events"]}
		self.assertIn(first, own)
		self.assertNotIn(second, own)
		self.assertIn(second, other)
		self.assertNotIn(first, other)
		frappe.set_user("Administrator")
		f.setup_access()

	def test_wrong_instance_or_grant_is_refused_before_any_write(self):
		instance, grant = self.destination()
		operation_id = op_id("dest")
		for bad in ((instance, "other-grant"), ("other-instance", grant), (None, None)):
			with self.assertRaises(access.Refusal):
				operations.run(
					operation_id, "sales_invoice.create", f.COMPANY, self.invoice_payload(qty=1), None, *bad
				)
		self.assertFalse(frappe.db.exists("RaqamFlow Operation", {"operation_id": operation_id}))

	def test_replacing_the_integration_user_on_a_grant_keeps_recovery(self):
		operation_id = op_id("grant")
		result = self.run_op("sales_invoice.create", self.invoice_payload(qty=1), operation_id)
		frappe.set_user("Administrator")
		settings = frappe.get_doc("RaqamFlow Connector Settings")
		row = next(r for r in settings.access if r.company == f.COMPANY)
		row.integration_user = f.OTHER_USER
		settings.save(ignore_permissions=True)
		from raqamflow_connector import setup

		setup.apply_recommended_permissions(f.OTHER_USER)
		frappe.set_user(f.OTHER_USER)
		found = operations.status(operation_id, f.COMPANY)
		self.assertEqual(found["document"]["name"], result["document"]["name"])
		frappe.set_user(f.USER)
		self.refused("not_integration_user", operations.status, operation_id, f.COMPANY)
		frappe.set_user("Administrator")
		f.setup_access()

	def test_a_draft_rejected_by_deletion_is_reported_gone_and_never_recreated(self):
		operation_id = op_id("draft")
		payload = self.invoice_payload(submit=0)
		made = self.run_op("sales_invoice.create", payload, operation_id)
		name = made["document"]["name"]
		self.assertEqual(frappe.db.get_value("Sales Invoice", name, "docstatus"), 0)
		frappe.set_user("Administrator")
		frappe.delete_doc("Sales Invoice", name)
		before = frappe.db.count("Sales Invoice", {"customer": self.customer})
		frappe.set_user(f.USER)
		found = operations.status(operation_id, f.COMPANY)
		self.assertFalse(found["document"]["exists"])
		again = self.run_op("sales_invoice.create", payload, operation_id)
		self.assertTrue(again["replayed"])
		self.assertFalse(again["document"]["exists"])
		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.count("Sales Invoice", {"customer": self.customer}), before)
		self.assertTrue(frappe.db.exists("RaqamFlow Operation", {"operation_id": operation_id}))

	def test_direct_native_writes_by_the_integration_user_are_refused(self):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": f.COMPANY,
				"customer": self.customer,
				"due_date": add_days(nowdate(), 5),
				"items": [{"item_code": self.item, "qty": 1, "rate": 10}],
			}
		)
		with self.assertRaises(frappe.PermissionError):
			doc.insert()
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc({"doctype": "Payment Entry", "company": f.COMPANY}).insert()
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc({"doctype": "Stock Entry", "company": f.COMPANY}).insert()
		existing = self.run_op("sales_invoice.create", self.invoice_payload(qty=1))["document"]["name"]
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc("Sales Invoice", existing).cancel()

	def test_integration_user_with_admin_rights_is_refused(self):
		frappe.set_user("Administrator")
		user = frappe.get_doc("User", f.USER)
		user.append("roles", {"role": "System Manager"})
		user.save(ignore_permissions=True)
		try:
			frappe.set_user(f.USER)
			self.refused("privileged_integration_user", access.caller_rows)
		finally:
			frappe.set_user("Administrator")
			user = frappe.get_doc("User", f.USER)
			user.set("roles", [r for r in user.roles if r.role != "System Manager"])
			user.save(ignore_permissions=True)

	def test_notifications_go_only_to_the_administrator_approved_address(self):
		self.refused("notify_not_approved", events.register_notify, f.COMPANY, "https://evil.example/x")
		frappe.set_user("Administrator")
		settings = frappe.get_doc("RaqamFlow Connector Settings")
		approved = "https://app.raqamflow.example" + egress.NOTIFY_PATH
		next(r for r in settings.access if r.company == f.COMPANY).notify_url = approved
		settings.save(ignore_permissions=True)
		frappe.set_user(f.USER)
		self.refused("notify_url_not_approved", events.register_notify, f.COMPANY, "https://evil.example/x")
		with patch.object(egress, "resolve", return_value="93.184.216.34"):
			self.assertTrue(events.register_notify(f.COMPANY, approved)["secret"])

	def test_notification_egress_refuses_unsafe_destinations(self):
		blocked = {
			"http://app.example" + egress.NOTIFY_PATH: "https_required",
			"https://app.example/other": "path_not_allowed",
			"https://user:pw@app.example" + egress.NOTIFY_PATH: "invalid_url",
			"https://app.example:8443" + egress.NOTIFY_PATH: "port_not_allowed",
			"https://app.example" + egress.NOTIFY_PATH + "?x=1": "invalid_url",
		}
		with patch.object(egress, "development", return_value=False):
			for url, reason in blocked.items():
				with self.assertRaises(egress.Blocked) as ctx:
					egress.check_url(url)
				self.assertEqual(ctx.exception.reason, reason, url)
			for address in (
				"127.0.0.1",
				"10.0.0.5",
				"169.254.169.254",
				"192.168.1.1",
				"::1",
				"::ffff:127.0.0.1",
				"64:ff9b::7f00:1",
			):
				with patch.object(egress, "lookup", return_value=[address]):
					with self.assertRaises(egress.Blocked) as ctx:
						egress.resolve("app.example", egress.Deadline(5))
					self.assertEqual(ctx.exception.reason, "address_not_public", address)
			with patch.object(egress, "lookup", return_value=["93.184.216.34", "127.0.0.1"]):
				with self.assertRaises(egress.Blocked):
					egress.resolve("rebind.example", egress.Deadline(5))
			with self.assertRaises(egress.Blocked) as ctx:
				egress.resolve("93.184.216.34", egress.Deadline(5))
			self.assertEqual(ctx.exception.reason, "literal_address")

	def test_changes_feed_does_not_lose_rows_sharing_one_timestamp(self):
		frappe.set_user("Administrator")
		stamp = "2001-01-01 00:00:00.000000"
		names = []
		for idx in range(5):
			name = f"RFC-TS-{idx}"
			if not frappe.db.exists("Item", {"item_name": name}):
				doc = frappe.get_doc(
					{
						"doctype": "Item",
						"item_code": name,
						"item_name": name,
						"item_group": f.leaf("Item Group"),
						"stock_uom": "Nos",
						"description": f.TAG,
					}
				)
				doc.flags.ignore_mandatory = True
				doc.insert()
			names.append(frappe.db.get_value("Item", {"item_name": name}))
		frappe.db.sql("update `tabItem` set modified=%s where name in %s", (stamp, tuple(names)))
		frappe.set_user(f.USER)
		seen, cursor = [], {"after_modified": "2000-12-31 23:59:59", "after_name": ""}
		for _ in range(10):
			page = reads.changes("Item", f.COMPANY, cursor["after_modified"], cursor["after_name"], limit=2)
			seen += [r["name"] for r in page["rows"] if r["name"] in names]
			if not page["more"] or str(page["next"]["after_modified"]) > stamp:
				break
			cursor = page["next"]
		self.assertEqual(sorted(seen), sorted(names))

	def test_bin_snapshot_pages_by_name_and_covers_every_bin_of_the_company(self):
		frappe.set_user("Administrator")
		expected = set(
			frappe.get_all(
				"Bin",
				filters={
					"warehouse": [
						"in",
						frappe.get_all("Warehouse", filters={"company": f.COMPANY}, pluck="name"),
					]
				},
				pluck="name",
			)
		)
		frappe.set_user(f.USER)
		seen, after = [], None
		for _ in range(500):
			page = reads.changes("Bin", f.COMPANY, after_name=after, limit=2, mode="snapshot")
			self.assertTrue(page["read_at"])
			seen += [r["name"] for r in page["rows"]]
			if not page["more"]:
				break
			after = page["next"]["after_name"]
		self.assertEqual(seen, sorted(seen))
		self.assertEqual(set(seen), expected)
		with self.assertRaises(access.Refusal):
			reads.changes("Bin", f.COMPANY, mode="everything")

	def test_purchase_receipt_then_invoice_moves_stock_once(self):
		po = self.run_op(
			"purchase_order.create",
			{
				"supplier": self.supplier,
				"schedule_date": add_days(nowdate(), 3),
				"set_warehouse": f.warehouse(),
				"items": [{"item_code": self.item, "qty": 10, "rate": 90}],
			},
		)["document"]
		if self.awaiting(
			"Purchase Order", po, "purchase_receipt.create", {"against_purchase_order": po["name"]}
		):
			return
		pr = self.run_op(
			"purchase_receipt.create",
			{"against_purchase_order": po["name"], "lines": [{"line": 1, "qty": 6}]},
		)["document"]
		self.assertEqual(sle_qty("Purchase Receipt", pr["name"]), (1, 6))
		pi = self.run_op(
			"purchase_invoice.create", {"against_purchase_receipt": pr["name"], "bill_no": "SUP-77"}
		)["document"]
		self.assertEqual(sle_qty("Purchase Invoice", pi["name"]), (0, 0))
		self.assertEqual(gl_balance("Purchase Invoice", pi["name"])[1], 0)
		self.assertEqual(flt(pi["outstanding_amount"]), 540)
		self.refused(
			"update_stock_conflicts_with_purchase_receipt",
			self.run_op,
			"purchase_invoice.create",
			{"against_purchase_receipt": pr["name"], "update_stock": 1},
		)
		self.run_op(
			"payment_entry.pay",
			{
				"party": self.supplier,
				"paid_from": f.cash_account(),
				"paid_amount": 540,
				"allocations": [
					{
						"reference_doctype": "Purchase Invoice",
						"reference_name": pi["name"],
						"allocated_amount": 540,
					}
				],
			},
		)
		self.assertEqual(flt(frappe.db.get_value("Purchase Invoice", pi["name"], "outstanding_amount")), 0)
		ret = self.run_op(
			"purchase_receipt.return", {"return_against": pr["name"], "lines": [{"line": 1, "qty": 2}]}
		)["document"]
		self.assertEqual(sle_qty("Purchase Receipt", ret["name"]), (1, -2))

	def test_pos_sale_posts_one_invoice_with_payment_and_stock(self):
		profile = f"RFC POS {f.ABBR}"
		if not frappe.db.exists("POS Profile", profile):
			self.skipTest("POS Profile fixture unavailable on this site")
		result = self.run_op(
			"pos_invoice.create",
			{
				"customer": self.customer,
				"pos_profile": profile,
				"items": [{"item_code": self.item, "qty": 2, "rate": 150}],
				"payments": [{"mode_of_payment": "Cash", "amount": 300}],
				"expected_grand_total": 300,
			},
		)["document"]
		self.assertEqual(result["is_pos"], 1)
		self.assertEqual(flt(result["outstanding_amount"]), 0)
		self.assertEqual(sle_qty("Sales Invoice", result["name"]), (1, -2))
		self.assertEqual(frappe.db.count("Payment Entry Reference", {"reference_name": result["name"]}), 0)
		self.assertEqual(gl_balance("Sales Invoice", result["name"])[1], 0)

	def test_settings_refuse_a_system_manager_integration_user(self):
		frappe.set_user("Administrator")
		settings = frappe.get_doc("RaqamFlow Connector Settings")
		settings.append("access", {"integration_user": "Administrator", "company": "RFC Spare"})
		self.assertRaises(frappe.ValidationError, settings.save)

	def test_courier_settlement_clears_cod_receipts_and_refuses_unexplained_differences(self):
		frappe.set_user("Administrator")
		clearing, fees = f.clearing_account(), f.courier_fee_account()
		frappe.set_user(f.USER)
		invoices = [
			self.run_op("sales_invoice.create", self.invoice_payload(qty=1, rate=1000, update_stock=1))[
				"document"
			]
			for _ in range(2)
		]
		receipts = []
		for inv in invoices:
			receipt_id = op_id("cod")
			receipts.append({"operation_id": receipt_id, "amount": 1000})
			self.run_op(
				"payment_entry.receive",
				{
					"party": self.customer,
					"paid_to": clearing,
					"paid_amount": 1000,
					"reference_no": "COD-" + inv["name"],
					"allocations": [
						{
							"reference_doctype": "Sales Invoice",
							"reference_name": inv["name"],
							"allocated_amount": 1000,
						}
					],
				},
				receipt_id,
			)
			self.assertEqual(flt(frappe.db.get_value("Sales Invoice", inv["name"], "outstanding_amount")), 0)
		base = {
			"clearing_account": clearing,
			"bank_account": f.cash_account(),
			"gross_amount": 2000,
			"clearing_lines": [
				{"amount": 1000, "description": "CN-1 " + invoices[0]["name"]},
				{"amount": 1000, "description": "CN-2 " + invoices[1]["name"]},
			],
			"reference_no": "PAYOUT-1",
			"receipts": receipts,
		}
		self.refused(
			"receipts_required",
			self.run_op,
			"courier_settlement.post",
			{**base, "receipts": [], "net_amount": 2000},
		)
		self.refused(
			"receipt_does_not_match",
			self.run_op,
			"courier_settlement.post",
			{**base, "net_amount": 2000, "receipts": [receipts[0] | {"amount": 999}, receipts[1]]},
		)
		self.refused(
			"settlement_not_balanced", self.run_op, "courier_settlement.post", {**base, "net_amount": 1800}
		)
		self.refused(
			"same_account",
			self.run_op,
			"courier_settlement.post",
			{
				**base,
				"bank_account": clearing,
				"net_amount": 1850,
				"deductions": [{"account": fees, "amount": 150, "description": "Courier charges"}],
			},
		)
		operation_id = op_id("payout")
		payload = {
			**base,
			"net_amount": 1850,
			"deductions": [{"account": fees, "amount": 150, "description": "Courier charges"}],
		}
		je = self.run_op("courier_settlement.post", payload, operation_id)["document"]
		self.assertTrue(self.run_op("courier_settlement.post", payload, operation_id)["replayed"])
		self.assertEqual(gl_balance("Journal Entry", je["name"])[1], 0)
		cleared = frappe.db.sql(
			"select sum(debit) - sum(credit) from `tabGL Entry` where account=%s and is_cancelled=0 and voucher_no in %s",
			(
				clearing,
				tuple(
					[
						je["name"],
						*[
							r.parent
							for r in frappe.get_all(
								"Payment Entry Reference",
								filters={"reference_name": ["in", [i["name"] for i in invoices]]},
								fields=["parent"],
							)
						],
					]
				),
			),
		)[0][0]
		self.assertEqual(flt(cleared), 0)
		self.refused("receipt_already_settled", self.run_op, "courier_settlement.post", payload)
		self.assertFalse(frappe.db.exists("Journal Entry", {"cheque_no": "PAYOUT-1", "docstatus": 0}))
		self.cancel("Journal Entry", je["name"])
		self.assertEqual(frappe.db.get_value("Journal Entry", je["name"], "docstatus"), 2)
		self.assertFalse(frappe.db.exists("RaqamFlow Allocation", {"result_name": je["name"]}))
		again = self.run_op("courier_settlement.post", payload)["document"]
		self.assertEqual(again["docstatus"], 1)
		self.cancel("Journal Entry", again["name"])
