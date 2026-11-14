# mixxx-harness

A small core that owns all access to Mixxx's `mixxxdb.sqlite` and decides when writes happen.
Everything else plugs in as a mod: cratesync first, later the set builder and
[mixxx-suggest-next](https://github.com/druppin/mixxx-suggest-next). Plan: cratesync's
`docs/restructure.md`. Status: step 2 (2026-11-13): `mixxx_harness.db` (Mixxx-closed guard, transactions, backups,
reads, writes, schema check) and `mixxx_harness.testing` (throwaway test databases). Tests:
`uv run python -m unittest discover tests`.

## What the core promises

Nothing goes in the core that isn't one of these. "Today" says where cratesync does it now.

1. **Writes happen only while Mixxx is closed.** A write is refused if a `mixxx` process
   exists, checked when connecting and again right before each transaction. Today:
   `mixxx_harness.db` (`connect(write=True)`, `write()`). Live writes are a later, opt-in
   exception (plan step 8), limited to rows a mod owns.
2. **A backup is taken before writing,** through SQLite's backup API (consistent even with a
   WAL). In `mixxx_harness.db.backup()`; cratesync's launcher calls it and keeps the last 20 (moves here at step 4).
3. **The schema version is checked; an unverified one means no writes.** Mixxx stores it in
   its own `settings` table: `SELECT value FROM settings WHERE name = 'mixxx.schema.version'`.
   Only 39 (Mixxx 2.5.6) is verified. Done: `db.connect(write=True)` refuses any other
   version, or none.
4. **Every change has a dry-run** that prints what would change and writes nothing.
5. **Destructive actions are logged to `actions.log`.** Today: `common/actions.py`.
6. **Queued changes are applied when Mixxx closes.** Today: cratesync's `laptop/launcher/run.py`; moves here at step 4, when the launcher becomes the host.
7. **Each mod declares what it owns** (crates, fields), and the core refuses its writes
   outside that: "one writer per thing", enforced. New.

Also kept from cratesync's rules: every write is one transaction (all or nothing), and tests
use a fixture copy, never the real `mixxxdb.sqlite`.

## Verified facts

- **Schema version location** (2026-11-13, Mixxx 2.5.6, copied profile `~/mixxx-spike11`):
  table `settings`, rows `mixxx.schema.version = 39`,
  `mixxx.schema.min_compatible_version = 3`, `mixxx.schema.last_used_version = 39`.
  `PRAGMA user_version` is 0, so Mixxx doesn't use it.
- Everything else about Mixxx: cratesync's `docs/findings.md` and mixxx-suggest-next's
  `docs/findings.md`.
