# ADR-0011 — Several businesses on one installation, each in a database of its own

Status: accepted · Date: 17 December 2026 · Supersedes: ADR-0003 item 7

## Context

The owner runs several businesses and wants one installation to hold all of them, so
that anyone at the computer can switch from business A to business B or C. The owner set
these requirements:

- Each business is a separate entity, with its own users (its own administrator and
  other accounts) and its own interface. No business is linked to another.
- Several businesses work on the desktop application and on the network host.
- Switching to another business leaves the first signed in: going back to it needs no
  password until its idle timeout.
- Anyone using the application may add a business. On the network host, the host's
  setup code is still required.

ADR-0003 put `business_id` on every business-owned table, so that a later release could
let several businesses share one database. Its item 7 planned to switch that on in
Phase 16.

## Decision

Each business has a database of its own and a folder of its own. The data stays
separate by construction rather than by a predicate on every query.

| | First business | Each business added later |
| --- | --- | --- |
| Folder | the data directory itself, as before | `businesses/<key>/` in the data directory |
| Desktop database | `nickland.db` in the data directory | `nickland.db` in its folder |
| Host database | the one `NICKLAND_DATABASE_URL` names | another database on the same server, used through the same two roles |
| Attachments and backups | in the data directory | in its folder |

`businesses.json` in the data directory lists the businesses added after the first, with
their key and, on a host, their database. It records where each business is kept and
nothing else.

Every request names its business in the `X-Nickland-Business` header. The service then
hands the request that business's runtime: its settings, its database engine and its
folders. Every service a request reaches is built from that runtime, so a request can
reach nothing outside its business. A request that names no business is served by the
only business when the installation has one. When it has several, the request is refused
until a business is chosen. The desktop token belongs to the installation and is checked
before any business is chosen.

| What | How it stays separate |
| --- | --- |
| Users and sign-in | Each database has its own users table. A session token is valid only in the business that issued it. |
| Records | Each database holds one business only. |
| Look | Each business keeps its own theme, name and logo. The list of businesses shows each one's name and accent colour. |
| Attachments, backups, restores | In each business's own folder. Restoring one business never touches another. |
| Background work | Scheduled reports and backups run for each business in turn. A failure in one is logged and passed over. |
| The interface | Each business shown gets a data cache of its own, and its colours are taken off the page on switching. Sign-in tokens are kept per business, so the one left behind stays signed in. |

### Adding a business

- **Desktop.** Use "Add business" on the list of businesses. The new folder and
  database are made, the schema is brought to the current revision, and the setup wizard
  runs as on a new installation. A business added and never set up can be cancelled,
  which removes its folder.
- **Network host.** Run `nickland-host business add`. It creates the database, owned by
  the schema owner, and gives the service role its rights. It then brings the schema to
  the current revision and lists the business. It prints a one-time setup code, and keeps
  only a digest of it. The running host serves the new business without a restart. A
  workstation cannot add a business on the host, because the host's service role cannot
  create databases, by design.

### Deleting a business

Any business can be deleted, the first one included. A deleted business is kept as its
final backup, and nothing else of it remains.

- **Desktop.** Only the business's own administrator can delete it, signed in to it,
  from "Delete business" in its business settings. They type its name and their
  password. A wrong password counts toward lockout, as at sign-in. The deletion is
  recorded in the business's own audit trail and every session in it is ended. Then a
  backup is taken and verified, and kept in `deleted-businesses/` in the data directory
  with a note of the business, the time and who deleted it. Nothing is deleted unless
  that backup verifies. The business is then taken off the list and its database,
  attachments and backups are deleted. A file still held open is deleted at the next
  start. Any other window showing the business returns to the list of businesses at its
  next request.
- **The first business.** Deleting it while others remain deletes its database,
  attachments and backups from the data directory, and `businesses.json` records that it
  is gone. Deleting the last business leaves a new, empty first business, so the window
  opens on the setup wizard.
- **Bringing one back.** "Restore a business" on the list of businesses offers each kept
  final backup. A restored business comes back under a new key, with its own users and
  records, and its users sign in again. The backup moves among the business's own
  backups. A final backup stays in `deleted-businesses/` until its owner deletes the
  file.
- **Network host.** Workstations cannot delete or restore a business.
  `nickland-host business remove KEY` asks for the business's name, takes and verifies
  the final backup, and takes the business off the list. The running host closes the
  business's database within seconds, and the command then drops it.
  `nickland-host business restore ARCHIVE` restores a final backup into a new database
  and lists the business again. The first business on a host is the database
  `NICKLAND_DATABASE_URL` names, and is not removed by the command.

### Switching and windows

With several businesses, the window opens on the list of businesses. Choosing one goes
to its sign-in, or straight in if it is still signed in in that window. To switch, use
"Switch business" in the account menu or on the sign-in screen. On the desktop, "Open in
a new window" opens a business in a window of its own through the host's window bridge,
so two businesses can be open side by side. In a browser it opens a new tab.

## Rationale

Activating the tenancy that ADR-0003 built into the schema would have kept every
business in one database. Then a backup or a restore would cover all of them together,
and keeping them apart would depend on every query applying its predicate, in code
written before several businesses were possible. The owner's requirement that no
business is linked to another fits a database per business. It also needs no change to
any domain or application service.

The `business_id` columns stay. Each database holds one business, and the columns still
enforce PRD §10 scoping within it.

## Consequences

- The PRD §9.3 cloud-readiness intent is not served by this design. A shared,
  multi-tenant cloud database would still build on ADR-0003's columns.
- Reporting across businesses is not offered: no business is linked to another.
- On a host, `upgrade` and `backup` act on every business unless `--business` names one.
  `transfer` and `drill` act on the first business unless `--business` names another.
  If `pg_hba.conf` names each database, it needs lines for each new one, which
  `business add` prints.
- A deleted business's final backup holds all its records and attachments, and stays on
  the computer until its owner deletes the file.
