import frappe

from raqamflow_connector import access

ALLOWED_LOGS = ("Activity Log", "Access Log", "Error Log", "Route History", "Version")


def integration_user(user: str) -> bool:
	if user in ("Guest", "Administrator"):
		return False
	doc = access.settings()
	return any(row.integration_user == user for row in doc.access)


def outside_operation() -> bool:
	return not frappe.flags.raqamflow_operation_id and not frappe.flags.raqamflow_connector_internal


def refuse_direct_write(doc, method=None, *args, **kwargs):
	if doc.doctype in ALLOWED_LOGS or frappe.flags.in_install or frappe.flags.in_migrate:
		return
	if not outside_operation() or not integration_user(frappe.session.user):
		return
	frappe.throw(
		frappe._("The RaqamFlow integration user can change records only through the RaqamFlow Connector."),
		frappe.PermissionError,
	)
