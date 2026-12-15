# Migration guide

This fork derives from Agentic Django `0.5.1` and uses the original
`agentic-django` distribution name. The Python import path, Django app label,
database table names, and migration namespace use `agentic_django`. Pin
the fork revision in your host project's Git dependency and update its
lockfile. If you installed an earlier build under a different distribution
name, remove that distribution before installing this build.

## Upgrade an existing database

1. Back up the database. Pause new Runs and stop the task workers and periodic
   reconciler before changing the code or database schema.
2. Settle in-flight Runs or record their interrupted outcome and review tool
   side effects. Retain the registry graph and the SDK version used for any
   waiting approvals you intend to resume.
3. Install the new distribution. Run `python manage.py migrate agentic_django`
   against the existing database. The [Runtime Core](runtime-core.md),
   [scheduling](reliable-scheduling.md) and [event stream](native-stream.md)
   guides describe the migrations that expand ownership, leasing and cursors.
4. Start workers using the same runtime and SDK version as the web processes.
   Run `python manage.py agentic_django_reconcile_runs` before resuming traffic.
5. Update clients that enumerate statuses to accept `waiting_approval`,
   `cancelling` and `cancelled`. Test approval, cancellation, a queued Run, and
   existing session history before reopening traffic.

Migration `0008_run_usage` adds a nullable usage field. Existing records have
unknown usage. The runtime fills it when an SDK execution pauses or completes.

## Roll back

Pause submissions, stop workers and the reconciler, and take a backup. Before
starting older workers, clear incompatible deliveries from the runtime queue.
Use the old checkout with the compatible database schema only after reversing
the migrations in the upgraded checkout. A reverse migration can discard
features added with its schema, such as text batches and SDK checkpoints.
When reversing the approval migration, paused Runs become failed. See the
[scheduling downgrade procedure](reliable-scheduling.md#upgrading-and-rolling-back)
for tagged task deliveries. Restore the backup when you need the exact
pre-upgrade history.

## SDK checkpoint compatibility

An SDK checkpoint contains the SDK's own versioned representation of the Run.
Test a persisted checkpoint against the target SDK and registry before moving
paused Runs across SDK versions. A fresh process also needs the same logical
Session and a compatible Context Factory. Drain approvals with the version that
wrote them when crossing an unverified schema boundary.
