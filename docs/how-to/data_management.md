# Data Management

## 🌱 Seeding (Instant Boot)

For new projects, LDM automatically attempts to download a **Seeded State** matching your specific configuration (Liferay version, Database type, and Search mode).

- **Database**: Pre-initialized schema for Postgres, MySQL (8.4), or HSQL.
- **OSGi Cache**: Pre-resolved bundle state to skip the resolution phase, used only on the exact Liferay image build that produced it (LDM-#2564).
- **Search Index**: Pre-warmed Elasticsearch indices.

| Option | Effect |
| :--- | :--- |
| **`--no-seed`** | Disable automatic seeding and start with a completely fresh, un-initialized project. |
| **`ldm re-seed`** | Wipe all data for an existing project and re-apply the vanilla seed for that version. |

**How Seed Selection Works:**
LDM prioritizes an **exact match** for your environment (e.g., `mysql` + `sidecar`). If an exact match isn't available on GitHub, it falls back to the **High-Performance Baseline** (`postgresql` + `shared`).

---

## 🔗 External Database Connection

If you want to use an external database (such as a shared development DB, an RDS instance, or a standalone local MySQL/PostgreSQL server) instead of generating an isolated database container inside your project's stack, use `--database-mode external` during initialization.

```bash
ldm init my-project --db postgresql --database-mode external
```

`external` is a **mode**, not an engine: it answers *who runs the database*, and the engine is still whatever it is. Naming it with `--db` is what lets LDM resolve the JDBC driver and the per-tag Hibernate dialect for your server.

> [!NOTE]
> **`--db external` remains valid** -- it is the older spelling, kept working deliberately (LDM-#1511). LDM infers the engine from the JDBC URL scheme instead: `jdbc:postgresql://` is PostgreSQL, `jdbc:mysql://` and `jdbc:mariadb://` are MySQL. A URL naming an engine LDM does not support falls back to writing the URL, username and password alone, exactly as before. Projects already carrying `db_type: "external"` in their `meta` are migrated on their next run and keep booting unchanged.

### Interactive DB Wizard

When the mode resolves to `external` and no JDBC URL is recorded yet, LDM runs an interactive wizard that prompts you for:

1. **JDBC URL** (e.g. `jdbc:postgresql://db.internal.network:5432/lportal`)
2. **Database Username**
3. **Database Password**

### What Happens Under the Hood?

- LDM formats your answers into standard Liferay JDBC properties (`jdbc.default.url`, `jdbc.default.username`, `jdbc.default.password`) and securely appends them directly into your project's `portal-ext.properties`. Where the engine is known, `jdbc.default.driverClassName` and `hibernate.dialect` are written too.
- It completely excludes the `db` service block from the generated `docker-compose.yml`, and no `depends_on` refers to it.
- Liferay boots up normally, but opens a connection out to your specified external database instead of looking for a local container on the Docker bridge network.

> [!WARNING]
> Since the database lives outside of LDM's control, features like automatic **Seeding**, `reset db`, `ldm db query` and complete `snapshot` backups do not operate on your external database. LDM refuses those rather than reaching for a container it does not own.

---

## `snapshot` & `restore`

Backup and recover project states, including files, DB, and search indices.

**Examples:**

```bash
# Create a named snapshot
ldm snapshot demo --name "post-setup-gold-standard"

# Delete a specific snapshot by index or name
ldm snapshot demo --delete 1
ldm snapshot demo --delete "post-setup-gold-standard"

# Bulk management/pruning
ldm snapshot demo --keep-last 5   # Delete all but the 5 most recent snapshots
ldm snapshot demo --older-than 30 # Delete all snapshots older than 30 days

# List snapshots for a project
ldm restore demo --list    # Non-interactive list of all snapshots
ldm restore demo --index 1 # Restore to index 1
ldm restore demo --name "post-setup-gold-standard" # Restore by name
```

**Snapshotting a running project.** If Liferay is running, `ldm snapshot`
stops it first (allowing up to three minutes for a clean shutdown), takes the
snapshot, then starts it again, even if the snapshot fails. The database and
search keep running. Liferay is stopped so that its OSGi state is saved whole:
a copy taken while Liferay was writing it could leave the restored project
stuck at startup, waiting on bundles that never activate. Expect Liferay to be
unavailable for the snapshot and its restart; `ldm wait` reports when it is
ready again. `ldm package`, which takes a snapshot, behaves the same way.

**Snapshotting a stopped project.** You can take a snapshot after `ldm stop`.
If the project's database container is stopped, `ldm snapshot` starts it for
the dump and stops it again afterwards, so the project is left as it was. A
shared database is started if needed and left running, because other projects
use it. If the database cannot be started, the snapshot fails with exit code 3
rather than saving a snapshot without its database.

The same applies to shared search ([LDM-#2744](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2744)).
If `liferay-search-global` is stopped, `ldm snapshot` starts it for the search
snapshot and stops it again afterwards, unless an LDM project is running by
then (or LDM cannot tell), in which case it is left running. If it cannot be
started, or does not exist, the snapshot fails with exit code 3 rather than
saving a snapshot without the project's search index. Earlier versions skipped
the search index here without a message.

**What a restore does to the search indices.** A restore always clears the
project's indices on the shared search node first, then restores the
snapshot's search indices if it carries any. A snapshot taken while search ran
as a sidecar, taken before search existed, or whose search snapshot failed,
carries none — the indices are still cleared, and the reindex LDM schedules
for the next boot rebuilds them from the restored database.

This matters because a reindex alone cannot repair a stale index. It re-adds
documents for classes that still have indexers; documents whose classes no
longer have one are exactly the ones it leaves behind. Before LDM-#2119 the
clearing step was skipped whenever there was no search snapshot to put back,
and those documents survived the restore invisibly.

If the shared search service is stopped -- after a Docker VM restart, for
instance -- the restore starts it first, as `ldm start` does, so the indices
can be cleared. If the container does not exist at all, as on a machine that
has never run LDM, a local restore (including `ldm quickstart` and a package
`ldm import`) provisions it first, as `ldm run` does (LDM-#2434). If it cannot
be started or does not come up -- or it is missing on a remote target, where
LDM cannot create it -- the restore stops with exit code `3` before resetting
anything, and says to run `ldm run`. It used to warn and carry on, leaving the
previous build's documents in place (LDM-#2392).

After restoring a search snapshot, LDM waits until every restored shard has
finished recovering, then asks each restored index for a `_count` before
reporting success (LDM-#2316). An index can come back listed as `STARTED`
while every search against it answers 503, and Liferay's reindex then writes
nothing to it. A shard that is still starting also answers 503 for a few
seconds, so LDM asks again for up to about 30 seconds and reports only an
index that never answers (LDM-#2689). If any index fails, LDM names it, does not print
"Restore complete.", and exits with code `3` once the reindex is scheduled, so
a script does not go on to boot a portal with empty search-backed lists. The
fix that worked when this was seen is `docker restart liferay-search-global`,
then `ldm run <project>`, which reindexes. Restarting shared search briefly
interrupts search for every project using it.

The same state has also appeared with no restore at all, on an index Liferay
had created minutes earlier. So `ldm run` and `ldm wait` make the same check
when the portal becomes ready, and exit `3` naming the index, with
`docker restart liferay-search-global` and then
`ldm reindex <project> --reboot` as the fix. Only projects on shared search
are checked. Why the shard becomes unusable is not yet known
([LDM-#2316](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2316)).

## What `ldm rm --delete` keeps

`ldm rm --delete` removes the containers, the volumes, the registry entry and
the project directory. Before the directory goes, LDM archives the part of it
that cannot be regenerated to `~/.ldm/removed/<project>-<timestamp>.tar.gz`, and
names the path in its output (LDM-#1703).

Only this project's containers and volumes are removed. LDM decides what is
the project's from the labels it stamps on everything it creates (the project
UUID, the project name, the compose project) and from the exact names the
project declares, never from a name prefix alone. Removing `demo` therefore
leaves `demo-staging` untouched (LDM-#2777).

An unlabelled volume that is merely named like the project -- `demo-old-data`,
say, left over from a project that no longer exists -- is listed and needs its
own answer, which defaults to No. With `-y` it is left in place, and
`ldm prune --legacy-volumes` removes it once you know it is not needed.

The archive holds four things and nothing else:

| Kept | Why |
|------|-----|
| `meta` | the resolved tag, port, database and search mode |
| `files/` | `portal-ext.properties`, including every feature flag |
| `osgi/configs/` | configuration overrides |
| `routes/` | the routes definition |

Everything heavy is deliberately left out. On a booted `2026.q1.12-lts` project,
`osgi/` was 1.1 GB and `data/` 19 MB -- both rebuildable from the image and the
seed -- while the four above came to roughly 20 KB. Copying the gigabyte would
defeat the delete, whose purpose is to free the space; copying the kilobytes
costs nothing and preserves the only record of how the project was configured.

The newest 50 archives, by the time they were written, are kept and older ones
pruned, which at that size costs about a megabyte. The archive just written is
never pruned, and the path LDM prints always names a file that exists. Before
LDM-#2630, "newest" was decided by filename, so a project whose name sorted early
had its archive pruned the moment it was written.

### Credentials are removed by default

The archive would otherwise carry the project's database and admin passwords in
plaintext -- `jdbc_pass` and the `credentials` entries in `meta`, and
`default.admin.password` / `jdbc.default.password` in
`files/portal-ext.properties` -- for the last fifty deleted projects,
indefinitely. So LDM removes them, leaving a marker in place of each value:

```text
"jdbc_pass": "<removed by ldm -- re-enter this value after restoring>"
```

Everything else is kept, including the admin **email**, so you know which
account to reset. A commented-out password is redacted too: a disabled property
is still a plaintext password on disk.

If you would rather keep them -- a password set long ago can be exactly the
irreproducible thing worth preserving -- opt in, per command or permanently:

```bash
ldm rm demo --delete --keep-credentials          # this one removal
ldm config set tombstone_keep_credentials true   # every removal
```

> [!WARNING]
> Opting in means the archive holds credentials in plaintext, and securing
> `~/.ldm/removed` becomes yours to do. LDM writes archives `0600` and the
> directory `0700`, which is a floor, not a guarantee -- a backup tool copying
> that directory copies the passwords with it.

<!-- markdownlint-disable-next-line MD028 -->

> [!IMPORTANT]
> **A tombstone restores configuration, never state.** Untar it over a fresh
> `ldm run <project>` of the same tag and you get the same setup with an empty
> instance. If the database contents mattered, `ldm snapshot` is the tool that
> preserves them, and it has to have been run *before* the delete.

```bash
# Remove a project, freeing the space; the config archive path is printed
ldm rm demo --delete -y

# What was kept
tar -tzf ~/.ldm/removed/demo-20260914-071500.tar.gz

# Rebuild the shape, then restore the configuration over it
ldm run demo -t <the tag from meta>
tar -xzf ~/.ldm/removed/demo-20260914-071500.tar.gz -C ~/ldm/demo
```

## A new project never boots on another project's volumes

`ldm down` keeps a project's named volumes, and Docker reuses any volume whose
name matches. A project created later under the same name would therefore boot
its first boot on the old project's database. Before a new project's first
boot, LDM checks the volumes it declares. If one already exists and its
`com.liferay.ldm.project.uuid` label names a different project, the run stops,
names the volume, its owner and when it was created, and gives the
`docker volume rm` command (LDM-#2629). LDM never removes the volume itself:
whether that data is still needed is your decision.

## `package` (Portable Package Export)

Bundles a project snapshot (code elements, database backup, document library, and Elasticsearch indices), or with `--stateless` only the project's assets, into a single portable `.ldmp` package (tarball) alongside a `.ldmp.sha256` checksum file. This package is ideal for sharing local environments with other developers or releasing template stacks via GitHub Releases.

```bash
# Create a fresh snapshot and package the environment
ldm package

# Package using the latest existing snapshot (skips snapshot generation step)
ldm package --use-latest

# Specify a custom directory output path and bind a GitHub repository identifier
ldm package my-project --output /tmp/packages --repo my-owner/my-repo
```

A package does not carry your licence keys, Marketplace products or
client-extension `routes/`; see [What a package leaves out](../reference/cli/core.md#what-a-package-leaves-out).
It does carry the project's [container hostname](../reference/cli/core.md#container-hostname),
which the import applies.
Whoever imports it adds their own DXP key; see
[After importing a package, add your licence](workspace_import.md#after-importing-a-package-add-your-licence).

It does carry `portal-patches/`, and `ldm package` lists the patches it ships;
`ldm import` refuses a package whose patches were built for a different
Liferay quarter than the one it will run. See
[Portal patches travel with the package](../reference/cli/core.md#portal-patches-travel-with-the-package).

### Stateful and stateless packages

An `.ldmp` can be one of two kinds. The manifest's `package_kind` field says
which.

- **Stateful (snapshot).** This is what `ldm package` makes by default: the
  database dump, `data/`, OSGi state and search snapshot. `ldm import` and
  `ldm quickstart` restore them, so the importer gets the publisher's content.
- **Stateless (assets only).** `ldm package --stateless` takes no snapshot.
  Importing it gives a vanilla instance with the package's assets deployed.
  Nothing is restored, and `ldm quickstart` does not apply a pre-warmed seed.

A stateless package holds only what a fresh Liferay needs to behave like the
project:

- client extensions: the archives in `osgi/client-extensions/`, and the
  expanded `client-extensions/` folders. A container extension's folder ships
  whole, so the importer's `ldm run` builds its microservice. Any other
  extension -- a site initializer, batch job, theme, favicon, spritemap or
  custom element -- ships only its descriptors there, since its zip is already
  in the package. Its `Dockerfile` is left out too, so an older LDM does not
  mistake it for a container;
- site initializers and batch extensions, in `.ldm/deferred-client-extensions/`, so that the
  importer's Liferay first starts without them and LDM deploys them once it
  is healthy. This includes one `ldm link` is still holding back;
- `deploy/`, `osgi/modules/`, `osgi/configs/` and `configs/`;
- `files/portal-ext.properties`, `scripts/` and `portal-patches/`;
- `.ldm/fragment-overrides.json`.

It has no database dump, `data/`, `osgi/state`, `snapshots/` or search
snapshot.

```bash
# Build an assets-only package. No container needs to be running.
ldm package my-project --stateless --repo my-owner/my-repo
```

**Package before the project boots.** `ldm link` puts fragment collections
and the workspace's `deploy/` files in the project's `deploy/`, and Liferay's
auto-deploy consumes that directory once the portal starts. A stateless
package has no database to carry what was imported, so `ldm package
--stateless` refuses a linked project whose `deploy/` has lost any of those
files, naming them. Link with `--no-run`, then package:

```bash
ldm link ./my-workspace my-project --no-run --no-monitor --db postgresql
ldm package my-project --stateless --repo my-owner/my-repo
```

**`scripts/` is executed, not just shipped.** The project's `scripts/` is
mounted at `/mnt/liferay/scripts`, and Liferay's entrypoint runs every script
there inside the container before the portal starts, on every importer's
machine too. `ldm package` lists them in a warning. Keep build and release
tooling out of it.

Both kinds leave out the same publisher material and write the same manifest
fields (`tag`, `db_type`, `host_name`, `container_hostname` and the rest).
Both keep the payload in a top-level `files.tar.gz` with the same layout, so a
stateless pack also works as an `ldm run --samples` pack on LDM v2.26.x.
`--stateless` cannot be combined with `--snapshot` or `--use-latest`.

A package without `package_kind` is stateful. Every package made before the
field existed therefore imports exactly as it did.

Use a stateless package when the content lives in the assets rather than the
database, for example a site initializer that builds its site on first boot.
A stateless package can be built on a CI runner with nothing running, which
sidesteps the problem described in the next section.

### ⚠️ CI/CD Release Pipelines vs. Local DB Packaging

When packaging an `.ldmp` release using automated CI/CD pipelines (e.g. GitHub Actions), it is important to note that the database containers are typically **offline/not running** in the headless CI environment.

If your repository contains custom build/packaging hooks that query active Docker containers (for example, checking for running databases to export schemas), the resulting `.ldmp` package will be generated with a vanilla or blank database, resulting in a default welcome site when other developers import it.

#### Case Study: Liferay AI Commerce Accelerator (AICA)

- **The Issue**: AICA's packaging script (`scripts/package-ldmp.sh`) checks for the running database container using `docker ps | grep -q "aica-db"`.
- **Headless CI Failure**: In GitHub Actions (`release.yml`), the database container `aica-db` is not running. The packaging hook falls back to generating a blank `database.sql` and an empty `files.tar.gz`. The resulting `.ldmp` package uploaded to the GitHub Release is empty.
- **The Solution**:

  1. Build the package **locally on your host machine** where your active database container is running:

     ```bash
     ldm package
     ```

  2. Manually upload the populated `.ldmp` package and its `.ldmp.sha256` checksum directly to your GitHub Release assets, replacing the empty files created by the headless CI builder.

## `hydrate` (Local Cloud Backup Hydration)

Creates or restores a project from a local Liferay Cloud backup layout (`database.gz` and `volume.tgz`).

### Database Handling

LDM automatically attempts to detect the database type (MySQL or PostgreSQL) by analyzing the `database.gz` dump header.

- **Auto-Detection**: If the type is successfully detected, LDM will use it automatically.
- **Validation**: If you specify `--db`, LDM verifies it matches the backup. A mismatch will cause the command to exit.
- **Ambiguity**:
  - In **interactive mode**, if detection fails, LDM prompts you to select a type (defaulting to `postgresql`).
  - In **non-interactive mode**, if detection fails and no `--db` is provided, LDM exits with an error.

```bash
# LDM will auto-detect the DB type from the backup
ldm hydrate /path/to/backup/folder [project-name]

# Manually specify or override (validated against the backup)
ldm hydrate /path/to/backup/folder my-project --tag 2024.q1.3 --db postgresql
```

## `cloud-fetch` (Fetch Cloud State)

Synchronize an **existing local project** with data, logs, and configuration from Liferay Cloud (LCP). This is used for local debugging and state hydration, not for importing source code.

> [!NOTE]
> **Prerequisite:** You must have the [LCP CLI](https://customer.liferay.com/documentation/cloud/latest/en/reference/command-line-tool.html) installed and authenticated (`lcp login`).

```bash
# 1. Discover available cloud environments
ldm cloud-fetch --list-envs

# 2. Stream remote logs from UAT to your local terminal
ldm cloud-fetch [project] uat liferay --logs

# 3. Pull the latest Cloud backups (DB/Data) into your local project snapshots
ldm cloud-fetch [project] uat --download

# 4. Sync Cloud environment variables to your local project metadata
ldm cloud-fetch [project] uat --sync-env
```

## `reset` and `re-seed`

Surgically clear project data folders or completely restore a project to its original vanilla state. These commands require the project to be stopped.

```bash
ldm reset [project] [target]      # Clear specific data (state|db|global-search|all)
ldm re-seed [project]             # Wipe ALL data and re-apply vanilla seed
```

**Available Targets (for `reset`):**

- **`state`** (Default): Clears the `osgi/state` folder and its named volume.
- **`data`**: Clears the project's data folder and its named volume.
- **`logs`**: Clears the project's log directory.
- **`db`**: Removes the project's database volume (`<project>-db-db-data`).
- **`global-search`**: Deletes this project's indices from the shared Global
  Search node. Scoped by the project's own index prefix, excluding any
  registered project whose prefix extends it (LDM-#2313), so no other
  project's indices are touched.
- **`all`**: Clears `state`, `data`, `logs`, `db` and `global-search`, and
  tears the stack down with `docker compose down -v` so anonymous volumes go
  too.
- **`search`**: **Refused, not implemented.** A sidecar Elasticsearch runs
  inside the Liferay container and only exists while that container runs, but
  `reset` stops the stack before it wipes anything — so there is no endpoint
  left to delete through. Its index files live in the project's own data
  volume, so `ldm reset <project> data` removes them. See
  [LDM-#2127](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2127).

A comma-separated list is accepted: `ldm reset demo state,db`. Duplicates
collapse and the order you give is kept.

An unrecognised target is **refused with exit 1**, naming the valid ones.
Before LDM-#2127 any string was accepted and reported success having done
nothing.

Liferay writes `logs/` and `data/` as uid 1000. On native Linux, where your
host uid is often something else, `reset` cannot delete those files directly;
it reclaims their ownership through a short-lived `alpine` helper container
and retries. Before LDM-#2356 it failed with `PermissionError` instead.

**Examples:**

```bash
ldm reset demo state          # Clear OSGi state for 'demo'
ldm reset demo db             # Remove the database volume only
ldm reset demo all            # Total project data wipe, database included
ldm re-seed demo              # Total project reset to Day Zero (Seeded)
```

> **`all` includes the database.** Before LDM-#2118 it did not: the teardown
> omitted `-v` and the volume sweep looked for `<project>-data` and
> `<project>-state`, never `<project>-db-db-data`. The command reported
> success, the project showed as `Not Created`, and the next start quietly
> booted the old database.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-23* | *Last Reviewed: 2026-12-23*
