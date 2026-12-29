import frappe
from frappe.utils import cint, flt, get_datetime, getdate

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


def changes(doctype, company, after_modified=None, after_name=None, limit=MAX_PAGE, mode=None) -> dict:
	feed = FEEDS.get(doctype)
	if not feed:
		raise access.Refusal("unsupported_feed", 400)
	if mode not in (None, "", "snapshot"):
		raise access.Refusal("unsupported_mode", 400)
	snapshot = mode == "snapshot"
	read_at = str(frappe.utils.now_datetime())
	grant = access.company_row(company, feed["flag"])
	limit = max(1, min(cint(limit) or MAX_PAGE, MAX_PAGE))
	filters = list(access.shared_filter(grant, doctype))
	if doctype in access.BY_ITEM:
		access.shared_groups(grant, "Item")
	or_filters = None
	if snapshot:
		if after_name:
			filters.append(["name", ">", str(after_name)])
	elif after_modified:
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
			return {"ok": True, "rows": [], "next": None, "more": False, "read_at": read_at}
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
			order_by="name asc" if snapshot else "modified asc, name asc",
			limit=limit + 1,
		)
	more = len(rows) > limit
	rows = rows[:limit]
	if snapshot:
		cursor = {"after_name": rows[-1]["name"]} if rows else None
	else:
		cursor = (
			{"after_modified": str(rows[-1]["modified"]), "after_name": rows[-1]["name"]} if rows else None
		)
	rows = access.visible_rows(grant, doctype, rows)
	for row in rows:
		row["modified"] = str(row["modified"])
		for key, value in list(row.items()):
			if hasattr(value, "isoformat"):
				row[key] = str(value)
	return {"ok": True, "rows": rows, "next": cursor, "more": more, "read_at": read_at}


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
	"item_code",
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


REPORT_ROWS = 1000
BUCKETS = ((30, "0-30"), (60, "31-60"), (90, "61-90"))


def masked(row, party_type, names) -> dict:
	"""Parties outside the grant's sharing scope stay in the totals but are not named."""
	try:
		allowed = access.allowed(row, party_type, names) if party_type in access.SHARED else set(names)
	except access.Refusal:
		allowed = set()
	return {n: (n if n in allowed else None) for n in names}


def report_dates(filters):
	try:
		start = getdate(filters.get("from_date")) if filters.get("from_date") else None
		end = getdate(filters.get("to_date")) if filters.get("to_date") else getdate()
	except Exception:
		raise access.Refusal("invalid_filters", 400)
	if start and start > end:
		raise access.Refusal("invalid_filters", 400)
	return start, end


def outstanding_report(row, company, party_type):
	doctype = "Sales Invoice" if party_type == "Customer" else "Purchase Invoice"
	field = "customer" if party_type == "Customer" else "supplier"
	today = getdate()
	invoices = frappe.get_list(
		doctype,
		filters={"company": company, "docstatus": 1, "outstanding_amount": ["!=", 0]},
		fields=[f"{field} as party", "due_date", "posting_date", "outstanding_amount"],
		limit=50000,
	)
	names = masked(row, party_type, sorted({i.party for i in invoices}))
	grouped = {}
	for inv in invoices:
		key = names.get(inv.party) or ""
		entry = grouped.setdefault(
			key,
			{"party": key or None, "total": 0, "0-30": 0, "31-60": 0, "61-90": 0, "90+": 0, "invoices": 0},
		)
		age = (today - getdate(inv.due_date or inv.posting_date)).days
		bucket = next((label for days, label in BUCKETS if age <= days), "90+")
		entry[bucket] += flt(inv.outstanding_amount)
		entry["total"] += flt(inv.outstanding_amount)
		entry["invoices"] += 1
	return sorted(grouped.values(), key=lambda e: (-abs(e["total"]), e["party"] or "~"))


def history(row, company, doctype, filters):
	start, end = report_dates(filters)
	party = {"Sales Invoice": ("customer", "Customer"), "Purchase Invoice": ("supplier", "Supplier")}.get(
		doctype
	)
	conditions = {"company": company, "docstatus": 1, "posting_date": ["<=", end]}
	if start:
		conditions["posting_date"] = ["between", [start, end]]
	if doctype == "Payment Entry":
		fields = [
			"name",
			"posting_date",
			"payment_type",
			"party_type",
			"party",
			"paid_amount",
			"mode_of_payment",
			"reference_no",
		]
	else:
		fields = [
			"name",
			"posting_date",
			"due_date",
			f"{party[0]} as party",
			"grand_total",
			"outstanding_amount",
			"status",
			"is_return",
		]
	rows = frappe.get_list(
		doctype,
		filters=conditions,
		fields=fields,
		order_by="posting_date desc, name desc",
		limit=REPORT_ROWS + 1,
	)
	more = len(rows) > REPORT_ROWS
	rows = rows[:REPORT_ROWS]
	if doctype == "Payment Entry":
		for kind in ("Customer", "Supplier"):
			names = masked(row, kind, sorted({r.party for r in rows if r.party_type == kind and r.party}))
			for r in rows:
				if r.party_type == kind:
					r.party = names.get(r.party)
	else:
		names = masked(row, party[1], sorted({r.party for r in rows if r.party}))
		for r in rows:
			r.party = names.get(r.party)
	return plain(rows), more


def summary_report(company, doctype, filters):
	start, end = report_dates(filters)
	conditions = {"company": company, "docstatus": 1, "posting_date": ["<=", end]}
	if start:
		conditions["posting_date"] = ["between", [start, end]]
	months = {}
	for r in frappe.get_list(
		doctype, filters=conditions, fields=["posting_date", "grand_total", "is_return"], limit=100000
	):
		key = str(getdate(r.posting_date))[:7]
		entry = months.setdefault(
			key, {"month": key, "documents": 0, "returns": 0, "total": 0, "returned": 0}
		)
		if r.is_return:
			entry["returns"] += 1
			entry["returned"] += flt(r.grand_total)
		else:
			entry["documents"] += 1
		entry["total"] += flt(r.grand_total)
	return sorted(months.values(), key=lambda e: e["month"])


def ledger_report(row, company, filters):
	account = filters.get("account")
	if not isinstance(account, str) or frappe.db.get_value("Account", account, "company") != company:
		raise access.Refusal("invalid_account", 400)
	if frappe.db.get_value("Account", account, "is_group"):
		raise access.Refusal("invalid_account", 400)
	start, end = report_dates(filters)
	base = {"company": company, "account": account, "is_cancelled": 0}
	opening = 0
	if start:
		before = frappe.get_list(
			"GL Entry",
			filters={**base, "posting_date": ["<", start]},
			fields=["debit", "credit"],
			limit=200000,
		)
		opening = sum(flt(r.debit) - flt(r.credit) for r in before)
	conditions = {**base, "posting_date": ["between", [start, end]] if start else ["<=", end]}
	entries = frappe.get_list(
		"GL Entry",
		filters=conditions,
		fields=[
			"posting_date",
			"voucher_type",
			"voucher_no",
			"debit",
			"credit",
			"party_type",
			"party",
			"remarks",
		],
		order_by="posting_date asc, creation asc",
		limit=REPORT_ROWS + 1,
	)
	more = len(entries) > REPORT_ROWS
	entries = entries[:REPORT_ROWS]
	for kind in ("Customer", "Supplier"):
		names = masked(row, kind, sorted({e.party for e in entries if e.party_type == kind and e.party}))
		for e in entries:
			if e.party_type == kind:
				e.party = names.get(e.party)
	balance = opening
	for e in entries:
		balance += flt(e.debit) - flt(e.credit)
		e.balance = balance
		e.remarks = (e.remarks or "")[:140]
	return {"opening": opening, "closing": balance, "rows": plain(entries), "more": more}


def report(company, name, filters=None) -> dict:
	"""Fixed, company-scoped finance reports computed from the books' own posted documents."""
	row = access.company_row(company, "allow_account_read")
	filters = filters if isinstance(filters, dict) else {}
	read_at = str(frappe.utils.now_datetime())
	if name in ("receivable", "payable"):
		return {
			"ok": True,
			"read_at": read_at,
			"rows": outstanding_report(row, company, "Customer" if name == "receivable" else "Supplier"),
		}
	if name in ("sales_invoices", "purchase_invoices", "payments"):
		doctype = {
			"sales_invoices": "Sales Invoice",
			"purchase_invoices": "Purchase Invoice",
			"payments": "Payment Entry",
		}[name]
		rows, more = history(row, company, doctype, filters)
		return {"ok": True, "read_at": read_at, "rows": rows, "more": more}
	if name in ("sales_summary", "purchase_summary"):
		return {
			"ok": True,
			"read_at": read_at,
			"rows": summary_report(
				company, "Sales Invoice" if name == "sales_summary" else "Purchase Invoice", filters
			),
		}
	if name == "account_ledger":
		return {"ok": True, "read_at": read_at, **ledger_report(row, company, filters)}
	raise access.Refusal("unsupported_report", 400)
