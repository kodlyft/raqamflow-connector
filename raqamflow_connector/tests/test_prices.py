import frappe
from frappe.utils import flt

from raqamflow_connector.tests import fixtures as f
from raqamflow_connector.tests import test_boundaries as boundaries
from raqamflow_connector.tests import test_connector as base
from raqamflow_connector.tests.test_connector import op_id

PRICE_LIST = "RFC Selling"


def price_list():
	if not frappe.db.exists("Price List", PRICE_LIST):
		frappe.set_user("Administrator")
		frappe.get_doc(
			{
				"doctype": "Price List",
				"price_list_name": PRICE_LIST,
				"currency": frappe.get_cached_value("Company", f.COMPANY, "default_currency"),
				"selling": 1,
				"enabled": 1,
			}
		).insert(ignore_permissions=True)
		frappe.set_user(f.USER)
	return PRICE_LIST


def rate(item):
	return frappe.db.get_value("Item Price", {"item_code": item, "price_list": PRICE_LIST}, "price_list_rate")


class TestPrices(boundaries.TestBoundaries):
	for name in [n for n in dir(boundaries.TestBoundaries) if n.startswith("test_")]:
		locals()[name] = None

	def setUp(self):
		if not frappe.db.has_column("RaqamFlow Connector Access", "allow_price_write"):
			self.skipTest("allow_price_write is not synced on this site (connector schema pending)")
		super().setUp()
		price_list()
		frappe.set_user("Administrator")
		frappe.db.delete("Item Price", {"item_code": self.item, "price_list": PRICE_LIST})
		frappe.set_user(f.USER)

	def set_price(self, value, previous, operation_id=None):
		return self.run_op(
			"item_price.set",
			{
				"item_code": self.item,
				"price_list": PRICE_LIST,
				"price_list_rate": value,
				"previous_rate": previous,
			},
			operation_id,
		)

	def test_price_write_needs_its_own_grant(self):
		self.grant(allow_price_write=0)
		self.refused("capability_not_granted", self.set_price, 100, None)

	def test_price_is_set_with_compare_and_set_and_replays_once(self):
		self.grant(allow_price_write=1)
		first_id = op_id("price")
		first = self.set_price(100, None, first_id)["document"]
		self.assertEqual(flt(rate(self.item)), 100)
		self.assertEqual(self.set_price(100, None, first_id)["document"]["name"], first["name"])
		self.refused("price_changed_remotely", self.set_price, 120, None)
		self.refused("price_changed_remotely", self.set_price, 120, 90)
		self.set_price(120, 100)
		self.assertEqual(flt(rate(self.item)), 120)
		self.assertEqual(frappe.db.count("Item Price", {"item_code": self.item, "price_list": PRICE_LIST}), 1)

	def test_price_write_respects_the_sharing_scope(self):
		self.grant(allow_price_write=1, master_scope="Not approved")
		self.refused("site_scope_not_approved", self.set_price, 100, None)
