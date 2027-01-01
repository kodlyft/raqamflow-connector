import frappe
from frappe.utils import cint, flt, getdate

from raqamflow_connector import access, contract

MAX_LINES = 500
MAX_ALLOCATIONS = 100
TOTAL_TOLERANCE = 0.005

ITEM_FIELDS = {
	"item_code",
	"qty",
	"rate",
	"uom",
	"conversion_factor",
	"warehouse",
	"discount_percentage",
	"discount_amount",
	"cost_center",
	"schedule_date",
	"delivery_date",
}
TAX_FIELDS = {
	"charge_type",
	"account_head",
	"rate",
	"tax_amount",
	"description",
	"included_in_print_rate",
	"cost_center",
}
LINE_FIELDS = {"line", "row", "qty", "item_code", "uom", "conversion_factor", "rate"}
LINE_CHECKS = ("item_code", "uom", "conversion_factor", "rate")
PAYMENT_FIELDS = {"mode_of_payment", "amount"}
ALLOCATION_FIELDS = {"reference_doctype", "reference_name", "allocated_amount"}

SELLING_HEADER = {
	"customer",
	"transaction_date",
	"delivery_date",
	"posting_date",
	"due_date",
	"po_no",
	"currency",
	"selling_price_list",
	"set_warehouse",
	"taxes_and_charges",
	"additional_discount_percentage",
	"discount_amount",
	"apply_discount_on",
	"cost_center",
	"customer_address",
	"shipping_address_name",
	"debit_to",
	"remarks",
	"lr_no",
	"lr_date",
	"transporter_name",
}
BUYING_HEADER = {
	"supplier",
	"transaction_date",
	"schedule_date",
	"posting_date",
	"due_date",
	"currency",
	"buying_price_list",
	"set_warehouse",
	"taxes_and_charges",
	"additional_discount_percentage",
	"discount_amount",
	"apply_discount_on",
	"cost_center",
	"bill_no",
	"bill_date",
	"supplier_delivery_note",
	"credit_to",
	"remarks",
}
CONTROL_FIELDS = {
	"items",
	"taxes",
	"submit",
	"expected_grand_total",
	"apply_pricing_rules",
	"lines",
	"update_stock",
}


def refuse(code, status=400, **detail):
	raise access.Refusal(code, status, **detail)


def check_keys(data, allowed, where):
	if not isinstance(data, dict):
		refuse("invalid_payload", where=where)
	unknown = sorted(set(data) - allowed)
	if unknown:
		refuse("unknown_fields", fields=unknown, where=where)


def positive(value, where):
	number = flt(value)
	if number <= 0:
		refuse("invalid_quantity", where=where)
	return number


def item_rows(payload, stock: bool):
	rows = payload.get("items")
	if not isinstance(rows, list) or not rows:
		refuse("items_required")
	if len(rows) > MAX_LINES:
		refuse("too_many_lines", limit=MAX_LINES)
	result = []
	for idx, row in enumerate(rows, 1):
		check_keys(row, ITEM_FIELDS, f"items[{idx}]")
		code = row.get("item_code")
		if not isinstance(code, str) or not code:
			refuse("item_code_required", where=f"items[{idx}]")
		clean = dict(row)
		clean["qty"] = positive(row.get("qty"), f"items[{idx}].qty")
		result.append(clean)
	guard_items([r["item_code"] for r in result], stock)
	return result


def guard_items(codes, stock: bool):
	codes = sorted(set(codes))
	found = {
		r.name: r
		for r in frappe.get_all(
			"Item",
			filters={"name": ["in", codes]},
			fields=["name", "disabled", "is_stock_item", "has_batch_no", "has_serial_no"],
		)
	}
	missing = [c for c in codes if c not in found]
	if missing:
		refuse("unknown_items", 422, items=missing[:20])
	disabled = [c for c in codes if found[c].disabled]
	if disabled:
		refuse("disabled_items", 422, items=disabled[:20])
	if not stock:
		return
	tracked = [
		c for c in codes if found[c].is_stock_item and (found[c].has_batch_no or found[c].has_serial_no)
	]
	if tracked:
		refuse("batch_serial_unsupported", 422, items=tracked[:20])
	bundles = frappe.get_all(
		"Product Bundle", filters={"new_item_code": ["in", codes], "disabled": 0}, pluck="new_item_code"
	)
	if bundles:
		refuse("product_bundle_unsupported", 422, items=bundles[:20])


def tax_rows(payload):
	rows = payload.get("taxes") or []
	if not isinstance(rows, list) or len(rows) > 50:
		refuse("invalid_taxes")
	result = []
	for idx, row in enumerate(rows, 1):
		check_keys(row, TAX_FIELDS, f"taxes[{idx}]")
		if row.get("charge_type") not in ("Actual", "On Net Total"):
			refuse("unsupported_charge_type", where=f"taxes[{idx}]")
		if not row.get("account_head") or not row.get("description"):
			refuse("tax_account_required", where=f"taxes[{idx}]")
		result.append(dict(row))
	return result


def line_rows(payload):
	"""Wanted quantities keyed by source row name (stable) or source line position, with optional values to check."""
	rows = payload.get("lines")
	if rows is None:
		return None
	if not isinstance(rows, list) or not rows or len(rows) > MAX_LINES:
		refuse("invalid_lines")
	result = {}
	for idx, row in enumerate(rows, 1):
		check_keys(row, LINE_FIELDS, f"lines[{idx}]")
		if row.get("row") is not None:
			key = row["row"]
			if not isinstance(key, str) or not key or ("line" in row):
				refuse("invalid_line", where=f"lines[{idx}]")
		else:
			key = cint(row.get("line"))
			if key <= 0:
				refuse("invalid_line", where=f"lines[{idx}]")
		if key in result:
			refuse("invalid_line", where=f"lines[{idx}]")
		result[key] = {
			"qty": positive(row.get("qty"), f"lines[{idx}].qty"),
			**{k: row[k] for k in LINE_CHECKS if k in row},
		}
	return result


def source_doc(doctype, name, company, field="company"):
	if not isinstance(name, str) or not name:
		refuse("source_required", doctype=doctype)
	if not frappe.db.exists(doctype, name):
		refuse("source_not_found", 404, doctype=doctype)
	doc = frappe.get_doc(doctype, name)
	if doc.get(field) != company:
		refuse("source_not_found", 404, doctype=doctype)
	doc.check_permission("read")
	if doc.docstatus != 1:
		refuse("source_not_submitted", 422, doctype=doctype)
	return doc


def pick_lines(target, source, link_field, lines, negative=False):
	if lines is None:
		return
	by_row = all(isinstance(k, str) for k in lines)
	index = {row.name: (row.name if by_row else row.idx) for row in source.items}
	kept = []
	for row in target.items:
		line = index.get(row.get(link_field))
		if line not in lines:
			continue
		wanted = lines.pop(line)
		available = abs(flt(row.qty))
		if wanted["qty"] - available > 1e-9:
			refuse("qty_exceeds_remaining", 422, line=line, remaining=available)
		for key in LINE_CHECKS:
			if key not in wanted:
				continue
			mine = row.get(key)
			differs = (
				abs(flt(mine) - flt(wanted[key])) > TOTAL_TOLERANCE
				if key in ("rate", "conversion_factor")
				else mine != wanted[key]
			)
			if differs:
				refuse("line_values_differ", 422, line=line, field=key)
		row.qty = -wanted["qty"] if negative else wanted["qty"]
		kept.append(row)
	if lines:
		refuse("line_not_available", 422, lines=sorted(str(line) for line in lines))
	target.set("items", kept)
	for idx, row in enumerate(target.items, 1):
		row.idx = idx


def guard_mapped_items(doc, stock: bool):
	guard_items([row.item_code for row in doc.items], stock)


def header(payload, allowed):
	check_keys(
		payload,
		allowed
		| CONTROL_FIELDS
		| {
			"against_sales_order",
			"against_delivery_note",
			"against_purchase_order",
			"against_purchase_receipt",
			"return_against",
			"pos_profile",
			"payments",
		},
		"payload",
	)
	return {k: v for k, v in payload.items() if k in allowed}


def build(doctype, company, payload, allowed, stock):
	doc = frappe.new_doc(doctype)
	doc.company = company
	doc.update(header(payload, allowed))
	for row in item_rows(payload, stock):
		doc.append("items", row)
	for row in tax_rows(payload):
		doc.append("taxes", row)
	return doc


def pricing(doc, payload):
	if doc.meta.has_field("ignore_pricing_rule"):
		doc.ignore_pricing_rule = 0 if payload.get("apply_pricing_rules") else 1


def finish(doc, payload, default_submit=True):
	if doc.meta.has_field("posting_date") and payload.get("posting_date"):
		doc.set_posting_time = 1
	doc.flags.ignore_mandatory = False
	if hasattr(doc, "set_missing_values"):
		doc.set_missing_values()
	if doc.flags.raqamflow_pos_refund:
		pos_refund(doc, *doc.flags.raqamflow_pos_refund)
	doc.insert()
	expected = payload.get("expected_grand_total")
	if expected is not None and abs(flt(doc.grand_total) - flt(expected)) > TOTAL_TOLERANCE:
		refuse(
			"total_mismatch",
			422,
			expected=flt(expected),
			computed=flt(doc.grand_total),
		)
	submit(doc, payload.get("submit", default_submit))
	return doc


def needs_approval(doctype) -> bool:
	from frappe.model.workflow import get_workflow_name

	return bool(get_workflow_name(doctype))


def submit(doc, wanted=True):
	if wanted and not needs_approval(doc.doctype):
		doc.submit()


def sales_order_create(company, payload, row):
	if not payload.get("customer") or not payload.get("delivery_date"):
		refuse("customer_and_delivery_date_required")
	doc = build("Sales Order", company, payload, SELLING_HEADER, stock=True)
	pricing(doc, payload)
	return finish(doc, payload)


def delivery_note_create(company, payload, row):
	so_name = payload.get("against_sales_order")
	if so_name:
		from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note

		so = source_doc("Sales Order", so_name, company)
		check_keys(
			payload,
			{
				"against_sales_order",
				"lines",
				"posting_date",
				"set_warehouse",
				"lr_no",
				"lr_date",
				"transporter_name",
				"submit",
				"remarks",
			},
			"payload",
		)
		doc = make_delivery_note(so.name)
		pick_lines(doc, so, "so_detail", line_rows(payload))
		for key in ("posting_date", "lr_no", "lr_date", "transporter_name", "remarks"):
			if payload.get(key):
				doc.set(key, payload[key])
		if payload.get("set_warehouse"):
			doc.set_warehouse = payload["set_warehouse"]
			for item in doc.items:
				item.warehouse = payload["set_warehouse"]
		if not doc.items:
			refuse("nothing_to_deliver", 422)
		guard_mapped_items(doc, stock=True)
		return finish(doc, payload)
	if not payload.get("customer"):
		refuse("customer_required")
	doc = build("Delivery Note", company, payload, SELLING_HEADER, stock=True)
	pricing(doc, payload)
	return finish(doc, payload)


def sales_invoice_create(company, payload, row):
	update_stock = cint(payload.get("update_stock"))
	dn_name = payload.get("against_delivery_note")
	so_name = payload.get("against_sales_order")
	if dn_name and so_name:
		refuse("one_source_only")
	mapped_keys = {
		"against_delivery_note",
		"against_sales_order",
		"lines",
		"posting_date",
		"due_date",
		"debit_to",
		"submit",
		"expected_grand_total",
		"update_stock",
		"remarks",
	}
	if dn_name:
		from erpnext.stock.doctype.delivery_note.delivery_note import make_sales_invoice

		if update_stock:
			refuse("update_stock_conflicts_with_delivery_note")
		dn = source_doc("Delivery Note", dn_name, company)
		check_keys(payload, mapped_keys, "payload")
		doc = make_sales_invoice(dn.name)
		pick_lines(doc, dn, "dn_detail", line_rows(payload))
	elif so_name:
		from erpnext.selling.doctype.sales_order.sales_order import make_sales_invoice

		so = source_doc("Sales Order", so_name, company)
		check_keys(payload, mapped_keys, "payload")
		if update_stock and flt(so.per_delivered) > 0:
			refuse("update_stock_conflicts_with_delivery_note")
		doc = make_sales_invoice(so.name)
		pick_lines(doc, so, "so_detail", line_rows(payload))
		doc.update_stock = update_stock
	else:
		if not payload.get("customer"):
			refuse("customer_required")
		doc = build("Sales Invoice", company, payload, SELLING_HEADER, stock=bool(update_stock))
		doc.update_stock = update_stock
		pricing(doc, payload)
	if dn_name or so_name:
		for key in ("posting_date", "due_date", "debit_to", "remarks"):
			if payload.get(key):
				doc.set(key, payload[key])
		if not doc.items:
			refuse("nothing_to_invoice", 422)
		guard_mapped_items(doc, stock=bool(update_stock))
	return finish(doc, payload)


def return_warehouse(name, company):
	values = frappe.db.get_value("Warehouse", name, ["company", "is_group", "disabled"], as_dict=True)
	if not isinstance(name, str) or not values or values.company != company or values.is_group:
		refuse("invalid_warehouse", 422)
	if values.disabled:
		refuse("warehouse_disabled", 422)
	return name


def rows_by_delivery(source, lines):
	"""Credit-note lines may name the delivery note row; translate them to the invoice row that billed it."""
	if not lines or not any(isinstance(k, str) and k.startswith("dn:") for k in lines):
		return lines
	billed = {row.dn_detail: row.name for row in source.items if row.get("dn_detail")}
	result = {}
	for key, wanted in lines.items():
		if isinstance(key, str) and key.startswith("dn:"):
			found = billed.get(key[3:])
			if not found:
				refuse("line_not_available", 422, lines=[key])
			key = found
		if key in result:
			refuse("invalid_line", line=key)
		result[key] = wanted
	return result


def make_return(doctype, company, payload, link_field, row, with_stock_flag=False):
	from erpnext.controllers.sales_and_purchase_return import make_return_doc

	allowed = {"return_against", "lines", "posting_date", "submit", "remarks", "expected_grand_total"}
	if with_stock_flag:
		allowed.update({"update_stock", "include_charges", "refund_mode"})
	if doctype == "Delivery Note":
		allowed.add("set_warehouse")
	check_keys(payload, allowed, "payload")
	source = source_doc(doctype, payload.get("return_against"), company)
	if source.get("is_return"):
		refuse("source_is_return", 422)
	party = "customer" if source.get("customer") else "supplier"
	access.require_shared(row, party.title(), [source.get(party)])
	doc = make_return_doc(doctype, source.name)
	lines = line_rows(payload)
	if doctype == "Sales Invoice":
		lines = rows_by_delivery(source, lines)
	pick_lines(doc, source, link_field, lines, negative=True)
	if doc.meta.has_field("update_outstanding_for_self"):
		doc.update_outstanding_for_self = 0
	if with_stock_flag and not source.get("update_stock"):
		doc.update_stock = cint(payload.get("update_stock"))
	if with_stock_flag and not cint(payload.get("include_charges")):
		doc.set("taxes", [row for row in doc.get("taxes") or [] if row.charge_type != "Actual"])
	if payload.get("set_warehouse"):
		warehouse = return_warehouse(payload["set_warehouse"], company)
		doc.set_warehouse = warehouse
		for item in doc.items:
			item.warehouse = warehouse
	for key in ("posting_date", "remarks"):
		if payload.get(key):
			doc.set(key, payload[key])
	if not doc.items:
		refuse("nothing_to_return", 422)
	guard_mapped_items(doc, stock=bool(doc.get("update_stock", 1)))
	if doctype == "Sales Invoice" and source.get("is_pos"):
		doc.flags.raqamflow_pos_refund = (source, payload.get("refund_mode"))
	return finish(doc, payload)


def pos_refund(doc, source, mode=None):
	"""A till return pays the customer back in the same document, in the sale's tender or one its register takes."""
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import get_bank_cash_account

	allowed = set(
		frappe.get_all(
			"POS Payment Method",
			filters={"parent": source.pos_profile, "parenttype": "POS Profile"},
			pluck="mode_of_payment",
		)
	)
	tenders = {}
	for p in source.payments:
		if flt(p.amount):
			tenders[p.mode_of_payment] = tenders.get(p.mode_of_payment, 0) + flt(p.amount)
	if not mode:
		if len(tenders) != 1:
			refuse("refund_mode_required", 422)
		mode = next(iter(tenders))
	if mode not in allowed:
		refuse("mode_of_payment_not_in_profile", 422)
	if mode not in tenders:
		refuse("refund_mode_not_on_sale", 422)
	doc.calculate_taxes_and_totals()
	amount = flt(doc.rounded_total or doc.grand_total)
	frappe.db.sql("select name from `tabSales Invoice` where name=%s for update", source.name)
	paid_back = abs(
		flt(
			frappe.db.sql(
				"""select sum(p.amount) from `tabSales Invoice Payment` p
				join `tabSales Invoice` s on s.name = p.parent
				where s.return_against=%s and s.docstatus=1 and p.mode_of_payment=%s
				lock in share mode""",
				(source.name, mode),
			)[0][0]
		)
	)
	if abs(amount) > tenders[mode] - paid_back + TOTAL_TOLERANCE:
		refuse("refund_exceeds_tender", 422, mode=mode, available=max(tenders[mode] - paid_back, 0))
	doc.set("payments", [])
	doc.append(
		"payments",
		{
			"mode_of_payment": mode,
			"amount": amount,
			"account": get_bank_cash_account(mode, doc.company).get("account"),
		},
	)
	doc.calculate_taxes_and_totals()


def sales_invoice_return(company, payload, row):
	return make_return("Sales Invoice", company, payload, "sales_invoice_item", row, with_stock_flag=True)


def delivery_note_return(company, payload, row):
	return make_return("Delivery Note", company, payload, "dn_detail", row)


def purchase_receipt_return(company, payload, row):
	return make_return("Purchase Receipt", company, payload, "purchase_receipt_item", row)


def item_price_set(company, payload, row):
	"""Set one item's selling price on one price list, only if it still holds the price RaqamFlow last saw."""
	check_keys(payload, {"item_code", "price_list", "price_list_rate", "uom", "previous_rate"}, "payload")
	item = payload.get("item_code")
	if not isinstance(item, str) or not frappe.db.exists("Item", item):
		refuse("unknown_items", 422, items=[item])
	access.require_shared(row, "Item", [item])
	values = frappe.db.get_value("Item", item, ["disabled", "has_variants", "stock_uom"], as_dict=True)
	if values.disabled or values.has_variants:
		refuse("item_not_priceable", 422)
	price_list = frappe.db.get_value(
		"Price List", payload.get("price_list"), ["name", "currency", "selling", "enabled"], as_dict=True
	)
	if not price_list or not price_list.selling or not price_list.enabled:
		refuse("invalid_price_list", 422)
	if price_list.currency != frappe.get_cached_value("Company", company, "default_currency"):
		refuse("multi_currency_unsupported", 422)
	uom = payload.get("uom") or values.stock_uom
	if uom != values.stock_uom:
		refuse("uom_unsupported", 422)
	rate = flt(payload.get("price_list_rate"))
	if rate < 0:
		refuse("invalid_rate", 422)
	frappe.db.sql("select name from `tabItem` where name=%s for update", item)
	today = getdate()
	valid = [
		r
		for r in frappe.db.sql(
			"""select name, price_list_rate, uom, customer, supplier, valid_from, valid_upto
			from `tabItem Price` where item_code=%s and price_list=%s for update""",
			(item, price_list.name),
			as_dict=True,
		)
		if (r.uom or uom) == uom
		and not r.customer
		and not r.supplier
		and (not r.valid_from or getdate(r.valid_from) <= today)
		and (not r.valid_upto or getdate(r.valid_upto) >= today)
	]
	newest = max((getdate(r.valid_from or "1900-01-01") for r in valid), default=None)
	found = [r for r in valid if getdate(r.valid_from or "1900-01-01") == newest]
	if len(found) > 1:
		refuse("ambiguous_price", 409, prices=[r.name for r in found][:5])
	previous = payload.get("previous_rate")
	current = found[0].price_list_rate if found else None
	if (previous is None) != (current is None) or (
		current is not None and abs(flt(current) - flt(previous)) > TOTAL_TOLERANCE
	):
		refuse("price_changed_remotely", 409, current=current)
	if found:
		doc = frappe.get_doc("Item Price", found[0].name)
		if abs(flt(doc.price_list_rate) - rate) <= TOTAL_TOLERANCE:
			return doc
		doc.price_list_rate = rate
		doc.save()
		return doc
	doc = frappe.get_doc(
		{
			"doctype": "Item Price",
			"item_code": item,
			"price_list": price_list.name,
			"uom": uom,
			"price_list_rate": rate,
		}
	)
	doc.insert()
	return doc


def created_through(row, doctype, name) -> bool:
	"""Whether this grant created the record through a connector operation."""
	from raqamflow_connector import operations

	grant = access.grant_id(row)
	return any(
		r.scope_key == operations.scope_key(grant, r.operation_id)
		for r in frappe.get_all(
			operations.RECEIPT,
			filters={"result_doctype": doctype, "result_name": name},
			fields=["operation_id", "scope_key"],
		)
	)


def payment_entry_refund(company, payload, row):
	"""Pay a customer back against a credit note this grant created, never above what is still owed to them."""
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	check_keys(
		payload,
		{
			"credit_note",
			"paid_from",
			"paid_amount",
			"posting_date",
			"mode_of_payment",
			"reference_no",
			"reference_date",
			"remarks",
			"submit",
		},
		"payload",
	)
	credit = source_doc("Sales Invoice", payload.get("credit_note"), company)
	if not credit.is_return or not credit.return_against:
		refuse("not_a_credit_note", 422)
	if not created_through(row, "Sales Invoice", credit.name):
		refuse("not_created_by_raqamflow", 403)
	access.require_shared(row, "Customer", [credit.customer])
	amount = positive(payload.get("paid_amount"), "paid_amount")
	owed = {
		name: flt(frappe.db.get_value("Sales Invoice", name, "outstanding_amount", for_update=True))
		for name in sorted({credit.name, credit.return_against})
	}
	target = next(
		(n for n in (credit.name, credit.return_against) if owed.get(n, 0) < -TOTAL_TOLERANCE), None
	)
	if not target:
		refuse("nothing_to_refund", 422)
	if amount - abs(owed[target]) > TOTAL_TOLERANCE:
		refuse("over_refund", 422, refundable=abs(owed[target]), requested=amount)
	bank = payload.get("paid_from")
	account = (
		frappe.db.get_value(
			"Account", bank, ["company", "account_type", "is_group", "account_currency"], as_dict=True
		)
		if isinstance(bank, str)
		else None
	)
	if (
		not account
		or account.company != company
		or account.is_group
		or account.account_type not in ("Bank", "Cash")
	):
		refuse("invalid_payment_account", 422)
	if account.account_currency != frappe.get_cached_value("Company", company, "default_currency"):
		refuse("multi_currency_unsupported", 422)
	pe = get_payment_entry("Sales Invoice", target, party_type="Customer", payment_type="Pay")
	pe.paid_from = bank
	pe.paid_from_account_currency = account.account_currency
	pe.paid_amount = amount
	pe.received_amount = amount
	for ref in pe.references:
		ref.allocated_amount = -amount if flt(ref.allocated_amount) < 0 else amount
	for key in ("posting_date", "mode_of_payment", "reference_no", "remarks"):
		if payload.get(key):
			pe.set(key, payload[key])
	pe.reference_no = pe.reference_no or credit.name
	pe.reference_date = payload.get("reference_date") or payload.get("posting_date") or getdate()
	pe.set_amounts()
	pe.insert()
	submit(pe, payload.get("submit", True))
	return pe


def allocations(payload, party_type, party, company):
	rows = payload.get("allocations") or []
	if not isinstance(rows, list) or len(rows) > MAX_ALLOCATIONS:
		refuse("invalid_allocations")
	allowed_doctypes = ("Sales Invoice",) if party_type == "Customer" else ("Purchase Invoice",)
	party_field = "customer" if party_type == "Customer" else "supplier"
	seen = set()
	clean = []
	for idx, row in enumerate(rows, 1):
		check_keys(row, ALLOCATION_FIELDS, f"allocations[{idx}]")
		if row.get("reference_doctype") not in allowed_doctypes:
			refuse("unsupported_reference", where=f"allocations[{idx}]")
		name = row.get("reference_name")
		if not isinstance(name, str) or name in seen:
			refuse("invalid_reference", where=f"allocations[{idx}]")
		seen.add(name)
		clean.append(
			{
				"reference_doctype": row["reference_doctype"],
				"reference_name": name,
				"allocated_amount": positive(
					row.get("allocated_amount"), f"allocations[{idx}].allocated_amount"
				),
			}
		)
	for row in sorted(clean, key=lambda r: r["reference_name"]):
		invoice = frappe.db.get_value(
			row["reference_doctype"],
			row["reference_name"],
			["company", party_field, "docstatus", "outstanding_amount", "currency", "is_return"],
			as_dict=True,
			for_update=True,
		)
		if not invoice or invoice.company != company or invoice.get(party_field) != party:
			refuse("reference_not_found", 404, reference=row["reference_name"])
		if invoice.docstatus != 1 or invoice.is_return:
			refuse("reference_not_payable", 422, reference=row["reference_name"])
		if row["allocated_amount"] - flt(invoice.outstanding_amount) > TOTAL_TOLERANCE:
			refuse(
				"over_allocation",
				422,
				reference=row["reference_name"],
				outstanding=flt(invoice.outstanding_amount),
				requested=row["allocated_amount"],
			)
		row["currency"] = invoice.currency
	return clean


def payment_entry(company, payload, payment_type):
	from erpnext.accounts.party import get_party_account
	from erpnext.setup.utils import get_exchange_rate

	party_type = "Customer" if payment_type == "Receive" else "Supplier"
	account_key = "paid_to" if payment_type == "Receive" else "paid_from"
	check_keys(
		payload,
		{
			"party",
			account_key,
			"paid_amount",
			"posting_date",
			"mode_of_payment",
			"reference_no",
			"reference_date",
			"allocations",
			"remarks",
			"submit",
		},
		"payload",
	)
	party = payload.get("party")
	if not isinstance(party, str) or not frappe.db.exists(party_type, party):
		refuse("party_not_found", 404)
	bank_account = payload.get(account_key)
	account = (
		frappe.db.get_value(
			"Account", bank_account, ["company", "account_type", "is_group", "account_currency"], as_dict=True
		)
		if isinstance(bank_account, str)
		else None
	)
	if (
		not account
		or account.company != company
		or account.is_group
		or account.account_type not in ("Bank", "Cash")
	):
		refuse("invalid_payment_account", 422)
	amount = positive(payload.get("paid_amount"), "paid_amount")
	company_currency = frappe.get_cached_value("Company", company, "default_currency")
	if account.account_currency != company_currency:
		refuse("multi_currency_unsupported", 422)
	rows = allocations(payload, party_type, party, company)
	if any(r["currency"] != company_currency for r in rows):
		refuse("multi_currency_unsupported", 422)
	if sum(r["allocated_amount"] for r in rows) - amount > TOTAL_TOLERANCE:
		refuse("allocation_exceeds_payment", 422)
	party_account = get_party_account(party_type, party, company)
	pe = frappe.new_doc("Payment Entry")
	pe.update(
		{
			"payment_type": payment_type,
			"company": company,
			"posting_date": payload.get("posting_date") or getdate(),
			"mode_of_payment": payload.get("mode_of_payment"),
			"party_type": party_type,
			"party": party,
			"paid_from": party_account if payment_type == "Receive" else bank_account,
			"paid_to": bank_account if payment_type == "Receive" else party_account,
			"paid_amount": amount,
			"received_amount": amount,
			"source_exchange_rate": 1,
			"target_exchange_rate": 1,
			"reference_no": payload.get("reference_no"),
			"reference_date": payload.get("reference_date") or payload.get("posting_date") or getdate(),
			"remarks": payload.get("remarks"),
		}
	)
	for r in rows:
		pe.append(
			"references", {k: r[k] for k in ("reference_doctype", "reference_name", "allocated_amount")}
		)
	pe.setup_party_account_field()
	pe.set_missing_values()
	pe.set_missing_ref_details()
	pe.set_amounts()
	pe.insert()
	submit(pe, payload.get("submit", True))
	return pe


def payment_entry_receive(company, payload, row):
	return payment_entry(company, payload, "Receive")


def payment_entry_pay(company, payload, row):
	return payment_entry(company, payload, "Pay")


def document_cancel(company, payload, row):
	from raqamflow_connector import operations

	check_keys(payload, {"doctype", "name", "original_operation"}, "payload")
	doctype = payload.get("doctype")
	name = payload.get("name")
	if doctype not in contract.CANCELLABLE_DOCTYPES or not isinstance(name, str):
		refuse("unsupported_cancellation")
	original = payload.get("original_operation")
	if not isinstance(original, str) or not operations.OPERATION_ID.match(original):
		refuse("original_operation_required")
	receipt = operations.find(row, original)
	if not receipt or receipt.result_doctype != doctype or receipt.result_name != name:
		refuse("not_created_by_raqamflow", 403)
	spec = contract.WRITE_OPERATIONS.get(receipt.operation_type) or {}
	if not spec.get("flag") or not row.get(spec["flag"]):
		refuse("capability_not_granted", 403, capability=spec.get("flag"))
	doc = frappe.get_doc(doctype, name)
	if doc.docstatus == 2:
		return doc
	if doc.docstatus != 1:
		refuse("not_submitted", 422)
	doc.cancel()
	release_claims(doc)
	return doc


def purchase_order_create(company, payload, row):
	if not payload.get("supplier") or not payload.get("schedule_date"):
		refuse("supplier_and_schedule_date_required")
	doc = build("Purchase Order", company, payload, BUYING_HEADER, stock=True)
	for item in doc.items:
		item.schedule_date = item.schedule_date or doc.schedule_date
	pricing(doc, payload)
	return finish(doc, payload)


def purchase_receipt_create(company, payload, row):
	po_name = payload.get("against_purchase_order")
	if po_name:
		from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt

		po = source_doc("Purchase Order", po_name, company)
		check_keys(
			payload,
			{
				"against_purchase_order",
				"lines",
				"posting_date",
				"set_warehouse",
				"supplier_delivery_note",
				"submit",
				"remarks",
				"expected_grand_total",
			},
			"payload",
		)
		doc = make_purchase_receipt(po.name)
		pick_lines(doc, po, "purchase_order_item", line_rows(payload))
		for key in ("posting_date", "supplier_delivery_note", "remarks"):
			if payload.get(key):
				doc.set(key, payload[key])
		if payload.get("set_warehouse"):
			doc.set_warehouse = payload["set_warehouse"]
			for item in doc.items:
				item.warehouse = payload["set_warehouse"]
		if not doc.items:
			refuse("nothing_to_receive", 422)
		guard_mapped_items(doc, stock=True)
		return finish(doc, payload)
	if not payload.get("supplier"):
		refuse("supplier_required")
	doc = build("Purchase Receipt", company, payload, BUYING_HEADER, stock=True)
	pricing(doc, payload)
	return finish(doc, payload)


def purchase_invoice_create(company, payload, row):
	update_stock = cint(payload.get("update_stock"))
	pr_name = payload.get("against_purchase_receipt")
	po_name = payload.get("against_purchase_order")
	if pr_name and po_name:
		refuse("one_source_only")
	mapped_keys = {
		"against_purchase_receipt",
		"against_purchase_order",
		"lines",
		"posting_date",
		"due_date",
		"bill_no",
		"bill_date",
		"credit_to",
		"submit",
		"expected_grand_total",
		"update_stock",
		"remarks",
	}
	if pr_name:
		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice

		if update_stock:
			refuse("update_stock_conflicts_with_purchase_receipt")
		pr = source_doc("Purchase Receipt", pr_name, company)
		check_keys(payload, mapped_keys, "payload")
		doc = make_purchase_invoice(pr.name)
		pick_lines(doc, pr, "pr_detail", line_rows(payload))
	elif po_name:
		from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_invoice

		po = source_doc("Purchase Order", po_name, company)
		check_keys(payload, mapped_keys, "payload")
		if update_stock and flt(po.per_received) > 0:
			refuse("update_stock_conflicts_with_purchase_receipt")
		doc = make_purchase_invoice(po.name)
		pick_lines(doc, po, "po_detail", line_rows(payload))
		doc.update_stock = update_stock
	else:
		if not payload.get("supplier"):
			refuse("supplier_required")
		doc = build("Purchase Invoice", company, payload, BUYING_HEADER, stock=bool(update_stock))
		doc.update_stock = update_stock
		pricing(doc, payload)
	if pr_name or po_name:
		for key in ("posting_date", "due_date", "bill_no", "bill_date", "credit_to", "remarks"):
			if payload.get(key):
				doc.set(key, payload[key])
		if not doc.items:
			refuse("nothing_to_invoice", 422)
		guard_mapped_items(doc, stock=bool(update_stock))
	return finish(doc, payload)


def pos_invoice_create(company, payload, row):
	check_keys(
		payload,
		{
			"customer",
			"pos_profile",
			"posting_date",
			"items",
			"taxes",
			"payments",
			"expected_grand_total",
			"submit",
			"apply_pricing_rules",
			"remarks",
		},
		"payload",
	)
	profile_name = payload.get("pos_profile")
	profile = (
		frappe.db.get_value("POS Profile", profile_name, ["company", "disabled", "warehouse"], as_dict=True)
		if isinstance(profile_name, str)
		else None
	)
	if not profile or profile.company != company or profile.disabled:
		refuse("invalid_pos_profile", 422)
	payments = payload.get("payments")
	if not isinstance(payments, list) or len(payments) > 20:
		refuse("invalid_payments")
	modes = set(
		frappe.get_all(
			"POS Payment Method",
			filters={"parent": profile_name, "parenttype": "POS Profile"},
			pluck="mode_of_payment",
		)
	)
	doc = frappe.new_doc("Sales Invoice")
	doc.update(
		{
			"company": company,
			"is_pos": 1,
			"pos_profile": profile_name,
			"update_stock": 1,
			"customer": payload.get("customer"),
			"posting_date": payload.get("posting_date") or getdate(),
			"remarks": payload.get("remarks"),
			"set_warehouse": profile.warehouse,
		}
	)
	for item in item_rows(payload, stock=True):
		item.setdefault("warehouse", profile.warehouse)
		doc.append("items", item)
	for tax in tax_rows(payload):
		doc.append("taxes", tax)
	pricing(doc, payload)
	doc.set_missing_values(for_validate=False)
	doc.set("payments", [])
	for idx, pay in enumerate(payments, 1):
		check_keys(pay, PAYMENT_FIELDS, f"payments[{idx}]")
		if pay.get("mode_of_payment") not in modes:
			refuse("mode_of_payment_not_in_profile", 422, where=f"payments[{idx}]")
		doc.append(
			"payments",
			{
				"mode_of_payment": pay["mode_of_payment"],
				"amount": positive(pay.get("amount"), f"payments[{idx}].amount"),
			},
		)
	from erpnext.accounts.doctype.sales_invoice.sales_invoice import get_bank_cash_account

	for pay in doc.payments:
		pay.account = get_bank_cash_account(pay.mode_of_payment, company).get("account")
	doc.calculate_taxes_and_totals()
	if flt(doc.paid_amount) - flt(doc.rounded_total or doc.grand_total) > TOTAL_TOLERANCE:
		refuse("payment_exceeds_total", 422)
	if payload.get("posting_date"):
		doc.set_posting_time = 1
	doc.insert()
	expected = payload.get("expected_grand_total")
	if expected is not None and abs(flt(doc.grand_total) - flt(expected)) > TOTAL_TOLERANCE:
		refuse("total_mismatch", 422, expected=flt(expected), computed=flt(doc.grand_total))
	submit(doc, payload.get("submit", True))
	return doc


DEDUCTION_FIELDS = {"account", "amount", "description"}
DEDUCTION_ROOTS = ("Expense", "Liability", "Asset")


def company_account(name, company, where, types=None, roots=None):
	account = (
		frappe.db.get_value(
			"Account",
			name,
			["company", "is_group", "account_type", "root_type", "account_currency", "disabled"],
			as_dict=True,
		)
		if isinstance(name, str)
		else None
	)
	if not account or account.company != company or account.is_group or account.disabled:
		refuse("invalid_account", 422, where=where)
	if types and account.account_type not in types:
		refuse("invalid_account_type", 422, where=where, expected=list(types))
	if roots and account.root_type not in roots:
		refuse("invalid_account_type", 422, where=where, expected=list(roots))
	if account.account_currency != frappe.get_cached_value("Company", company, "default_currency"):
		refuse("multi_currency_unsupported", 422, where=where)
	return account


CLEARING_FIELDS = {"amount", "description"}
CREDIT_ROOTS = ("Expense", "Liability", "Asset", "Income")
MAX_SETTLEMENT_LINES = 1500


def settlement_lines(payload, key, fields, company, roots=None):
	rows = payload.get(key) or []
	if not isinstance(rows, list) or len(rows) > MAX_SETTLEMENT_LINES:
		refuse("invalid_settlement_lines", where=key)
	result = []
	for idx, line in enumerate(rows, 1):
		check_keys(line, fields, f"{key}[{idx}]")
		if roots:
			company_account(line.get("account"), company, f"{key}[{idx}].account", roots=roots)
		description = line.get("description")
		if not isinstance(description, str) or not description:
			refuse("description_required", where=f"{key}[{idx}]")
		result.append(
			{
				"account": line.get("account"),
				"amount": positive(line.get("amount"), f"{key}[{idx}].amount"),
				"description": description[:140],
			}
		)
	return result


def courier_settlement_post(company, payload, row):
	check_keys(
		payload,
		{
			"posting_date",
			"clearing_account",
			"bank_account",
			"gross_amount",
			"net_amount",
			"clearing_lines",
			"deductions",
			"credits",
			"reference_no",
			"reference_date",
			"remarks",
			"submit",
			"receipts",
		},
		"payload",
	)
	company_account(payload.get("clearing_account"), company, "clearing_account", types=("Bank", "Cash"))
	receipts = settled_receipts(payload, company, row)
	gross = positive(payload.get("gross_amount"), "gross_amount")
	net = flt(payload.get("net_amount"))
	if net < 0:
		refuse("invalid_amount", where="net_amount")
	if net:
		company_account(payload.get("bank_account"), company, "bank_account", types=("Bank", "Cash"))
		if payload.get("bank_account") == payload.get("clearing_account"):
			refuse("same_account", 422, where="bank_account")
	clearing = settlement_lines(payload, "clearing_lines", CLEARING_FIELDS, company)
	if not clearing:
		refuse("clearing_lines_required")
	if abs(sum(line["amount"] for line in clearing) - gross) > TOTAL_TOLERANCE:
		refuse("settlement_not_balanced", 422, gross=gross, where="clearing_lines")
	if abs(sum(r["amount"] for r in receipts) - gross) > TOTAL_TOLERANCE:
		refuse("receipts_do_not_cover_settlement", 422, gross=gross)
	deductions = settlement_lines(payload, "deductions", DEDUCTION_FIELDS, company, DEDUCTION_ROOTS)
	credits = settlement_lines(payload, "credits", DEDUCTION_FIELDS, company, CREDIT_ROOTS)
	debit = net + sum(line["amount"] for line in deductions)
	credit = gross + sum(line["amount"] for line in credits)
	if abs(debit - credit) > TOTAL_TOLERANCE:
		refuse("settlement_not_balanced", 422, gross=gross, net=net, deductions=debit - net)
	reference = payload.get("reference_no")
	if not isinstance(reference, str) or not reference:
		refuse("reference_required")
	posting_date = payload.get("posting_date") or getdate()
	je = frappe.new_doc("Journal Entry")
	je.update(
		{
			"voucher_type": "Bank Entry",
			"company": company,
			"posting_date": posting_date,
			"cheque_no": reference[:140],
			"cheque_date": payload.get("reference_date") or posting_date,
			"user_remark": payload.get("remarks"),
		}
	)
	if net:
		je.append("accounts", {"account": payload["bank_account"], "debit_in_account_currency": net})
	for line in deductions:
		je.append(
			"accounts",
			{
				"account": line["account"],
				"debit_in_account_currency": line["amount"],
				"user_remark": line["description"],
			},
		)
	for line in credits:
		je.append(
			"accounts",
			{
				"account": line["account"],
				"credit_in_account_currency": line["amount"],
				"user_remark": line["description"],
			},
		)
	for line in clearing:
		je.append(
			"accounts",
			{
				"account": payload["clearing_account"],
				"credit_in_account_currency": line["amount"],
				"user_remark": line["description"],
			},
		)
	je.insert()
	claim(company, row, "Settlement", receipts, je)
	submit(je, payload.get("submit", True))
	return je


ALLOCATION = "RaqamFlow Allocation"
RECEIPT_FIELDS = {"operation_id", "amount"}


def settled_receipts(payload, company, row) -> list[dict]:
	"""Each COD receipt the settlement clears: created through this grant, submitted, into the clearing account, unclaimed."""
	from raqamflow_connector import operations

	rows = payload.get("receipts")
	if not isinstance(rows, list) or not rows or len(rows) > MAX_SETTLEMENT_LINES:
		refuse("receipts_required")
	result, seen = [], set()
	for idx, item in enumerate(rows, 1):
		check_keys(item, RECEIPT_FIELDS, f"receipts[{idx}]")
		op_id = item.get("operation_id")
		if not isinstance(op_id, str) or op_id in seen:
			refuse("invalid_receipt", where=f"receipts[{idx}]")
		seen.add(op_id)
		receipt = operations.find(row, op_id)
		if not receipt or receipt.result_doctype != "Payment Entry" or not receipt.result_name:
			refuse("receipt_not_found", 404, where=f"receipts[{idx}]")
		pe = frappe.db.get_value(
			"Payment Entry",
			receipt.result_name,
			["company", "docstatus", "paid_to", "paid_amount", "payment_type"],
			as_dict=True,
			for_update=True,
		)
		amount = positive(item.get("amount"), f"receipts[{idx}].amount")
		if (
			not pe
			or pe.company != company
			or pe.docstatus != 1
			or pe.payment_type != "Receive"
			or pe.paid_to != payload.get("clearing_account")
			or abs(flt(pe.paid_amount) - amount) > TOTAL_TOLERANCE
		):
			refuse("receipt_does_not_match", 422, where=f"receipts[{idx}]")
		result.append({"name": receipt.result_name, "operation_id": op_id, "amount": amount})
	return result


def claim_key(company, kind, doctype, name) -> str:
	import hashlib

	return hashlib.sha256(f"{company}\n{kind}\n{doctype}\n{name}".encode()).hexdigest()[:40]


def claim(company, row, kind, receipts, doc):
	"""One claim per receipt; the unique key refuses a second settlement of the same receipt, whichever grant asks."""
	for item in receipts:
		key = claim_key(company, kind, "Payment Entry", item["name"])
		frappe.db.savepoint("raqamflow_claim")
		entry = frappe.get_doc(
			{
				"doctype": ALLOCATION,
				"claim_key": key,
				"company": company,
				"grant_id": row.name,
				"kind": kind,
				"reference_doctype": "Payment Entry",
				"reference_name": item["name"],
				"result_doctype": doc.doctype,
				"result_name": doc.name,
				"operation_id": item["operation_id"],
				"amount": item["amount"],
			}
		)
		entry.name = key
		try:
			entry.db_insert()
		except frappe.DuplicateEntryError, frappe.UniqueValidationError:
			frappe.db.rollback(save_point="raqamflow_claim")
			refuse("receipt_already_settled", 409, receipt=item["name"])


def release_claims(doc):
	frappe.db.delete(ALLOCATION, {"result_doctype": doc.doctype, "result_name": doc.name})


HANDLERS = {
	"courier_settlement.post": courier_settlement_post,
	"sales_order.create": sales_order_create,
	"delivery_note.create": delivery_note_create,
	"sales_invoice.create": sales_invoice_create,
	"sales_invoice.return": sales_invoice_return,
	"delivery_note.return": delivery_note_return,
	"payment_entry.receive": payment_entry_receive,
	"payment_entry.pay": payment_entry_pay,
	"payment_entry.refund": payment_entry_refund,
	"item_price.set": item_price_set,
	"document.cancel": document_cancel,
	"purchase_order.create": purchase_order_create,
	"purchase_receipt.create": purchase_receipt_create,
	"purchase_invoice.create": purchase_invoice_create,
	"purchase_receipt.return": purchase_receipt_return,
	"pos_invoice.create": pos_invoice_create,
}

SUMMARY_FIELDS = {
	"Item Price": ["item_code", "price_list", "price_list_rate", "currency", "uom"],
	"Sales Order": ["status", "grand_total", "per_delivered", "per_billed"],
	"Delivery Note": ["status", "grand_total", "per_billed", "is_return", "return_against"],
	"Sales Invoice": [
		"status",
		"grand_total",
		"outstanding_amount",
		"is_return",
		"is_pos",
		"return_against",
		"customer",
	],
	"Payment Entry": [
		"payment_type",
		"party_type",
		"party",
		"paid_from",
		"paid_to",
		"paid_amount",
		"unallocated_amount",
	],
	"Purchase Order": ["status", "grand_total", "per_received", "per_billed"],
	"Purchase Receipt": ["status", "grand_total", "per_billed", "is_return", "return_against"],
	"Purchase Invoice": ["status", "grand_total", "outstanding_amount", "is_return", "return_against"],
	"Journal Entry": ["voucher_type", "total_debit", "total_credit", "cheque_no"],
}
LINE_SUMMARY = ["idx", "name", "item_code", "qty", "rate", "uom", "conversion_factor", "warehouse"]
LINE_LINKS = {
	"Delivery Note": ["so_detail", "against_sales_order", "dn_detail"],
	"Sales Invoice": ["so_detail", "dn_detail", "sales_invoice_item"],
	"Purchase Receipt": ["purchase_order_item", "purchase_receipt_item"],
	"Purchase Invoice": ["po_detail", "pr_detail"],
}


def summary(doctype, name) -> dict:
	meta = frappe.get_meta(doctype)
	fields = [
		"name",
		"docstatus",
		"modified",
		*(["company"] if meta.has_field("company") else []),
		*SUMMARY_FIELDS.get(doctype, []),
	]
	row = frappe.db.get_value(doctype, name, fields, as_dict=True)
	if not row:
		return {"doctype": doctype, "name": name, "exists": False}
	result = {"doctype": doctype, "exists": True, **row}
	result["awaiting_approval"] = row.docstatus == 0 and needs_approval(doctype)
	result["modified"] = str(row.modified)
	if doctype in (
		"Sales Order",
		"Delivery Note",
		"Sales Invoice",
		"Purchase Order",
		"Purchase Receipt",
		"Purchase Invoice",
	):
		child = doctype + " Item"
		links = [f for f in LINE_LINKS.get(doctype, []) if frappe.get_meta(child).has_field(f)]
		result["lines"] = frappe.get_all(
			child,
			filters={"parent": name, "parenttype": doctype},
			fields=[*LINE_SUMMARY, *links],
			order_by="idx asc",
		)
	if doctype == "Payment Entry":
		result["references"] = frappe.get_all(
			"Payment Entry Reference",
			filters={"parent": name, "parenttype": doctype},
			fields=["reference_doctype", "reference_name", "allocated_amount"],
			order_by="idx asc",
		)
	return result
