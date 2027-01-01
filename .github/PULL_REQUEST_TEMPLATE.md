<!--
Before opening a pull request:

1. Base it on `develop`.
2. Use a conventional commit title (`fix: ...`, `feat: ...`).
3. Tests, pre-commit, Frappe Semgrep rules and pip-audit pass locally (see .github/CONTRIBUTING.md).
4. Business logic and permission checks are on the server.
5. README.md is updated if the administrator sees a change.
6. Put `closes #XXXX` if it fixes an issue.
-->

### What and why

<!-- The problem this solves and why this approach. -->

### Safety

- [ ] No duplicate document is possible on retry (operation ID path tested)
- [ ] Company and sharing scope are enforced for any new read or write (cross-company test)
- [ ] The API contract is unchanged, or `CONTRACT_VERSIONS` is updated and the old contract still works
- [ ] No secrets, tokens or customer data in code, tests, logs or screenshots

### How it was tested

<!-- Frappe / ERPNext versions, commands run, results. -->

### Screenshots

<!-- For Desk changes: before and after. -->
