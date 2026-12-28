import frappe
from frappe.utils import nowdate

COMPANY = "RFC Test Co"
ABBR = "RFCT"
OTHER_COMPANY = "RFC Other Co"
OTHER_ABBR = "RFCO"
USER = "rfc-integration@example.com"
OTHER_USER = "rfc-other@example.com"
CUSTOMER = "RFC Customer"
SUPPLIER = "RFC Supplier"
ITEM = "RFC-ITEM-A"
BATCH_ITEM = "RFC-ITEM-BATCH"
SERVICE = "RFC-SERVICE"
TAG = "RF ERP-03 test"


def warehouse(abbr=ABBR):
	return f"Stores - {abbr}"


def ensure_company(name, abbr):
	if not frappe.db.exists("Company", name):
		frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": name,
				"abbr": abbr,
				"default_currency": "PKR",
				"country": "Pakistan",
				"create_chart_of_accounts_based_on": "Standard Template",
				"chart_of_accounts": "Standard",
			}
		).insert(ignore_permissions=True)
	return name


def ensure_user(email):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "RFC",
				"send_welcome_email": 0,
				"user_type": "System User",
				"bio": TAG,
			}
		).insert(ignore_permissions=True)
	return email


def leaf(doctype):
	return frappe.db.get_value(doctype, {"is_group": 0}, "name", order_by="name asc")


def item(code):
	return frappe.db.get_value("Item", {"item_name": code, "description": TAG}, "name") or code


def party(doctype, title):
	field = "customer_name" if doctype == "Customer" else "supplier_name"
	return frappe.db.get_value(doctype, {field: title}, "name") or title


def ensure_item(code, **extra):
	if not frappe.db.get_value("Item", {"item_name": code, "description": TAG}):
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": code,
				"item_name": code,
				"item_group": leaf("Item Group"),
				"stock_uom": "Nos",
				"is_stock_item": 1,
				"description": TAG,
				**extra,
			}
		)
		item.flags.ignore_mandatory = True
		item.insert(ignore_permissions=True)


def ensure_party(doctype, name):
	if party(doctype, name) == name and not frappe.db.exists(doctype, name):
		group_field = "customer_group" if doctype == "Customer" else "supplier_group"
		group = leaf("Customer Group" if doctype == "Customer" else "Supplier Group")
		doc = frappe.get_doc({"doctype": doctype, doctype.lower() + "_name": name, group_field: group})
		doc.flags.ignore_mandatory = True
		doc.insert(ignore_permissions=True)


def cash_account(company=COMPANY):
	return frappe.db.get_value(
		"Account", {"company": company, "account_type": "Cash", "is_group": 0, "account_name": "Cash"}, "name"
	) or frappe.db.get_value(
		"Account",
		{"company": company, "account_type": "Cash", "is_group": 0},
		"name",
		order_by="creation asc",
	)


def ensure_mode_of_payment(company):
	mop = frappe.get_doc("Mode of Payment", "Cash")
	if not any(row.company == company for row in mop.accounts):
		mop.append("accounts", {"company": company, "default_account": cash_account(company)})
		mop.save(ignore_permissions=True)


def ensure_stock(company, abbr, qty=1000):
	actual = (
		frappe.db.get_value("Bin", {"item_code": item(ITEM), "warehouse": warehouse(abbr)}, "actual_qty") or 0
	)
	if actual >= qty / 2:
		return
	entry = frappe.get_doc(
		{
			"doctype": "Stock Entry",
			"stock_entry_type": "Material Receipt",
			"company": company,
			"posting_date": nowdate(),
			"items": [
				{
					"item_code": item(ITEM),
					"qty": qty,
					"basic_rate": 100,
					"t_warehouse": warehouse(abbr),
					"conversion_factor": 1,
				}
			],
		}
	)
	entry.insert(ignore_permissions=True)
	entry.submit()


def ensure_pos_profile(company, abbr):
	name = f"RFC POS {abbr}"
	if not frappe.db.exists("POS Profile", name):
		frappe.get_doc(
			{
				"doctype": "POS Profile",
				"name": name,
				"__newname": name,
				"company": company,
				"warehouse": warehouse(abbr),
				"currency": "PKR",
				"selling_price_list": "Standard Selling",
				"write_off_account": frappe.db.get_value("Company", company, "write_off_account")
				or frappe.db.get_value("Account", {"company": company, "account_name": "Write Off"}, "name"),
				"write_off_cost_center": frappe.db.get_value("Company", company, "cost_center"),
				"customer": party("Customer", CUSTOMER),
				"payments": [{"mode_of_payment": "Cash", "default": 1}],
			}
		).insert(ignore_permissions=True)
	return name


def setup_access(**flags):
	from raqamflow_connector import setup

	settings = frappe.get_doc("RaqamFlow Connector Settings")
	settings.enabled = 1
	settings.set("access", [])
	defaults = {
		"master_scope": "All site records",
		"allow_master_read": 1,
		"allow_stock_read": 1,
		"allow_account_read": 1,
		"allow_sales_orders": 1,
		"allow_delivery_notes": 1,
		"allow_sales_invoices": 1,
		"allow_payments": 1,
		"allow_returns": 1,
		"allow_cancellations": 1,
		"allow_purchasing": 1,
		"allow_pos": 1,
	}
	defaults.update(flags)
	settings.append("access", {"integration_user": USER, "company": COMPANY, "enabled": 1, **defaults})
	settings.append(
		"access", {"integration_user": OTHER_USER, "company": OTHER_COMPANY, "enabled": 1, **defaults}
	)
	settings.save(ignore_permissions=True)
	setup.apply_recommended_permissions(USER)
	setup.apply_recommended_permissions(OTHER_USER)


def ensure_all():
	frappe.set_user("Administrator")
	for name, abbr in ((COMPANY, ABBR), (OTHER_COMPANY, OTHER_ABBR)):
		ensure_company(name, abbr)
	ensure_user(USER)
	ensure_user(OTHER_USER)
	ensure_item(ITEM)
	ensure_item(SERVICE, is_stock_item=0)
	if frappe.db.get_single_value("Stock Settings", "enable_serial_and_batch_no_for_item") != 0:
		try:
			ensure_item(BATCH_ITEM, has_batch_no=1, create_new_batch=1, batch_number_series="RFCB-.####")
		except frappe.ValidationError:
			frappe.db.rollback()
	ensure_party("Customer", CUSTOMER)
	ensure_party("Supplier", SUPPLIER)
	frappe.db.commit()
	for name, abbr in ((COMPANY, ABBR), (OTHER_COMPANY, OTHER_ABBR)):
		ensure_mode_of_payment(name)
		ensure_stock(name, abbr)
		frappe.db.commit()
		try:
			ensure_pos_profile(name, abbr)
		except ImportError:
			frappe.db.rollback()
			frappe.log_error(title="RFC fixtures: POS Profile skipped, broken app on this site")
	setup_access()
	frappe.db.commit()


def ensure_account(company, abbr, account_name, parent_type, account_type=None, root_type=None):
	name = f"{account_name} - {abbr}"
	if frappe.db.exists("Account", name):
		return name
	filters = {"company": company, "is_group": 1}
	if parent_type:
		filters["account_type"] = parent_type
	if root_type:
		filters["root_type"] = root_type
	parent = frappe.db.get_value("Account", filters, "name", order_by="lft desc")
	frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": account_name,
			"company": company,
			"parent_account": parent,
			"is_group": 0,
			"account_type": account_type,
		}
	).insert(ignore_permissions=True)
	return name


def clearing_account(company=COMPANY, abbr=ABBR):
	return ensure_account(company, abbr, "RFC Courier Clearing", None, "Cash", "Asset")


def courier_fee_account(company=COMPANY, abbr=ABBR):
	return ensure_account(company, abbr, "RFC Courier Charges", None, None, "Expense")
