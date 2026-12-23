# Client Extensions & Workspace Integration Guide

> [!NOTE]
> This guide details how Liferay Docker Manager (LDM) discovers, links, routes, and hot-reloads Liferay Client Extensions (CX) and Liferay Workspace projects.

---

## 🔌 1. Linking a Client Extension Workspace (`ldm link`)

To attach a local Liferay Workspace or standalone Client Extension directory to a running Liferay container, run:

```bash
ldm link /path/to/my-client-extension
```

When `ldm link` is executed, LDM automatically performs the following actions:

1. **Workspace & CX Discovery**: Scans the directory for `client-extension.yaml`, `LCP.json`, and `bnd.bnd` configurations.
2. **Subdomain Route Generation**: Parses `client-extension.yaml` and `LCP.json` to generate virtual subdomains (e.g. `http://my-cx.my-project.local:8080`).
3. **Container Link Storage**: Persists the link mapping in `.liferay-docker.meta` so the extension automatically re-attaches across container restarts.
4. **File Watcher Initialization**: Launches a background file watcher to synchronize built assets (`build/libs/*.zip` or `dist/`) into Liferay's auto-deploy directory.

---

## ⚡ 2. Server-Side Client Extensions (SSCE)

Server-Side Client Extensions (such as Spring Boot OAuth2 resource servers or Node.js microservices) require dedicated container sidecars.

LDM manages SSCE containers out of the box:

- **`LCP.json` Parsing**: Reads port specifications, environment variables, and memory limits from `LCP.json`.
- **Dynamic Docker Compose Sidecars**: Generates dynamic Compose fragments to spin up the SSCE microservice alongside Liferay on the same internal container network.
- **Automated OAuth2 ERC Wiring**: Injects Liferay OAuth2 External Reference Codes (ERC) so the microservice and Liferay authenticate seamlessly.

### Memory limits

The `memory` value in an extension's `LCP.json` is in MB, and LDM applies it as a hard Docker limit, with swap capped at the same value so a machine with swap cannot stretch it. An `LCP.json` without `memory` gets 512 MB. LDM never raises the value for you: it's yours, and it's the value Liferay Cloud applies too.

If a service needs more than its limit, the kernel kills it. Docker restarts it up to three times (see *Restarts after a crash* below), and if it is still being killed after that it stays down. `ldm run` and `ldm wait` report it once Liferay is ready, and `ldm doctor` fails its **Extension Memory** check:

```text
❌  Client extension 'ecopulseheadlessauth' was killed for running out of memory (container myproj-ecopulseheadlessauth).
ℹ  Its limit is 50 MB, from "memory": 50 in client-extensions/ecopulse-headless-auth/LCP.json.
ℹ  Raise "memory" in that LCP.json, then run 'ldm run myproj' again. LDM applies the value as written and does not change it.
```

Docker does not always flag such a kill as out of memory. When an extension has exited with code 137 while the project's Liferay is still running, or is between restarts after such an exit, LDM reports it the same way, worded as *exited with code 137 while the project was running, most likely killed for running out of memory*. An extension that exits after `ldm stop` is not reported.

To see what a service actually uses, check `docker stats` while it runs.

### Restarts after a crash

Each extension that runs a service gets `restart: on-failure:3` in the generated compose file. If the service exits with a non-zero status (a crash at start-up, or an out-of-memory kill), Docker restarts it, up to three times. After that it stays down, and its last exit code and `OOMKilled` flag remain visible in `docker inspect`. If it recovers on a retry, `ldm status` shows it running, and `docker inspect -f '{{.RestartCount}}' <container>` shows how many retries it took (LDM-#2594).

To bring a stopped extension back while the project runs, deploy a fixed zip with `ldm deploy <project> <zip>`, or rebuild it as it is with `ldm deploy <project> <project>-<LCP id> --rebuild`. Either recreates that container alone. `ldm run` refuses a project that is already running (LDM-#2743).

The policy applies only to service containers. `kind: Job` extensions are meant to exit, and get no container. Static extensions get no container either. Liferay, the database and search get no restart policy. `ldm stop` and `ldm down` are unaffected: Docker never restarts a container that was stopped on purpose.

### Which extensions get a container

Liferay's client-extension build writes a `Dockerfile` and an `LCP.json` into
**every** extension, static ones included, so neither file on its own says an
extension is a service. LDM runs a container for an extension only when all of
these hold:

- it has a `Dockerfile`;
- its `LCP.json` is not `kind: Job` and does not set `deploy: false`;
- it is not static. An extension is static when its `LCP.json` declares no
  `ports` and either sets `loadBalancer.cdn: true` or declares only the types
  `customElement`, `themeCSS`, `themeFavicon` or `themeSpritemap` -- **and**
  its `Dockerfile` is the one the build generates for those:
  `FROM liferay/caddy` followed by `COPY static/ /public_html/`, and nothing
  else.

That is how the build packages themes, favicons, spritemaps and custom
elements: a `liferay/caddy` image serving `static/`, with the CDN flag set and
no ports. On a self-hosted portal Liferay serves those files itself, from the
deployed zip, so a container would only duplicate them. A declared port
always makes an extension a service, whatever its type, because something is
listening on it (LDM-#2534).

A static extension whose image you customised -- its own `Caddyfile`, another
base image, an extra `RUN` step -- keeps its container. It serves something the
deployed zip does not, so dropping it would change what Liferay serves.

### Your extension's config tree can be rewritten after it starts

LDM points your extension at `LIFERAY_ROUTES_CLIENT_EXTENSION` and
`LIFERAY_ROUTES_DXP`, and **Liferay — not LDM — writes what is inside them.**
It rewrites that tree when it deploys a client extension, which can be minutes
after your container started and read it.

That matters because the tree carries the OAuth2 credentials Liferay generates
when it registers your application. **An extension that resolves its
credentials once at startup and caches the result for the life of the process
will keep working until its access token expires, then fail to renew and never
recover** — the cached client id no longer matches what Liferay has.

The failure is unpleasant to diagnose: authentication works for several
minutes, then stops permanently, with nothing in the logs at the moment
anything changed.

**LDM restarts your extension's container when that happens**
([LDM-#2743](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2743)).
Only that extension's container, of any extension type that has one, and never
another extension, Liferay, the database or search. LDM waits until the new
routes have stopped changing, then says which container it restarted and why:

| When | What LDM does |
|---|---|
| `ldm deploy <zip>` | Waits up to 30 seconds for Liferay to re-publish the extension's routes, then rebuilds its image and recreates its container. Before this, placing a zip never rebuilt the image, so the new code did not run either. |
| `ldm run` | Already rebuilds every extension image and recreates a container whose image changed. Once the portal is ready, it also restarts any extension whose routes changed during the run. Skipped with `--no-wait`, because nothing waits for the portal. |
| The `ldm dev` file watcher (`ldm monitor`, started by `ldm link`) | Rebuilds and recreates an extension when it deploys that extension's zip, as `ldm deploy` does. While it runs, it also watches each extension's `routes/default/<projectName>` and restarts the extension when its routes change, whatever caused it. |

There is no setting for this. An extension that has no container (a
`kind: Job`, or a static extension served from its zip) is not affected.

> [!NOTE]
> **Not covered: a zip copied into `osgi/client-extensions/` by hand while
> nothing of LDM's is running.** No LDM process runs in the background, so
> nothing sees the routes change. Run the watcher, use `ldm deploy`, or
> restart the container yourself with `docker restart <project>-<LCP id>`.
> The routes watch and the wait in `ldm deploy` also run only for a project on
> this machine. On a remote node Liferay writes the routes there, so
> `ldm deploy` rebuilds the extension without waiting for them. A container
> that is not running is never started: the next `ldm run` builds it.

**Re-reading the tree on a 401 is still good practice.** It is correct
whether or not the rewrite happened, costs nothing when it did not, and covers
the cases above that LDM does not. But you cannot rely on it with Liferay's
own Spring Boot library: `com.liferay.client.extension.util.spring.boot3`
1.0.9 builds its OAuth2 client registration once at startup and never re-reads
it, and its token refresh keeps sending the old secret. A restart is the only
way such a service picks up re-published routes, which is why LDM restarts.

> [!NOTE]
> LDM sends your container no event or signal when the tree changes. It tells
> the container the two paths, and restarts it in the cases above.

The directory is named from the extension's **`projectName`**, not the `id` in
its `LCP.json`. The two differ for most extensions, and reading the id-named
path finds a real, empty, readable directory rather than an error
(LDM-#1944). [The Routes Tree](../explanation/routes-tree.md) has the full
contract: the mounts, the exact variable values, and when Liferay fills the
tree.

### LDM rewrites `localhost` OAuth URLs as it imports your extension

Your extension's `client-extension.yaml` (or its
`*.client-extension-config.json`) is written for local development, so its
`.serviceAddress`, `homePageURL` and `redirectURIs` normally name `localhost`.
When the project has a real host name, LDM rewrites those to the externally
reachable URL while importing the zip, and bumps `buildTimestamp` so Liferay
re-evaluates the extension instead of reusing what a restored snapshot
database already holds.

`ldm run`, `ldm deploy <zip>` and the `ldm dev` file watcher all write the same
addresses, and `ldm deploy` and the watcher write them before the zip reaches
`osgi/client-extensions/`, so a running Liferay never reads it on `localhost`
and no restart is needed
([LDM-#2707](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2707)).
`ldm import` rewrites too once the project has a host name. Before the first
boot it may not have one yet, and then the next `ldm run` writes the addresses.

Where each URL points depends on who calls it
([LDM-#2601](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2601)):

| Block | Called by | `.serviceAddress` / `homePageURL` |
|---|---|---|
| `oAuthApplicationHeadlessServer` (a microservice) | Liferay, for object and workflow actions | the extension's container on `liferay-net`: `<project>-<LCP id>:<port>` over `http` |
| `oAuthApplicationUserAgent` | a browser, and Liferay for the actions bound to it (below) | the public host Traefik routes: `<LCP id>.<host>` |

Liferay calls a headless server at its `homePageURL` plus the action's path.
Inside the Liferay container the public host resolves to Liferay itself, so the
container address is the only one that answers there. Redirect URIs are always
public, because the browser follows them.

Liferay also calls a user-agent application: for the object actions, workflow
actions and validation rules bound to it, at its address plus each action's
`resourcePath`. That address stays public for the browser, so LDM makes each
of those actions' relative `resourcePath` absolute on the container instead:
`/object-action` becomes `http://<project>-<LCP id>:<port>/object-action`.
Liferay calls an absolute `resourcePath` as written. One that is already
absolute is left as it is (LDM-#2707).

A user-agent application that a `commercePaymentIntegration` in the same zip
names in `oAuth2ApplicationExternalReferenceCode` is treated like a headless
server: it gets the container address over `http`. Liferay calls a payment
integration at the application's `homePageURL` plus a fixed path
(`/set-up-payment`, `/authorize`, `/capture`, `/cancel`, `/refund`), with no
`resourcePath` to make absolute, and no browser calls that address because
Liferay serves the payment page. Its redirect URIs stay public
([LDM-#2745](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2745)).

The public host uses the extension's
LCP id, not its folder name: Traefik routes `ecopulseheadlessauth.<host>`, and
`ecopulse-headless-auth.<host>` answered 404. An address an older LDM wrote
with the folder name is corrected on the next run.

Both forms are rewritten -- `http://localhost:8080/callback` and
`http://localhost/callback` alike. Only the `localhost` **origin** is
replaced, so a host that merely contains the label, such as
`https://app.localhost.example.com/callback`, is deliberately left as it is.

If a URL LDM is responsible for still points at `localhost` once the rewrite
has run, it now says so:

```text
WARNING: These OAuth URLs in 'my-ext' still point at localhost after the
rewrite to http://my-ext.my-host.local: https://app.localhost.example.com/cb
```

That is a warning rather than an error, because the URL may well be correct.
It exists because the rewrite used to skip any URL it could not match and
report nothing at all, leaving the extension pointing at `localhost` with no
indication of why (LDM-#2175).

### OAuth applications must be listed in `LCP.json`

A microservice that looks up its OAuth application by ERC -- for example
`lxcConfig.oauthApplication(erc)` from `@rotty3000/config-node` -- resolves
only an ERC named in `LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES`, a
comma-separated list. **This variable is required, and supplying it is your
job:** Liferay's PaaS documentation puts it in the `env` block of the
microservice's `LCP.json`, as required for all microservice client
extensions. Neither DXP nor LDM writes it. LDM passes your `LCP.json` `env`
block into the container, so the same entry works locally and on PaaS.

```json
"env": {
    "LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES": "my-service-oahs,my-service-oaua"
}
```

Without it, config-node 0.4.1 throws
`TypeError: Cannot read properties of undefined (reading 'includes')`, which
says nothing about the cause; from 0.4.2 the lookup returns `undefined`
instead.

LDM warns when all of these hold for a client extension directory:

- it declares an `oAuthApplicationHeadlessServer` or
  `oAuthApplicationUserAgent`;
- it is a microservice: it has an `LCP.json` and a `Dockerfile`, and is not a
  `Job`;
- its `package.json` lists `@rotty3000/config-node` or
  `@liferay/client-extension` in `dependencies` or `devDependencies`;
- its `LCP.json` `env` has no `LIFERAY_OAUTH_APPLICATION_EXTERNAL_REFERENCE_CODES`
  at all.

The warning names the line to add, listing every declared ERC; trim it to the
applications the service actually looks up. It appears when `ldm import` or
`ldm link` reads the workspace, and in `ldm doctor`'s project health. It is a
warning, never an error.

Other runtimes are not checked. A Spring Boot extension reads
`liferay.oauth.application.external.reference.codes` from its own
`application-default.properties` and fails clearly at startup without it.
A list that is present but leaves out a declared ERC is not a warning either:
leaving out an application the service never looks up is normal. `ldm doctor`
mentions it only with `--info` or `--verbose`.

config-node can also read the key from an `application.json` in the process's
working directory or project root. LDM does not count that file, because
which one is read depends on the working directory at runtime. Use the
`LCP.json` entry.

Do not try to put the list into the routes tree instead: Liferay recreates
`routes/default/<project>` on every publish (LDM-#2407).

### Removing an extension from a project

`ldm undeploy` takes a client extension out of a project in one step
(LDM-#2654). It is the reverse of `ldm deploy`, and also removes OSGi modules;
see [`undeploy`](../reference/cli/core.md#undeploy).

```bash
# From inside the project folder; name it by folder name or LCP.json id
ldm undeploy my-microservice

# Name the project too, skip the prompt, and remove the image as well
ldm undeploy my-project my-microservice -y --remove-image

# Every client extension in the project, leaving the modules alone
ldm undeploy my-project --all --cx-only
```

It lists what it will remove, prints a caution, and asks before removing
anything (default: no). Then, for each extension, it:

1. Stops and removes the extension's container, and only that one. Its Traefik
   route is a label on the container, so the route goes too.
2. Deletes `osgi/client-extensions/<name>.zip`. Liferay undeploys the extension
   and removes its OAuth application.
3. Deletes `client-extensions/<name>/` and `client-extensions/<name>.zip`. Left
   in place, either would bring the service back on the next `ldm run`.
4. Removes the service from `docker-compose.yml`. For a project on a remote
   target, it syncs the project to the node so Liferay there loses the zip.
5. With `--remove-image`, removes the image `<project>-<LCP id>:latest`. The
   image is kept by default.

Liferay is not restarted. The next `ldm run` regenerates `docker-compose.yml`
in full, including Liferay's own variables for the extensions that remain.

> [!WARNING]
> **Remove what still uses the extension in Liferay first.** An object
> validation rule whose extension is gone blocks every save of its object
> (`Engine function#... does not exist`), and a workflow action whose extension
> is gone leaves entries pending. Delete those validation rules, actions and
> workflow steps before you remove the extension. LDM does not check for them.

A name that also matches an OSGi module is refused until you add `--cx-only`.
An unknown name, a name that matches more than one extension, a name
containing a path, or an extension folder that resolves outside the project (a
symlink into a linked workspace, say) is refused with exit code 1, and nothing
is removed.

---

## 🔄 3. Live Hot-Reloading Workflow

LDM uses an atomic file synchronization pipeline to eliminate deployment race conditions:

1. **Staged Copy**: Built archives are written to a temporary staging buffer outside the active deploy scanner path.
2. **Permission Fixing**: Applies POSIX permissions (`chmod 666`, `chown 1000:1000`) so the internal Liferay process (`liferay` user) can read the deployment archive immediately.
3. **Atomic Move**: Atomically moves the archive into the `deploy/` directory, preventing Liferay's `AutoDeployScanner` from reading incomplete zip headers.

To monitor live deployment logs and hot-reloading events:

```bash
ldm logs -f
```

## 4. Site Initializers and Batch Extensions Are Deployed After the First Boot

**Site-initializer** and **batch** client extensions are the CX types LDM does
*not* hand to Liferay before a project's first boot. They are staged under
`<project>/.ldm/deferred-client-extensions/` and copied into
`osgi/client-extensions/` once the portal reports healthy: batch extensions
first, then site initializers. Why batch extensions are included is covered
below, under *Batch extensions*.

### Why

Measured on a live DXP `2026.q3.0`. When a site initializer is already present
in `osgi/client-extensions/` as the portal starts against an empty database,
`SiteInitializerClientExtension`'s bundle tracker opens *before* the built-in
`welcome` and `cms` site initializers have created the Guest site's layouts,
and `ServiceContextFactory` needs one:

```text
ERROR bundle com.liferay.site.initializer.extender:1.0.147
  [SiteInitializerClientExtension(4567)] : The activate method has thrown an exception
java.lang.RuntimeException: java.lang.NullPointerException:
  Cannot invoke "com.liferay.portal.kernel.model.Layout.getGroupId()" because "layout" is null
    at com.liferay.portal.util.PortalImpl.getCanonicalURL(PortalImpl.java:1556)
    at com.liferay.portal.kernel.service.ServiceContextFactory._getInstance(ServiceContextFactory.java:176)
    at ...SiteResourceImpl.putSiteSiteInitializer(SiteResourceImpl.java:201)
    at ...SiteInitializerClientExtension.addingBundle(SiteInitializerClientExtension.java:94)
```

**The failure is silent.** The bundle still logs `STARTED`, no site is created,
no fragments are imported, no page exists, and the only sign is one stack trace
among several thousand startup lines. The same artifact dropped into the
already-running portal initialises in ~100 ms.

It does not reproduce on a *later* boot, because
`SiteResourceImpl.putSiteByExternalReferenceCode` early-returns once a group
with that external reference code exists — so a project hydrated from a
database snapshot never sees it. Only a **fresh** project does, which is
exactly what `ldm import` creates.

### How LDM detects one

By the header the extender itself tracks — `Liferay-Client-Extension-Site-Initializer`
in the built zip's `WEB-INF/liferay-plugin-package.properties`. Not the file
name, and not the `type: siteInitializer` line in `client-extension.yaml`:
that is a source-side descriptor which the Gradle build consumes and does not
place in the artifact.

### What you will see

```text
  + Held back until first boot completes: my-site-initializer.zip
```

...during `ldm import`, and then, once the portal is healthy:

```text
Deploying site initializer(s) held back from the first boot: my-site-initializer.zip
```

### Batch extensions

A batch client extension present in `osgi/client-extensions/` as a fresh
portal starts imports during startup. On 2 of 4 ldm-cx-samples CI boots, the
object definitions it created were approved, but their REST endpoints were
never registered: `/o/c/<object>` answered 404 for the rest of the run, and
redeploying the batch on the running portal brought them back at once
([LDM-#2614](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2614)).
LDM detects one by `Liferay-Client-Extension-Batch` in the same properties
file, and holds it back with the site initializers:

```text
Deploying batch client extension(s) held back from the first boot: my-batch.zip
```

They are held back wherever a zip is written before the first boot (`ldm
import`, a snapshot restore, a stateless package), and once more just before
a new project's stack starts, for a zip that arrived some other way, such as a
samples package packed by an older LDM. That last step applies only to a
project LDM created and that has not completed a boot yet (the
`first_boot_pending` key in its meta). An existing project's extensions are
never moved, because Liferay would import them again.

### Fragment collections in `deploy/`

A fragment-collection zip in `deploy/` is imported by Liferay's
`FragmentFileInstaller` while a fresh portal is still starting, before the
company's fragment permission exists. The import is refused ("Someone may be
trying to circumvent the permission checker"), Liferay still logs `Deployed
... successfully`, and the collection never appears
([LDM-#2619](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2619)).
So on a new project's first boot LDM parks those zips in
`.ldm/deferred-deploy/`, recognised by the `collection.json` or
`fragment.json` they carry. Nothing else in `deploy/` moves, the activation
key included. Once the portal is healthy, after the batch imports and before
the site initializers, LDM puts them back in `deploy/` (scanned at runtime)
and waits for Liferay to log each one as deployed:

```text
Deploying fragment collection(s) held back from the first boot: my-fragments.zip
```

A project created by `ldm import` counts as new whether the package came from
a local file or a GitHub release, and so does one an import overwrites. Before
v2.27.2 a local `ldm import <file.ldmp>` did not, so its fragment collections
were imported mid-startup and refused
([LDM-#2639](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2639)).

When the project also deploys a batch client extension, the initializer waits
for its import first, so a display page template is never imported before the
object fields it maps to are published
([LDM-#2578](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2578)).
LDM expects one import task per data file in the folder the extension names
in `Liferay-Client-Extension-Batch` (`batch/*.batch-engine-data.json`). It
reads this boot's Liferay log -- from the container's start, so a restart's
earlier imports do not count -- and deploys once the batch bundle has logged
`STARTED <Bundle-SymbolicName>_<version>` and every import task started this
boot has finished, with both holding unchanged for ten seconds. Neither side
of that line is assumed: Liferay runs import tasks of its own at startup,
before any batch extension starts, and a batch extension may import during its
own activation -- before the `STARTED` line -- or just after it:

```text
Waiting for 3 batch import task(s) to finish before deploying site initializer(s)...
```

The wait is bounded at five minutes; past that the initializer is deployed
anyway, with a warning.

Fragment overrides are then applied only once each held-back initializer has
finished its site -- Liferay logs `Initialized <site> for group <id> in <n> ms`
-- because an initializer imports its pages over whatever was patched before
it ([LDM-#2587](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2587)).
This wait is bounded at five minutes as well. A task the log reports as failed (`Unable to update
batch engine import task`) is warned about, since an initializer that uses
what it imports may come out incomplete.

If that wait runs out, LDM says which site is missing rather than only how
many: a site Liferay logged `Initializing <site> for group <id>` for but never
finished is named, and an initializer that never started is counted against
the zips that were deployed. It then takes a thread dump of the portal with
`jcmd` inside the container and saves it under the project's `logs/` folder,
so where the initializer was stuck can be read after the fact
([LDM-#2659](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2659)):

```text
Site initializer(s) did not finish within 300s (1 of 2); applying fragment overrides anyway.
Started initialising but never finished: EcoPulse Smart City.
Thread dump of the portal saved to /path/to/project/logs/ldm-thread-dump-20261209-065646.txt
```

If the JVM logged `CodeCache is full` while Liferay was starting, the timeout
says so too, and names the flag that gives it the full cache
([LDM-#2668](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2668)).
A full cache was seen in two of the three ldm-cx-samples boots where a site
initializer stopped without an error, so it is reported as a likely factor
rather than a certain cause:

```text
The JVM code cache filled up while Liferay was starting ('CodeCache is full'), which can make a site initializer stop without logging an error. To give it the full cache: 'ldm stop my-project', then 'ldm run my-project --jvm-tiered-stop-at-level false'.
```

### Scope of the deferral

| Path | Behaviour |
|---|---|
| `ldm import` hydration | Deferred — the portal has not booted yet |
| `ldm deploy` | **Not** deferred — the portal is already up, which is the moment that works |
| `ldm dev` file monitor | **Not** deferred — same reason |
| Every other CX type | **Not** deferred — they are fine where they are |

### OAuth applications whose scopes name objects

An OAuth client extension that asks for a scope on an object -- such as
`c_aicaconfiguration.everything` -- can register without it on a fresh boot.
This is Liferay's behaviour, not LDM's, and holding the initializer back
neither causes it nor would avoid it.

The AI Commerce Accelerator ran into this
([LDM-#2297](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2297)).
Its OAuth application was registered twice, about eight minutes apart, with
two different client ids. The first registration lacked the object scope. The
microservice got 401 and 403 responses for about ten minutes, until its SDK
recovered from `invalid_client` and switched to the second registration.

What happened, in order:

1. **The object did not exist yet.** Its definition is in AICA's *batch*
   client extension, which deploys on the first boot alongside the OAuth
   ones. Batch data is imported asynchronously after the extensions register:
   the OAuth applications registered at 16:28:07, and the first batch import
   started at 16:28:21.
2. **Liferay resolves an application's scopes when it is registered, and does
   not revisit them** when the object's scope appears later. The analysis is
   AICA's, from Liferay's source, and is being raised with Liferay
   ([AICA#1387](https://github.com/peterrichards-lr/liferay-ai-commerce-accelerator/issues/1387)).
3. **The second registration is the held-back initializer deploying.** It
   carries an OAuth application of its own, and the microservice's
   applications re-registered with it -- this time resolving the scope, which
   by then existed.

So the deferral is what repairs the scope, not what removes it. Deploying the
initializer earlier would not help: it fails silently when deployed before the
portal is up ([LDM-#1779](https://github.com/peterrichards-lr/liferay-docker-manager/issues/1779)),
and AICA's own pipeline holds it back for the same reason.

If an OAuth client extension needs scopes for objects:

- **Do not cache the first client id or token for the life of the process.**
  On `invalid_client`, or a 401 or 403 shortly after boot, read the
  configuration under `/etc/liferay/lxc/` again and fetch a new token.
- **Expect a window after a fresh boot** in which those scopes are missing.
  This only happens on a fresh project, such as one created by `ldm import`.
  A project restored from a database snapshot already has the object
  definitions.

If you boot with `--no-wait`, readiness is never reached and the artifact stays
staged until a later `ldm run` or `ldm wait` completes. Nothing is lost; the
zip is still in `.ldm/deferred-client-extensions/` and travels with a `.ldmp`
package built from the project.

To deploy a staged initializer by hand into a portal that is already running:

```bash
cp .ldm/deferred-client-extensions/*.zip osgi/client-extensions/
```

---

## 🔐 5. Testing Authorisation

**Your LDM project is more permissive than a customer's instance.** An
authorisation check that passes here can fail in production, and the local test
cannot tell you.

LDM never sets `omniadmin.users`, so projects run with Liferay's default:

> If the `omniadmin.users` property is not set or is empty, users with the
> **Administrator** role in the **default instance** are also considered Omni
> Admins.

So the Administrator account satisfies `isOmniadmin()`, and any endpoint gated
on it succeeds. The same code deployed somewhere that sets `omniadmin.users`
explicitly, or where the caller belongs to a **non-default** instance, returns
403.

That is a test which cannot fail — the assertion is fine, the environment
guarantees it passes.

### Reproducing the stricter posture

Set this in `files/portal-ext.properties` and restart:

```properties
omniadmin.users=some-other-screen-name
```

Then re-run the check. If it still passes, the gate is genuinely satisfied
rather than satisfied by the default.

Worth doing whenever you are testing:

- an OSGi module or client extension that gates on `isOmniadmin()`
- anything called by a **service account** rather than an interactive user, since
  a service account is far less likely to hold Administrator in a real
  deployment
- a permission cascade, where the branch you think is being exercised may not be

LDM keeps the permissive default deliberately: it matches stock Liferay, and
this is a local development and demo sandbox (see
[Security Posture](../reference/security.md)). The point is not that the default
is wrong, but that it is invisible — and it makes authorisation tests
optimistic.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-23* | *Last Reviewed: 2026-12-23*
