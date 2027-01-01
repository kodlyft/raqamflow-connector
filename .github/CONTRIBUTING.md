# Contributing to RaqamFlow Connector

Thank you for helping. This app runs inside a merchant's ERPNext site and writes financial and stock documents there, so every change is judged first on safety: no duplicate postings, no access beyond what the site administrator granted, and no change to documents RaqamFlow did not create.

## Issues

- Search existing issues first, and report each problem separately.
- Bugs: use the bug template. Include `bench version`, the connector version, the exact steps, what you expected and what happened, and the full error. Remove customer data, API keys, secrets and tokens from anything you paste.
- Feature requests: describe the business case (which ERPNext document, which company setup) before the solution.
- Security problems: never in a public issue. See [SECURITY.md](../SECURITY.md).
- Questions about using RaqamFlow itself belong to RaqamFlow support, not this tracker.

## Development setup

You need a Frappe bench on `version-16` with ERPNext.

```bash
bench init --frappe-branch version-16 frappe-bench && cd frappe-bench
bench get-app --branch version-16 erpnext
bench get-app <this repository>
bench setup requirements --dev
bench new-site dev.localhost
bench --site dev.localhost install-app erpnext
bench --site dev.localhost install-app raqamflow_connector
```

Complete the ERPNext setup wizard on the site (the tests need its fixtures, for example the Transit warehouse type), and turn on **Stock Settings > Activate Serial / Batch No for Item** so the batch refusal test runs instead of skipping.

Then enable pre-commit in the app folder:

```bash
cd apps/raqamflow_connector
pre-commit install
```

## Running the checks

Every pull request must pass the same checks as CI:

```bash
bench --site dev.localhost set-config allow_tests true
bench --site dev.localhost run-tests --app raqamflow_connector
pre-commit run --all-files
git clone --depth 1 https://github.com/frappe/semgrep-rules.git frappe-semgrep-rules
semgrep scan --config frappe-semgrep-rules/rules --config r/python.lang.correctness
pip-audit --desc on .
```

A `# nosemgrep` is accepted only on the exact line of a reviewed false positive, with the reason in the pull request.

## Rules for changes

1. **The API is a contract.** Methods live in `raqamflow_connector/api/v1.py`, are whitelisted with type hints, rate-limited and wrapped by `guarded`. A change in what a method accepts or returns needs a new entry in `CONTRACT_VERSIONS` in `contract.py` and must keep the previous contract working until RaqamFlow no longer uses it.
2. **No generic access.** No SQL, code execution, "create any document" or "call any method" endpoint. New writes are added to `contract.WRITE_OPERATIONS` with their own access flag, which is off by default, and to the recommended permissions.
3. **Idempotency.** Every write runs through `operations.run` with an operation ID; a repeated ID returns the first receipt and never creates a second document. Add a test for the retry case of any new write.
4. **Company and sharing scope.** Every read and write checks the caller's access row (`access.company_row`) and the shared-masters scope. Add a cross-company test for any new read or write.
5. **Server-side validation.** All business rules and permission checks are on the server. Refuse unsupported cases (batch or serial items, other currencies, bundles, and so on) with a clear code before anything is written.
6. **User-facing text is translatable**: `_()` in Python, `__()` in JavaScript.
7. **Tests** go in `raqamflow_connector/tests/` and are named for the behaviour they prove (`test_a_repeated_payment_returns_the_first_receipt`, not `test_case_3`).
8. **Documentation**: update README.md when installation, access setup, behaviour the administrator sees, or upgrade steps change.

## Commits and pull requests

- Base pull requests on `develop`. Releases are cut from `version-16` (see README "Releasing").
- Use [conventional commit](https://www.conventionalcommits.org/) messages: `fix: ...`, `feat: ...`, `chore: ...`, `test: ...`, `docs: ...`. Explain the problem and the reason for the change in the body.
- One topic per pull request. Fill in the pull request template, including how you tested it. Add `closes #<issue>` when it fixes an issue.

By contributing you agree that your contribution is licensed under the MIT License of this repository, and you agree to follow the [Code of Conduct](../CODE_OF_CONDUCT.md).
