frappe.ui.form.on("RaqamFlow Connector Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Apply recommended permissions"), () => {
			const users = [...new Set((frm.doc.access || []).map((row) => row.integration_user))];
			if (!users.length) {
				frappe.msgprint(__("Add an integration access row first."));
				return;
			}
			frappe.prompt(
				{
					fieldname: "user",
					fieldtype: "Select",
					label: __("Integration user"),
					options: users,
					reqd: 1,
				},
				(values) =>
					frappe
						.call({
							method: "raqamflow_connector.raqamflow_connector.doctype.raqamflow_connector_settings.raqamflow_connector_settings.apply_recommended_permissions",
							args: { integration_user: values.user },
							freeze: true,
						})
						.then((r) => frappe.msgprint(r.message.summary)),
				__("Grant the RaqamFlow Integration role"),
				__("Apply")
			);
		});
	},
});
