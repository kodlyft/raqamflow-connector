import frappe
from frappe.utils import cint, get_datetime

from raqamflow_connector import access

MAX_PAGE = 500

FEEDS = {
	"Item": {
		"flag": "allow_master_read",
		"fields": [
			"item_name",
			"item_group",
			"stock_uom",
			"disabled",
			"is_stock_item",
			"has_variants",
			"variant_of",
			"has_batch_no",
			"has_serial_no",
		],
		"company": None,
	},
	"Item Barcode": {
		"flag": "allow_master_read",
		"fields": ["parent", "barcode", "uom"],
		"company": None,
		"child_of": "Item",
	},
	"UOM Conversion Detail": {
		"flag": "allow_master_read",
		"fields": ["parent", "uom", "conversion_factor"],
		"company": None,
		"child_of": "Item",
	},
	"Customer": {
		"flag": "allow_master_read",
		"fields": ["customer_name", "customer_group", "territory", "disabled", "default_currency"],
		"company": None,
	},
	"Supplier": {
		"flag": "allow_master_read",
		"fields": ["supplier_name", "supplier_group", "disabled", "default_currency"],
		"company": None,
	},
	"Warehouse": {
		"flag": "allow_master_read",
		"fields": ["warehouse_name", "is_group", "parent_warehouse", "disabled"],
		"company": "company",
	},
	"Price List": {
		"flag": "allow_master_read",
		"fields": ["price_list_name", "currency", "selling", "buying", "enabled"],
		"company": None,
	},
	"Item Price": {
		"flag": "allow_master_read",
		"fields": [
			"item_code",
			"price_list",
			"price_list_rate",
			"currency",
			"uom",
			"valid_from",
			"valid_upto",
			"customer",
			"supplier",
		],
		"company": None,
	},
	"Mode of Payment": {
		"flag": "allow_master_read",
		"fields": ["mode_of_payment", "type", "enabled"],
		"company": None,
	},
	"POS Profile": {
		"flag": "allow_master_read",
		"fields": ["warehouse", "currency", "disabled", "selling_price_list", "customer"],
		"company": "company",
	},
	"Bin": {
		"flag": "allow_stock_read",
		"fields": [
			"item_code",
			"warehouse",
			"actual_qty",
			"reserved_qty",
			"ordered_qty",
			"projected_qty",
			"reserved_stock",
		],
		"company": "warehouse",
	},
	"Item Group": {
		"flag": "allow_master_read",
		"fields": ["item_group_name", "is_group", "parent_item_group"],
		"company": None,
	},
	"UOM": {
		"flag": "allow_master_read",
		"fields": ["uom_name", "enabled", "must_be_whole_number"],
		"company": None,
	},
	"Customer Group": {
		"flag": "allow_master_read",
		"fields": ["customer_group_name", "is_group"],
		"company": None,
	},
	"Supplier Group": {
		"flag": "allow_master_read",
		"fields": ["supplier_group_name", "is_group"],
		"company": None,
	},
	"Currency": {"flag": "allow_master_read", "fields": ["currency_name", "enabled"], "company": None},
	"Sales Taxes and Charges Template": {
		"flag": "allow_account_read",
		"fields": ["title", "is_default", "disabled", "tax_category"],
		"company": "company",
	},
	"Purchase Taxes and Charges Template": {
		"flag": "allow_account_read",
		"fields": ["title", "is_default", "disabled", "tax_category"],
		"company": "company",
	},
	"Account": {
		"flag": "allow_account_read",
		"fields": [
			"account_name",
			"account_number",
			"root_type",
			"account_type",
			"is_group",
			"parent_account",
			"account_currency",
			"disabled",
		],
		"company": "company",
	},
	"Cost Center": {
		"flag": "allow_account_read",
		"fields": ["cost_center_name", "is_group", "parent_cost_center", "disabled"],
		"company": "company",
	},
}


def changes(doctype, company, after_modified=None, after_name=None, limit=MAX_PAGE) -> dict:
	feed = FEEDS.get(doctype)
	if not feed:
		raise access.Refusal("unsupported_feed", 400)
	grant = access.company_row(company, feed["flag"])
	limit = max(1, min(cint(limit) or MAX_PAGE, MAX_PAGE))
	filters = list(access.shared_filter(grant, doctype))
	if doctype in access.BY_ITEM:
		access.shared_groups(grant, "Item")
	or_filters = None
	if after_modified:
		try:
			mark = get_datetime(after_modified)
		except Exception:
			raise access.Refusal("invalid_cursor", 400)
		filters.append(["modified", ">=", mark])
		or_filters = [["modified", ">", mark], ["name", ">", str(after_name or "")]]
	if feed["company"] == "company":
		filters.append(["company", "=", company])
	elif feed["company"] == "warehouse":
		warehouses = frappe.get_all("Warehouse", filters={"company": company}, pluck="name")
		if not warehouses:
			return {"ok": True, "rows": [], "next": None, "more": False}
		filters.append(["warehouse", "in", warehouses])
	fields = ["name", "modified", *feed["fields"]]
	if feed.get("child_of"):
		if not frappe.has_permission(feed["child_of"], "read"):
			raise access.Refusal("permission_denied", 403)
		rows = frappe.get_all(
			doctype,
			filters=[*filters, ["parenttype", "=", feed["child_of"]]],
			or_filters=or_filters,
			fields=fields,
			order_by="modified asc, name asc",
			limit=limit + 1,
		)
	else:
		rows = frappe.get_list(
			doctype,
			filters=filters,
			or_filters=or_filters,
			fields=fields,
			order_by="modified asc, name asc",
			limit=limit + 1,
		)
	more = len(rows) > limit
	rows = rows[:limit]
	cursor = {"after_modified": str(rows[-1]["modified"]), "after_name": rows[-1]["name"]} if rows else None
	rows = access.visible_rows(grant, doctype, rows)
	for row in rows:
		row["modified"] = str(row["modified"])
		for key, value in list(row.items()):
			if hasattr(value, "isoformat"):
				row[key] = str(value)
	return {"ok": True, "rows": rows, "next": cursor, "more": more}


def outstanding(company, party_type, party=None, limit=200) -> dict:
	if party_type not in ("Customer", "Supplier"):
		raise access.Refusal("unsupported_party_type", 400)
	access.company_row(company, "allow_account_read")
	doctype = "Sales Invoice" if party_type == "Customer" else "Purchase Invoice"
	party_field = "customer" if party_type == "Customer" else "supplier"
	filters = {"company": company, "docstatus": 1, "outstanding_amount": ["!=", 0]}
	if party:
		filters[party_field] = party
	limit = max(1, min(cint(limit) or 200, MAX_PAGE))
	rows = frappe.get_list(
		doctype,
		filters=filters,
		fields=[
			"name",
			party_field + " as party",
			"posting_date",
			"due_date",
			"currency",
			"grand_total",
			"outstanding_amount",
			"is_return",
		],
		order_by="posting_date asc, name asc",
		limit=limit,
	)
	for row in rows:
		for key in ("posting_date", "due_date"):
			row[key] = str(row[key]) if row[key] else None
	return {"ok": True, "doctype": doctype, "rows": rows}


def document_status(doctype, name, company) -> dict:
	from raqamflow_connector import contract, documents

	if doctype not in contract.CANCELLABLE_DOCTYPES or not isinstance(name, str):
		raise access.Refusal("unsupported_doctype", 400)
	access.company_row(company)
	if not frappe.db.exists(doctype, {"name": name, "company": company}):
		return {"ok": True, "document": {"doctype": doctype, "name": name, "exists": False}}
	if not frappe.has_permission(doctype, "read", doc=name):
		raise access.Refusal("permission_denied", 403)
	return {"ok": True, "document": documents.summary(doctype, name)}


LABEL_FIELDS = {
	"Item": "item_name",
	"Customer": "customer_name",
	"Supplier": "supplier_name",
	"Warehouse": "warehouse_name",
	"Price List": "price_list_name",
	"Mode of Payment": "mode_of_payment",
	"POS Profile": "name",
	"Account": "account_name",
	"Cost Center": "cost_center_name",
	"Item Price": "item_code",
}
SEARCH_FILTERS = {
	"disabled",
	"is_group",
	"root_type",
	"account_type",
	"item_group",
	"customer_group",
	"supplier_group",
	"is_stock_item",
	"price_list",
	"currency",
	"selling",
	"buying",
	"enabled",
	"has_variants",
	"variant_of",
}
MAX_SEARCH = 100
MAX_LOOKUP = 200


def scoped(doctype, company):
	feed = FEEDS.get(doctype)
	if not feed or feed.get("child_of") or doctype == "Bin":
		raise access.Refusal("unsupported_feed", 400)
	grant = access.company_row(company, feed["flag"])
	filters = [["company", "=", company]] if feed["company"] == "company" else []
	filters += access.shared_filter(grant, doctype)
	if doctype in access.BY_ITEM:
		access.shared_groups(grant, "Item")
	return feed, filters, grant


def plain(rows):
	for row in rows:
		for key, value in list(row.items()):
			if hasattr(value, "isoformat"):
				row[key] = str(value)
	return rows


def search(doctype, company, text=None, start=0, limit=50, filters=None) -> dict:
	feed, scope, grant = scoped(doctype, company)
	limit = max(1, min(cint(limit) or 50, MAX_SEARCH))
	start = max(0, cint(start))
	extra = []
	for key, value in (filters or {}).items() if isinstance(filters, dict) else []:
		if key not in SEARCH_FILTERS or key not in feed["fields"] or isinstance(value, (list, dict)):
			raise access.Refusal("unsupported_filter", 400, field=key)
		extra.append([key, "=", value])
	or_filters = None
	if text:
		if not isinstance(text, str) or len(text) > 140:
			raise access.Refusal("invalid_search", 400)
		like = f"%{text}%"
		or_filters = [["name", "like", like]]
		label = LABEL_FIELDS.get(doctype)
		if label and label != "name":
			or_filters.append([label, "like", like])
	rows = frappe.get_list(
		doctype,
		filters=[*scope, *extra],
		or_filters=or_filters,
		fields=["name", "modified", *feed["fields"]],
		order_by="name asc",
		start=start,
		limit=limit + 1,
	)
	more = len(rows) > limit
	return {
		"ok": True,
		"rows": plain(access.visible_rows(grant, doctype, rows[:limit])),
		"more": more,
		"start": start,
	}


def lookup(doctype, company, names=None) -> dict:
	feed, scope, grant = scoped(doctype, company)
	if not isinstance(names, list) or len(names) > MAX_LOOKUP or not all(isinstance(n, str) for n in names):
		raise access.Refusal("invalid_names", 400, limit=MAX_LOOKUP)
	if not names:
		return {"ok": True, "rows": []}
	rows = frappe.get_list(
		doctype,
		filters=[*scope, ["name", "in", names]],
		fields=["name", "modified", *feed["fields"]],
		limit=len(names),
	)
	return {"ok": True, "rows": plain(access.visible_rows(grant, doctype, rows))}
