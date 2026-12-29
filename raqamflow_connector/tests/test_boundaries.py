import http.server
import socket
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

import dns.resolver
import frappe
from frappe.utils import add_days, nowdate

from raqamflow_connector import access, egress, guard, reads, setup
from raqamflow_connector.tests import fixtures as f
from raqamflow_connector.tests import test_connector as base


class Hostile(http.server.BaseHTTPRequestHandler):
	"""A local server that misbehaves in one chosen way."""

	mode = "ok"

	def log_message(self, *args):
		pass

	def do_POST(self):
		self.rfile.read(int(self.headers.get("Content-Length") or 0))
		if self.mode == "slow_headers":
			time.sleep(5)
		if self.mode == "redirect":
			self.send_response(302)
			self.send_header("Location", "https://elsewhere.example/")
			self.end_headers()
			return
		self.send_response(200)
		if self.mode == "big":
			self.send_header("Content-Length", str(egress.MAX_RESPONSE * 4))
		self.end_headers()
		if self.mode == "drip":
			for _ in range(50):
				self.wfile.write(b"x")
				self.wfile.flush()
				time.sleep(0.2)
		elif self.mode == "big":
			self.wfile.write(b"x" * egress.MAX_RESPONSE * 4)
		else:
			self.wfile.write(b"{}")


def serve(mode):
	handler = type("Handler", (Hostile,), {"mode": mode})
	server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
	threading.Thread(target=server.serve_forever, daemon=True).start()
	return server, f"http://127.0.0.1:{server.server_address[1]}{egress.NOTIFY_PATH}"


class TestBoundaries(base.TestConnector):
	def grant(self, **values):
		frappe.set_user("Administrator")
		settings = frappe.get_doc("RaqamFlow Connector Settings")
		row = next(r for r in settings.access if r.company == f.COMPANY)
		row.update(values)
		settings.save(ignore_permissions=True)
		access.clear_cache()
		frappe.set_user(f.USER)

	def test_integration_user_can_complete_an_oauth_sign_in_but_write_nothing_else(self):
		for doctype in guard.SIGN_IN_RECORDS:
			guard.refuse_direct_write(frappe._dict(doctype=doctype))
		with self.assertRaises(frappe.PermissionError):
			guard.refuse_direct_write(frappe._dict(doctype="Item"))

	def test_raqamflow_oauth_client_admits_integration_users_and_system_users(self):
		frappe.set_user("Administrator")
		client = frappe.get_doc(
			{
				"doctype": "OAuth Client",
				"app_name": setup.RAQAMFLOW_CLIENT,
				"scopes": "all openid",
				"redirect_uris": "https://rf.example.test/callback",
				"default_redirect_uri": "https://rf.example.test/callback",
				"grant_type": "Authorization Code",
				"response_type": "Code",
			}
		).insert(ignore_permissions=True)
		other = frappe.get_doc(
			{
				"doctype": "OAuth Client",
				"app_name": "Another app",
				"scopes": "all",
				"redirect_uris": "https://other.example.test/callback",
				"default_redirect_uri": "https://other.example.test/callback",
				"grant_type": "Authorization Code",
				"response_type": "Code",
			}
		).insert(ignore_permissions=True)
		try:
			roles = {r.role for r in client.allowed_roles}
			self.assertIn(setup.ROLE, roles)
			self.assertGreater(len(roles), 1)
			self.assertTrue(client.user_has_allowed_role(f.USER))
			self.assertNotIn(setup.ROLE, {r.role for r in other.allowed_roles})
			self.assertFalse(other.user_has_allowed_role(f.USER))
		finally:
			frappe.delete_doc("OAuth Client", client.name, ignore_permissions=True, force=True)
			frappe.delete_doc("OAuth Client", other.name, ignore_permissions=True, force=True)
			frappe.set_user(f.USER)

	def test_discovery_probe_accepts_only_the_connection_check_shape(self):
		probe = {"fields": '["name"]', "limit_page_length": 1}
		self.assertTrue(guard.allowed_request("/api/resource/Item", "GET", probe))
		self.assertTrue(
			guard.allowed_request(
				"/api/resource/Item",
				"GET",
				{**probe, "limit_start": 0, "order_by": "name asc", "filters": "[]"},
			)
		)
		for extra in (
			{"limit_start": 1},
			{"order_by": "modified desc"},
			{"or_filters": "[]"},
			{"group_by": "item_group"},
			{"limit_page_length": 2},
			{"fields": '["name","item_group"]'},
		):
			self.assertFalse(guard.allowed_request("/api/resource/Item", "GET", {**probe, **extra}), extra)

	def test_integration_user_reaches_only_the_connector_and_read_endpoints(self):
		self.assertTrue(guard.allowed_request("/api/method/raqamflow_connector.api.v1.execute", "POST"))
		self.assertTrue(
			guard.allowed_request("/api/resource/Item", "GET", {"fields": '["name"]', "limit_page_length": 1})
		)
		self.assertTrue(guard.allowed_request("/api/resource/Company/X", "GET"))
		self.assertTrue(guard.allowed_request("/api/method/frappe.integrations.oauth2.authorize", "GET"))
		self.assertTrue(guard.allowed_request("/login", "GET"))
		for case in (
			("/api/resource/Item", "POST"),
			("/api/resource/Sales Invoice/SINV-1", "PUT"),
			("/api/resource/Item/X", "DELETE"),
			("/api/method/frappe.client.set_value", "POST"),
			("/api/method/frappe.client.save", "POST"),
			("/api/method/frappe.client.submit", "POST"),
			("/api/method/frappe.client.cancel", "POST"),
			("/api/method/frappe.client.delete", "POST"),
			("/api/method/frappe.client.rename_doc", "POST"),
			("/api/method/frappe.client.bulk_update", "POST"),
			("/api/method/frappe.desk.form.save.savedocs", "POST"),
			("/api/method/frappe.desk.doctype.bulk_update.bulk_update.submit_cancel_or_update_docs", "POST"),
			("/api/method/frappe.core.doctype.data_import.data_import.form_start_import", "POST"),
			("/api/method/run_doc_method", "POST"),
			("/api/v2/document/Item/X", "PUT"),
			("/app/item", "GET"),
			("/api/resource/Item", "GET"),
			("/api/resource/Item/X", "GET"),
			("/api/resource/Customer", "GET", {"fields": '["name","customer_name"]', "limit_page_length": 1}),
			("/api/resource/Item Price", "GET", {"fields": '["name"]', "limit_page_length": 20}),
			("/api/resource/Item Barcode", "GET", {"fields": '["name"]', "limit_page_length": 1}),
			("/api/method/frappe.client.get_list", "POST"),
			("/api/method/frappe.client.get", "POST"),
			("/api/method/frappe.client.get_value", "POST"),
			("/api/method/frappe.client.get_count", "POST"),
			("/api/method/frappe.desk.search.search_link", "POST"),
			("/api/method/frappe.client.get_doc_permissions", "POST", {"doctype": "Item", "docname": "X"}),
			("/api/method/frappe.client.has_permission", "POST", {"doctype": "Item", "docname": "X"}),
			("/printview", "GET"),
		):
			self.assertFalse(guard.allowed_request(*case), case)

	def test_request_boundary_refuses_a_native_write_even_with_native_rights(self):
		request = SimpleNamespace(path="/api/method/frappe.client.set_value", method="POST")
		with patch.object(frappe.local, "request", request, create=True):
			with self.assertRaises(frappe.PermissionError):
				guard.request_boundary()
		self.grant(enabled=0)
		with patch.object(frappe.local, "request", request, create=True):
			with self.assertRaises(frappe.PermissionError):
				guard.request_boundary()

	def test_shared_customers_need_an_approved_scope(self):
		self.grant(master_scope="Not approved")
		self.refused("site_scope_not_approved", reads.search, "Customer", f.COMPANY)
		self.refused(
			"site_scope_not_approved",
			self.run_op,
			"sales_order.create",
			{
				"customer": self.customer,
				"delivery_date": add_days(nowdate(), 2),
				"items": [{"item_code": self.item, "qty": 1, "rate": 10}],
			},
		)
		self.assertEqual(reads.search("Warehouse", f.COMPANY)["ok"], True)

	def test_selected_groups_hide_records_outside_them(self):
		frappe.set_user("Administrator")
		group = frappe.db.get_value("Customer", self.customer, "customer_group")
		other = (
			frappe.get_all(
				"Customer Group", filters={"is_group": 0, "name": ["!=", group]}, pluck="name", limit=1
			)
			or [None]
		)[0]
		if not other:
			self.skipTest("needs a second customer group")
		self.grant(master_scope="Selected groups", customer_group=other)
		found = reads.lookup("Customer", f.COMPANY, [self.customer])
		self.assertEqual(found["rows"], [])
		self.grant(customer_group=group)
		self.assertEqual(
			[r["name"] for r in reads.lookup("Customer", f.COMPANY, [self.customer])["rows"]], [self.customer]
		)

	def test_native_reads_follow_the_sharing_scope(self):
		self.grant(master_scope="Not approved")
		self.assertEqual(frappe.get_list("Customer", filters={"name": self.customer}), [])
		self.assertEqual(frappe.get_list("Item", filters={"name": self.item}), [])
		self.assertFalse(frappe.has_permission("Customer", "read", doc=self.customer))
		self.assertFalse(frappe.has_permission("Item", "read", doc=self.item))
		self.grant(master_scope="All site records")
		self.assertEqual([r.name for r in frappe.get_list("Item", filters={"name": self.item})], [self.item])
		self.assertTrue(frappe.has_permission("Customer", "read", doc=self.customer))

	def test_native_reads_of_other_users_are_unchanged(self):
		self.grant(master_scope="Not approved")
		frappe.set_user("Administrator")
		self.assertEqual(guard.scope_condition("Item"), "")
		self.assertTrue(guard.scope_permission(frappe.get_doc("Item", self.item)))

	def test_receipt_lines_are_matched_by_remote_row_and_checked(self):
		po = self.run_op(
			"purchase_order.create",
			{
				"supplier": self.supplier,
				"schedule_date": add_days(nowdate(), 3),
				"set_warehouse": f.warehouse(),
				"items": [{"item_code": self.item, "qty": 4, "rate": 90}],
			},
		)["document"]
		if self.awaiting(
			"Purchase Order", po, "purchase_receipt.create", {"against_purchase_order": po["name"]}
		):
			return
		row = po["lines"][0]["name"]
		self.refused(
			"line_values_differ",
			self.run_op,
			"purchase_receipt.create",
			{"against_purchase_order": po["name"], "lines": [{"row": row, "qty": 1, "rate": 95}]},
		)
		pr = self.run_op(
			"purchase_receipt.create",
			{
				"against_purchase_order": po["name"],
				"lines": [{"row": row, "qty": 1, "rate": 90, "item_code": self.item}],
				"expected_grand_total": 90,
			},
		)["document"]
		self.assertEqual([l["purchase_order_item"] for l in pr["lines"]], [row])
		self.cancel("Purchase Receipt", pr["name"])

	def egress_post(self, url, seconds=2):
		with (
			patch.object(egress, "development", return_value=True),
			patch.object(egress, "DEADLINE_SECONDS", seconds),
		):
			started = time.monotonic()
			try:
				egress.post(url, b"{}", {"Content-Type": "application/json"})
				return "sent", time.monotonic() - started
			except egress.Blocked as blocked:
				return blocked.reason, time.monotonic() - started

	def test_hostile_receivers_are_cut_off_inside_one_deadline(self):
		for mode, reason in (
			("drip", "deadline"),
			("slow_headers", "deadline"),
			("redirect", "redirect_refused"),
			("big", "response_too_large"),
			("ok", "sent"),
		):
			server, url = serve(mode)
			try:
				got, took = self.egress_post(url)
			finally:
				server.shutdown()
			self.assertEqual(got, reason, mode)
			self.assertLess(took, 3.5, mode)

	def test_silent_listener_cannot_hold_the_connection(self):
		listener = socket.socket()
		listener.bind(("127.0.0.1", 0))
		listener.listen(1)
		try:
			got, took = self.egress_post(f"http://127.0.0.1:{listener.getsockname()[1]}{egress.NOTIFY_PATH}")
		finally:
			listener.close()
		self.assertEqual(got, "deadline")
		self.assertLess(took, 3.5)

	def test_dns_lookup_is_bounded(self):
		real = dns.resolver.Resolver

		def unreachable(*args, **kwargs):
			resolver = real(configure=False)
			resolver.nameservers = ["192.0.2.1"]
			return resolver

		with patch.object(dns.resolver, "Resolver", side_effect=unreachable):
			started = time.monotonic()
			with self.assertRaises(egress.Blocked) as ctx:
				egress.lookup("notify.example.com", egress.Deadline(10))
		self.assertIn(ctx.exception.reason, ("dns_timeout", "dns_failed"))
		self.assertLess(time.monotonic() - started, egress.DNS_SECONDS * 2 + 1)


for inherited in [n for n in dir(base.TestConnector) if n.startswith("test_")]:
	setattr(TestBoundaries, inherited, None)
