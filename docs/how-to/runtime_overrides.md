# LDM Runtime Overrides & Fragment Substitutions

Liferay Docker Manager (LDM) provides powerful dynamic substitution capabilities during the `ldm import` runtime injection step. This allows `.ldmp` packages to adapt to the developer's specific local environment (e.g., custom domains, `localhost` port bindings, or shared infrastructure tunnels) automatically.

When a `.ldmp` package contains an `.ldm/fragment-overrides.json` file, LDM processes this JSON file immediately after importing the workspace and starting the Liferay container. It uses Python's `string.Template` engine to perform variable expansion on all values before using Liferay's Headless APIs to patch the Fragment Entry or Custom Element configurations.

## Available Variables for Substitution

The following variables are available to be referenced using standard shell syntax (e.g., `${VARIABLE_NAME}`) in your `fragment-overrides.json`.

### 1. Client Extension Routing Variables

These are the most commonly used variables for routing frontend components to backend microservices.

* `LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_[ID]`
  * **Description**: The absolute, public-facing URL mapped to the microservice by LDM's Traefik reverse proxy (or direct port binding on `localhost`).
  * **Usage**: Use this when a *frontend* component (running in the user's browser) needs to connect to the microservice. This guarantees the correct protocol (`http`/`https`), subdomain, and port based on the host environment's SSL and routing configurations.
  * **Example**: `https://ai-commerce-accelerator-microservice.aica.local`
  * **`[ID]`** is the extension's LCP id upper-cased, and also its folder name with hyphens turned into underscores, when the two differ. `ecopulse-microservice` declares the id `ecopulsemicroservice`, so both `..._ECOPULSEMICROSERVICE` and `..._ECOPULSE_MICROSERVICE` resolve (LDM-#2585).
  * **A variable that does not resolve is not written.** The field is left out of the override, the fragment keeps its own value, and LDM warns naming the variable. Before LDM-#2586 the literal `${...}` reached the page.
  * **On `localhost`** it is `http://localhost:<port>`, where the port is the one the extension is *published* on, read from Docker. That is not always the extension's own port: a second project running at the same time gets remapped ports (e.g. `3008` for a microservice listening on `3001`), and before LDM-#2583 its fragments were pointed at the first project's service.

* `LIFERAY_ROUTES_CLIENT_EXTENSION_[ID]`
  * **Description**: The internal Docker network route to the client extension backend (e.g., `http://[container-name]:[port]`).
  * **Usage**: This variable is natively provided by Liferay and is intended for *backend* or internal Liferay communication (such as OAuth2 application integrations or Liferay objects calling out to the extension). **Do not use this for frontend requests**, as the browser cannot resolve internal Docker container hostnames.
  * **Example**: `http://aica-ai-commerce-accelerator-microservice:3001`

*(Note: Replace `[ID]` with the normalized uppercase ID of your client extension. Any hyphens `-` in the ID are converted to underscores `_`.)*

### 2. Standard LDM Metadata Variables

LDM explicitly injects a suite of standard metadata variables into the expansion environment, allowing fragments to configure themselves based on the active LDM project settings.

* `LDM_PROJECT_ID`
  * **Description**: The internal, sanitized name/ID of the LDM project.
  * **Example**: `aica`
* `LDM_HOST_NAME`
  * **Description**: The primary host domain assigned to the project.
  * **Example**: `aica.local` (or `localhost`)
* `LDM_SSL_ENABLED`
  * **Description**: A boolean string indicating whether SSL and Traefik routing is enabled for the LDM project.
  * **Example**: `true` or `false`
* `LDM_HTTP_SCHEME`
  * **Description**: The active HTTP scheme based on the SSL configuration.
  * **Example**: `https` or `http`
* `LDM_BASE_URL`
  * **Description**: The fully qualified base URL to reach the Liferay instance.
  * **Example**: `https://aica.local` (or `http://localhost:8080`)

### 3. Native Docker Container Environment Variables

In addition to the variables listed above, LDM parses the active Liferay container's entire environment stack. This means **any environment variable present inside the Liferay container** is also available for substitution in your `fragment-overrides.json`.

* **Example**: `${LIFERAY_WORKSPACE_ENVIRONMENT}` could resolve to `dev`, `local`, `uat`, or `prd`.

## How the override is applied

LDM tries three routes in order, stopping at the first that works.

### 1. Headless API

LDM first asks Liferay's API index (`/o/api`) which REST resources are
registered. If `headless-admin-site`'s page-specifications route is listed, it
uses it. If the app is registered without that route, LDM reads the app's
OpenAPI document to confirm, and if this DXP has no page specifications it goes
straight to the next route.

Asking the index matters on a restart. There Tomcat is up within seconds, while
`headless-admin-site` is still registering, and requesting the app's own
`openapi.json` at that moment answers 404, which Liferay logs as a
`WebApplicationExceptionMapper` ERROR. Until v2.27.2-pre.4 LDM took that 404 to
mean "no page specifications", fell back to the legacy patcher and left about
30 such ERRORs over five minutes. The index can answer 404 briefly too, but
Liferay logs nothing for it, and LDM keeps waiting until the app is listed. It
gives up only if the app is still missing 60 seconds after the index first
answers, which is the case on a DXP without it (LDM-#2605).

LDM then reads each page's **published** page specification and `PUT`s the matching
page element back with your values merged in:

```text
PUT /o/headless-admin-site/v1.0/sites/{site}/page-specifications/{spec}/page-experiences/{spec}-default/page-elements/{element}
```

The published specification is the one that counts: a draft change does not
reach the live page, and `.../publish` does nothing on any DXP line, so a draft
can never be promoted through Headless
([custom-osgi-modules#57](https://github.com/peterrichards-lr/liferay-custom-osgi-modules/issues/57)).
It is written first, and decides whether the override took.

Once a page's published specification has taken the override, LDM writes the
same values to its `-draft` specification too (LDM-#2592). Otherwise the draft
keeps the fragment's default, and publishing the page from the page editor
brings the default back. A refused draft write is reported but doesn't fail
the override, and a page whose published write was refused has its draft left
alone. The SQL fallback below already updated both, because it doesn't filter
by layout.

A specification whose element already holds every override value is not
written at all (LDM-#2606), so a second `ldm run` changes neither layout and
gives no restart advice. Before, both layouts were rewritten, and their
modified dates moved, on every run.

**Before 2026.Q4 this needs two feature flags**, both off by default.
`LPD-35443` gates the page-specification API and `LPD-74328` is checked inside
the `PUT`; with either off, Liferay answers 400 `UnsupportedOperationException`.
When a project on 2025.Q1 to 2026.Q3 has a `fragment-overrides.json`, LDM sets
both in `portal-ext.properties` and warns as it does so:

```properties
feature.flag.LPD-35443=true
feature.flag.LPD-74328=true
```

> [!WARNING]
> **`LPD-74328` is an unsupported `dev` flag.** LDM enables it for local and
> demo environments only. Do not carry it into a production configuration.
> 2026.Q4 and later need neither flag, and LDM sets neither there.

A refused `PUT` is reported as a warning with Liferay's reason, once per
element, then LDM tries the routes below. A refusal is treated as final: once
LDM has found the elements your overrides name, a 4xx on every write means
asking again will get the same answer, so it stops at once, makes one pass
with the legacy patcher, and goes to the database fallback. It keeps waiting,
up to `--fragment-patch-timeout`, only while no matching element has appeared,
because the site initializer may still be populating the pages.

On 2026.q4.0 the page-element route does not exist at all: that instance's
`headless-admin-site` OpenAPI has no `page-experiences` or `page-elements`
path, so the `PUT` answers 404 and the overrides are applied by the database
fallback.

**The page may need a restart.** The `PUT` writes the database, but on
2026.q1 LTS and 2026.q3.0 the rendered page kept the old value until Liferay
restarted. LDM says so after a successful update. Whether 2026.Q4 renders the
change at once has not been measured.

If the page-specification API is not available at all, LDM falls back to
`PATCH /o/headless-delivery/v1.0/page-elements/{id}`, which works on ordinary
pages but not on published site initializer pages (upstream
[LPD-47524](https://liferay.atlassian.net/browse/LPD-47524)).

### 2. The `fragment-override` OSGi module *(recommended, opt-in)*

Runs inside the portal, so the update goes through
`FragmentEntryLinkLocalService` and Liferay invalidates its own cache. **No
restart.** It merges your overrides over the existing values, leaving every key
you did not mention untouched.

> [!NOTE]
> **LDM cannot call the module yet.** Its endpoint takes a numeric
> `fragmentEntryLinkId`, and the Headless page elements LDM reads carry a
> layout-structure item id instead, so LDM skips this route
> ([#2427](https://github.com/peterrichards-lr/liferay-docker-manager/issues/2427)).
> The module still works when you call it yourself with a numeric id.

Two one-time steps, both deliberate — LDM does not do either for you:

```bash
# 1. Fetch the bundle and deploy it (v3.0.0 or later)
gh release download v3.0.0 \
  --repo peterrichards-lr/liferay-custom-osgi-modules \
  --pattern 'com.liferay.custom.fragment.override*'

shasum -a 256 -c com.liferay.custom.fragment.override-*.sha256

ldm deploy <project> com.liferay.custom.fragment.override-3.0.0-dxp-2026.q1.12-lts.jar
```

Every release also publishes a `modules.json` describing each bundle — its
symbolic name, version, DXP line, asset filename and checksum. Resolving the
asset from it rather than hardcoding a filename survives the next release:

```bash
gh release download v3.0.0 \
  --repo peterrichards-lr/liferay-custom-osgi-modules --pattern 'modules.json'

jq -r '.bundles["com.liferay.custom.fragment.override"].asset' modules.json
```

```properties
# 2. In files/portal-ext.properties
feature.flag.LPD-99955=true
```

To remove the bundle again, undeploy it by its name without the version.
Liferay uninstalls it; nothing is restarted:

```bash
ldm undeploy <project> com.liferay.custom.fragment.override --modules-only
```

**Require v3.0.0 or later.** Two earlier releases are unsafe or unusable here:
v1.0.0 replaced `editableValues` wholesale, so a partial override destroyed
every other value on the fragment; v2.0.0 fixed that but ships under the old
symbolic name (see below).

**Upgrading from v2.0.0? Remove the old bundle first.** v3.0.0 renamed the
bundle from `com.liferay.fragment.override` to
`com.liferay.custom.fragment.override`. OSGi treats a renamed symbolic name as a
*different bundle*, so deploying v3.0.0 does not supersede v2.0.0 — both resolve,
both register a JAX-RS application on `/fragment-override`, and which one answers
depends on resolution order. Delete the old jar from the project's
`osgi/modules/` before deploying the new one:

```bash
rm <project>/osgi/modules/com.liferay.fragment.override-*.jar
```

The retirement is also machine-readable — `modules.json` records
`"replaces": ["com.liferay.fragment.override"]` — so an automated deploy script
can prune by symbolic name rather than by filename, which matters because
Liferay strips versions from deployed filenames.

**Match the DXP line.** The bundle declares bounded OSGi ranges and resolves
only on the line named in its filename. Deployed against another line it will
not start, and LDM falls through to route 3.

### 3. Direct database patch *(last resort)*

Used only when both routes above fail. It works, but it is the weakest option
by some distance:

* a regex over a JSON column, so a value containing a quote can corrupt it
* an unscoped `WHERE` — every matching row in the instance is rewritten
* PostgreSQL and MySQL only; Hypersonic projects get a warning and no override
* **it cannot apply to a running portal.** Liferay caches fragment
  configuration in memory and no Gogo command can invalidate it, so the change
  is invisible until you `ldm restart`.

Route 2 exists to avoid all four.

## Example Usage

Create an `.ldm/fragment-overrides.json` file in the root of your project workspace. This file maps the Fragment `externalReferenceCode` to the specific configuration properties you want to update.

```json
{
    "AICA-SEARCH-BAR-FRAGMENT": {
        "microserviceUrl": "${LIFERAY_EXTERNAL_URL_CLIENT_EXTENSION_AI_COMMERCE_ACCELERATOR_MICROSERVICE}",
        "environment": "${LIFERAY_WORKSPACE_ENVIRONMENT}",
        "gatewayHost": "${LDM_BASE_URL}"
    }
}
```

When LDM imports this `.ldmp` package, it will dynamically calculate these values and update the fragment configuration in Liferay via the headless API.

## When the Headless API Refuses: the Database Fallback

On **published Site Initializer pages**, Liferay rejects `PUT` on page specifications with `UnsupportedOperationException` — an upstream limitation tracked in [#883](https://github.com/peterrichards-lr/liferay-docker-manager/issues/883) ([LPD-47524](https://liferay.atlassian.net/browse/LPD-47524)). On 2025.Q1 to 2026.Q3 the page-element `PUT` described above avoids this, using the feature flags LDM sets.

When the headless attempt patches nothing, LDM falls back to updating `fragmententrylink.editablevalues` directly in PostgreSQL/MySQL.

> [!IMPORTANT]
> **A database-fallback patch requires a restart to become visible.** Liferay holds fragment configuration in memory, so the updated rows are not served until the portal reloads them:
>
> ```bash
> ldm restart <project>
> ```
>
> LDM tells you when this applies. Note that whether the old value is still on screen depends on whether that page had already been rendered and cached, so an un-restarted patch can *appear* to have worked intermittently — always restart before concluding an override is broken.

Two further limitations of the fallback are worth knowing, since it is a regex rewrite rather than a JSON-aware edit:

* A setting whose **current value is empty** (`"key":""`) is not matched and stays unpatched — LDM reports `0 rows` for it.
* The `WHERE` clause matches on the key name alone, so a **generic key** (e.g. `url`) is rewritten in every fragment carrying that key across the whole instance. Prefer distinctive key names.

## Verified end to end

Until LDM-#1745 none of the above had been *demonstrated* — the unit suite
mocks both Docker and Liferay, and `verify_e2e_refactor.sh` carries no fragment
assertion at all. It is now measured on every `v*` tag by
[`.github/workflows/fragment-override.yml`](https://github.com/peterrichards-lr/liferay-docker-manager/blob/master/.github/workflows/fragment-override.yml),
which runs `scripts/fragment_override_harness.py` against a real licensed DXP
and asserts four observations in order:

1. the Site Initializer's `fragmententrylink.editablevalues` carries the
   fragment's **default** value
2. the **rendered page** carries the default value
3. after LDM applies the override, `editablevalues` carries the **new** value
4. after `ldm restart`, the **rendered page** carries the new value and no
   longer carries the default

(1) and (2) are there so that (3) and (4) cannot pass vacuously. The run fails
if any of them does not hold.

It is not in the verification scripts on purpose: fragment override is
platform-independent, so running it on macOS, Windows and Linux would cost
three Liferay boots for one bit of information, and it depends on a Liferay
boot and Site Initializer population — durations that suite does not own.

### Authoring a site initializer whose fragments can be overridden

Building the fixture surfaced four requirements that are easy to get wrong and
that fail **silently**. All four were measured on DXP 2026.q3.0. If an override
is not landing, check these before anything else:

* **The page content belongs in `layouts/<n>_<name>/page-definition.json`**, in
  the headless `PageElement` schema — `"type": "Root"` / `"type": "Fragment"`,
  capitalised, with the fragment addressed as `{"fragment": {"key": "..."}}`.
  An inline `pageDefinition` inside `page.json` is **not read**: the site, the
  fragment collection, the fragment entry and the layout are all created,
  `addOrUpdateLayoutsContent` reports `0 ms`, and `fragmententrylink` ends up
  with no row for the page. Nothing warns.
* **`fragment.json` must declare `"configurationPath": "configuration.json"`.**
  Without it `fragmententry.configuration` is empty, every `editablevalues` is
  written as `{}`, and the database fallback matches zero rows — the same
  symptom as a wrong fragment key.
* **Use `${(configuration.myField)!'unset'}`, never a bare
  `${configuration.myField}`.** The importer renders the fragment HTML once
  while computing default editable values, before `configuration` is bound, and
  a bare reference aborts the whole import with
  `FragmentEntryContentException: FreeMarker syntax is invalid`. The
  `[configuration.myField]` form seen in some samples survives the import but
  is never substituted — it reaches the browser as literal text.
* **Deploy a site-initializer client extension into a portal that is already
  up.** Present in `osgi/client-extensions/` at first boot, the extender fails
  with `NullPointerException: Cannot invoke "Layout.getGroupId()" because
  "layout" is null` from `PortalImpl.getCanonicalURL` — its bundle tracker
  opens before the built-in site initializers have created the Guest site's
  layouts. The bundle still logs `STARTED` and no site is created. The same
  artifact dropped into the running portal initialises in about 100 ms.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-14* | *Last Reviewed: 2026-12-14*
