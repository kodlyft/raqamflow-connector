import frappe
from frappe.utils import flt

from raqamflow_connector import setup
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

	def grant(self, **values):
		super().grant(**values)
		if values.get("allow_price_write"):
			frappe.set_user("Administrator")
			setup.apply_recommended_permissions(f.USER)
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

	def test_recommended_permissions_give_selling_prices_no_cancel_right(self):
		self.grant(allow_price_write=1, allow_cancellations=1)
		frappe.set_user("Administrator")
		perm = frappe.db.get_value(
			"Custom DocPerm",
			{"parent": "Item Price", "role": setup.ROLE, "permlevel": 0},
			["write", "create", "cancel"],
			as_dict=True,
		)
		frappe.set_user(f.USER)
		self.assertEqual((perm.write, perm.create, perm.cancel), (1, 1, 0))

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

	def test_first_price_created_by_two_writers_at_once_is_created_once(self):
		import threading

		self.grant(allow_price_write=1)
		site, path = frappe.local.site, frappe.local.sites_path
		frappe.db.commit()
		start = threading.Barrier(2)
		results = []

		def run():
			frappe.init(site=site, sites_path=path)
			frappe.connect()
			frappe.set_user(f.USER)
			try:
				start.wait(10)
				self.set_price(150, None)
				frappe.db.commit()
				results.append("ok")
			except Exception as error:
				frappe.db.rollback()
				results.append(getattr(error, "code", type(error).__name__))
			finally:
				frappe.destroy()

		threads = [threading.Thread(target=run, daemon=True) for _ in range(2)]
		for thread in threads:
			thread.start()
		for thread in threads:
			thread.join(120)
		frappe.db.commit()
		self.assertEqual(frappe.db.count("Item Price", {"item_code": self.item, "price_list": PRICE_LIST}), 1)
		self.assertIn("ok", results)
		self.assertEqual(len(results), 2)

	def test_the_newest_price_in_force_is_the_one_compared_and_updated(self):
		from frappe.utils import add_days, nowdate

		self.grant(allow_price_write=1)
		frappe.set_user("Administrator")
		for value, start in ((90, add_days(nowdate(), -10)), (95, add_days(nowdate(), -1))):
			frappe.get_doc(
				{
					"doctype": "Item Price",
					"item_code": self.item,
					"price_list": PRICE_LIST,
					"price_list_rate": value,
					"valid_from": start,
				}
			).insert(ignore_permissions=True)
		frappe.set_user(f.USER)
		self.refused("price_changed_remotely", self.set_price, 120, 90)
		self.set_price(120, 95)
		rates = sorted(
			flt(r)
			for r in frappe.get_all(
				"Item Price",
				filters={"item_code": self.item, "price_list": PRICE_LIST},
				pluck="price_list_rate",
			)
		)
		self.assertEqual(rates, [90, 120])
