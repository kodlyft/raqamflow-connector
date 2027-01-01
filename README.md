## RaqamFlow Connector

A small Frappe app you install on **your own ERPNext site** so RaqamFlow can work with it safely. It does not copy RaqamFlow onto your server. It adds:

- a fixed, versioned API (`raqamflow_connector.api.v1.*`) with no SQL, no code execution and no generic "create any document" call;
- idempotent writes: every RaqamFlow request carries an operation ID, so a retry never creates a second invoice, delivery note, payment or stock movement;
- an event outbox, so RaqamFlow learns about submitted, cancelled and changed documents without polling everything;
- per-company access switches you control, with every write switch **off** by default (read-only mode).

Supported: Frappe 16 and ERPNext 16. Other major versions are reported as incompatible and every write is refused.

### Install

1. On your bench: `bench get-app <repository URL of raqamflow_connector>` and then `bench --site <your site> install-app raqamflow_connector`.
2. Create a dedicated user for RaqamFlow (for example `raqamflow@yourcompany.com`). It must **not** have the System Manager role and must not be Administrator.
3. Open **RaqamFlow Connector Settings** in Desk:
   - tick **Enabled**;
   - add one **Integration access** row per company you want RaqamFlow to use: the integration user, the company, and only the write switches you want (Sales Orders, Delivery Notes, Sales Invoices, Payment Entries, returns, cancellations, purchasing, POS);
   - under **Shared customers, suppliers and items**, choose what RaqamFlow may read and use. Customers, suppliers and items belong to the whole site, not to one company, so granting a company does not share them. **Not approved** (the default) shares none; **Selected groups** shares only the chosen customer, supplier and item groups (and their sub-groups); **All site records** shares everything. RaqamFlow is refused any record outside this choice, in searches, change feeds, events and documents it creates;
   - save, then click **Apply recommended permissions** and choose the integration user. This creates and grants the role **RaqamFlow Integration** with exactly the rights the ticked switches need, and adds a Company user permission for each granted company. Nothing else in your setup changes.
4. In RaqamFlow, connect your site with that user (sign in with ERPNext or an API key).

You should see the company in RaqamFlow's ERPNext connection page, and the connector version on its Sync tab once sync is set up. Administrators also find **RaqamFlow Connector** on the desk apps screen, with its settings, operations, events and settlement claims.

The integration user can call only the connector's own API and a short list of read-only endpoints. Any other request it makes (saving, submitting, cancelling, renaming, deleting, importing or bulk-editing records through Desk or the REST API) is refused, even if you later give it more roles, and even after its access row is switched off.

### Approval workflows

If a document type has an active Workflow on your site (for example a Purchase Order approval process), the connector saves the document as a draft and never submits it for you, and the integration user cannot approve it. RaqamFlow shows it as waiting for approval, and the next step (such as a receipt against that order) waits until someone approves it in ERPNext. To reject it, delete the draft: RaqamFlow marks it rejected and never sends the steps that depended on it.

### Pause, resume and remove

- **Pause one company:** tick **Paused** on its access row. Writes are refused with `paused`; RaqamFlow keeps its queue and resumes when you untick it.
- **Stop everything:** untick **Enabled**. Every call is refused and no events are recorded.
- **Revoke access:** remove the access row, or disable the integration user, or delete its API key / OAuth token.
- **Uninstall:** pause sync in RaqamFlow and let it finish first, then `bench --site <your site> uninstall-app raqamflow_connector`. This removes only the connector's own tables (operation receipts, settlement claims and the event outbox). Your invoices, orders, payments and stock entries stay exactly as they are. The role **RaqamFlow Integration** and its permissions remain; delete them in Role Permission Manager if you no longer need them. If you install it again later, RaqamFlow sees a new connector and holds every open operation for review instead of sending it again, because the receipts that proved what was already posted are gone.

### Upgrade

`bench update` or `bench --site <your site> migrate` after pulling a new version. RaqamFlow checks the connector version and contract on every capability check and stops sending writes if it is incompatible.

### Troubleshooting

| RaqamFlow shows | Meaning | What to do |
| --- | --- | --- |
| Connector is not installed | `raqamflow_connector` is missing on this site | Install it (step 1) |
| Connector is switched off | Settings not enabled | Tick **Enabled** |
| Company not granted | No access row for that user and company | Add the row |
| Not allowed for the integration user | The write switch is off, or the role lacks the permission | Tick the switch, then **Apply recommended permissions** again |
| Missing value | A mandatory field on your site (often a custom field) was not sent | Give the field a default, or make it optional for this user |
| Waiting for approval | A workflow holds the document | Approve it in ERPNext |

The Desk lists **RaqamFlow Operation** (every committed RaqamFlow write with its operation ID and document) and **RaqamFlow Event** (the outbox) help when tracing a request with RaqamFlow support; quote the correlation ID they show.

### Releasing (maintainers)

Releases come from `.github/workflows/release.yml`, the same flow as RaqamFlow:

1. Bump `__version__` in `raqamflow_connector/__init__.py` (stable `MAJOR.MINOR.PATCH`). When the API changes, also update `CONTRACT_VERSIONS` in `contract.py`.
2. Push to `version-16` (or run the workflow by hand).
3. The workflow runs pre-commit, builds the wheel and sdist, and checks them with `.github/scripts/check_dist.py`: matching versions and tag, a declared contract version, required files and DocTypes, the license, no secrets, and an identical wheel rebuilt from the sdist.
4. It tags the built commit `v<version>` and publishes a GitHub Release with the artifacts and `SHA256SUMS`. If the tag already exists on another commit, nothing is published until the version is bumped.

Check a build locally: `bash .github/scripts/build_dist.sh dist && python .github/scripts/check_dist.py dist --tag v<version>` (needs `pip install build==1.6.1`).

### Contributing

This app uses `pre-commit` for formatting and linting. Install [pre-commit](https://pre-commit.com/#installation) and enable it:

```bash
cd apps/raqamflow_connector
pre-commit install
```

Pull requests run the server tests on Frappe and ERPNext version 16 (`.github/workflows/ci.yml`), and the [Frappe Semgrep rules](https://github.com/frappe/semgrep-rules), `python.lang.correctness` and `pip-audit` (`.github/workflows/linter.yml`).

Read the [contributing guide](.github/CONTRIBUTING.md) before opening an issue or pull request, and follow the [Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately as described in [SECURITY.md](SECURITY.md).

#### License

MIT
