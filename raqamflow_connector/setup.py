import uuid

import frappe
from frappe import _
from frappe.permissions import add_permission, update_permission_property

from raqamflow_connector import access, contract

ROLE = "RaqamFlow Integration"

READ_ALWAYS = (
	"Company",
	"Item",
	"Item Group",
	"UOM",
	"Customer",
	"Customer Group",
	"Territory",
	"Supplier",
	"Supplier Group",
	"Warehouse",
	"Price List",
	"Item Price",
	"Mode of Payment",
	"Currency",
	"Address",
	"Contact",
)
READ_BY_FLAG = {
	"allow_stock_read": ("Bin",),
	"allow_account_read": (
		"Account",
		"Cost Center",
		"Sales Invoice",
		"Purchase Invoice",
		"Payment Entry",
		"GL Entry",
		"Sales Taxes and Charges Template",
		"Purchase Taxes and Charges Template",
	),
	"allow_pos": ("POS Profile",),
}
READ_FOR_WRITES = {
	"allow_delivery_notes": ("Sales Order",),
	"allow_sales_invoices": ("Sales Order", "Delivery Note"),
	"allow_payments": ("Sales Invoice", "Account"),
	"allow_returns": ("Sales Invoice", "Delivery Note"),
	"allow_purchasing": ("Purchase Order", "Purchase Receipt", "Purchase Invoice", "Account"),
}


def after_install():
	ensure_role()
	ensure_instance_id()


def after_migrate():
	ensure_role()
	ensure_instance_id()


def ensure_role():
	if not frappe.db.exists("Role", ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 0}).insert(
			ignore_permissions=True
		)


def ensure_instance_id():
	if not frappe.db.get_single_value(access.SETTINGS, "instance_id"):
		frappe.db.set_single_value(access.SETTINGS, "instance_id", str(uuid.uuid4()))


RAQAMFLOW_CLIENT = "RaqamFlow"


def allow_integration_sign_in(doc, method=None):
	"""RaqamFlow's OAuth client also admits the integration role, whose users are not System Users."""
	if doc.app_name != RAQAMFLOW_CLIENT or not frappe.db.exists("Role", ROLE):
		return
	if not any(row.role == ROLE for row in doc.allowed_roles):
		doc.append("allowed_roles", {"role": ROLE})


def grant(doctype, ptypes):
	add_permission(doctype, ROLE, 0)
	for ptype in ptypes:
		update_permission_property(doctype, ROLE, 0, ptype, 1)


def apply_recommended_permissions(integration_user: str) -> dict:
	settings = frappe.get_doc(access.SETTINGS)
	rows = [row for row in settings.access if row.integration_user == integration_user]
	if not rows:
		frappe.throw(_("{0} has no integration access row.").format(integration_user))
	ensure_role()
	plan = {doctype: {"read"} for doctype in READ_ALWAYS}
	for row in rows:
		for flag, doctypes in READ_BY_FLAG.items():
			if row.get(flag):
				for doctype in doctypes:
					plan.setdefault(doctype, set()).add("read")
		for flag, doctypes in READ_FOR_WRITES.items():
			if row.get(flag):
				for doctype in doctypes:
					plan.setdefault(doctype, set()).add("read")
		for spec in contract.WRITE_OPERATIONS.values():
			if not spec["doctype"] or not row.get(spec["flag"]):
				continue
			plan.setdefault(spec["doctype"], set()).update({"read", "write", *spec["ptypes"]})
			if row.get("allow_cancellations") and frappe.get_meta(spec["doctype"]).is_submittable:
				plan[spec["doctype"]].add("cancel")
	for doctype, ptypes in sorted(plan.items()):
		if frappe.db.exists("DocType", doctype):
			grant(doctype, sorted(ptypes))
			if not frappe.get_meta(doctype).is_submittable:
				update_permission_property(doctype, ROLE, 0, "cancel", 0)
	user = frappe.get_doc("User", integration_user)
	if ROLE not in [r.role for r in user.roles]:
		user.append("roles", {"role": ROLE})
		user.save(ignore_permissions=True)
	for row in rows:
		if not frappe.db.exists(
			"User Permission", {"user": integration_user, "allow": "Company", "for_value": row.company}
		):
			frappe.get_doc(
				{
					"doctype": "User Permission",
					"user": integration_user,
					"allow": "Company",
					"for_value": row.company,
					"apply_to_all_doctypes": 1,
				}
			).insert(ignore_permissions=True)
	frappe.clear_cache()
	return {
		"granted": {doctype: sorted(ptypes) for doctype, ptypes in sorted(plan.items())},
		"summary": _("Granted the {0} role to {1} for {2} document types.").format(
			ROLE, integration_user, len(plan)
		),
	}
