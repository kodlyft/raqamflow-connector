import frappe
from frappe import _
from frappe.model.document import Document

from raqamflow_connector import access

PRIVILEGED_ROLES = ("System Manager", "Administrator")


class RaqamFlowConnectorSettings(Document):
	def validate(self):
		seen_companies = set()
		for row in self.access:
			if row.integration_user in ("Administrator", "Guest"):
				frappe.throw(
					_("Row {0}: use a dedicated integration user, not {1}.").format(
						row.idx, row.integration_user
					)
				)
			roles = set(frappe.get_roles(row.integration_user))
			if roles & set(PRIVILEGED_ROLES):
				frappe.throw(
					_("Row {0}: {1} has the System Manager role. Use a dedicated user without it.").format(
						row.idx, row.integration_user
					)
				)
			if row.company in seen_companies:
				frappe.throw(
					_("Row {0}: company {1} is already granted to another row.").format(row.idx, row.company)
				)
			seen_companies.add(row.company)

	def on_update(self):
		access.clear_cache()


@frappe.whitelist()
def apply_recommended_permissions(integration_user: str):
	frappe.only_for("System Manager")
	from raqamflow_connector import setup

	return setup.apply_recommended_permissions(integration_user)
