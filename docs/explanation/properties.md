# LDM Properties Cascade & Override Hierarchy

This document outlines the **5-Layer Properties Cascade** and CSS-style `# !important` override mechanism ![Added in v2.11.43](https://img.shields.io/badge/Added%20in-v2.11.43-blue) used by Liferay Docker Manager (LDM) to manage `portal-ext.properties` files.

---

## 1. Precedence Levels (Lowest to Highest)

When LDM synchronizes or rebuilds project properties, it merges settings from five distinct layers. A higher-precedence layer will override values defined in lower-precedence layers.

| Layer | Source | Location | Purpose |
| :---: | :--- | :--- | :--- |
| **1** | **Pre-warmed Seed** | Built-in resource baseline | Baseline properties for standard Liferay Docker configuration. |
| **2** | **`.ldmp` package overrides** | `[project]/.liferay-docker/ldmp-portal-ext.properties` | Properties imported from a snapshot or snapshot package restore. |
| **3** | **Global User Common** | `~/.ldm/common/portal-ext.properties` (`~` is `LDM_HOME` when set) | Machine-wide developer overrides. |
| **4** | **Local Workspace Common** | `[workspace]/common/portal-ext.properties`, or `$LDM_COMMON_DIR/portal-ext.properties` | Project-group/workspace developer defaults shared across projects. |
| **5** | **Project Customizations** | `[project]/files/portal-ext.properties` | Manual project-level settings (retains user edits). |

Which `common/` folders LDM reads is described in [Sharing Configuration Across Projects](../reference/configuration.md#which-common-folders-are-used). LDM assigns a folder's `portal-ext.properties` to a layer **by which folder it is**, not by what its path contains: layer 3 is `~/.ldm/common/` (under `LDM_HOME` when that is set) and nothing else; every other folder -- a workspace `common/`, or the folder named by `LDM_COMMON_DIR` -- is layer 4, wherever it lives. A workspace under `/home/` on Linux, or a folder named `global`, is still layer 4. If two folders ever land in the same layer, LDM prints a warning naming both and uses the second.

```mermaid
graph TD
    L1[1. Pre-warmed Seed]
    L2[2. .ldmp package overrides]
    L3[3. Global User Common]
    L4[4. Local Workspace Common]
    L5[5. Project Customizations]

    L1 -->|Lower Precedence| L2
    L2 -->|Overridden By| L3
    L3 -->|Overridden By| L4
    L4 -->|Overridden By| L5
    
    L5 --> Merge((Final Merged<br>Properties))

    Important[# !important Bypass] -.->|Overrides any non-important<br>value in higher layers| Merge
```

---

## 2. Precedence Overrides with `# !important`

To allow low-precedence layers to lock down or enforce values (e.g. global user/workspace rules that projects should not override), LDM supports CSS-style `!important` markers.

### How it works

1. A property can be annotated as `!important` in any properties layer.

2. An important property will override normal (non-important) definitions from **any** layer, regardless of precedence.

3. If multiple layers mark the same property as `!important`, the conflict is resolved by the highest layer in the 5-layer precedence hierarchy.

### Syntax and Formatting

To ensure total compatibility with standard properties files, the `!important` rule must be written inside a comment so standard properties parsers (e.g. Liferay's portal properties loader) do not throw syntax errors.

#### A. Preceding Line Comment (Recommended)

Add `# !important` on the line immediately preceding the property:

```properties
# !important
default.admin.password=test
```

#### B. Inline Comment

Add `# !important` as an inline comment at the end of the property definition line:

```properties
default.admin.password=test # !important
```

---

## 3. CLI Management Commands

LDM exposes CLI commands under the `config` namespace to manage the properties hierarchy:

```mermaid
flowchart TD
    Start((Command Run)) --> Check{Command Type?}

    Check -- "rebuild-properties" --> Keep[Load existing Project Customizations]
    Check -- "reset-properties" --> Wipe[Wipe Project Customizations]

    Keep --> Merge
    Wipe --> Merge

    Merge[Read all active baseline layers<br>Seed + LDMP + Global + Local] --> Resolve{Resolve Conflicts}

    Resolve -- "Same Key" --> Precedence[Apply Precedence Rules]
    Resolve -- "# !important" --> Override[Apply !important override]

    Precedence --> Write
    Override --> Write

    Write[Write final merged properties<br>to project's files/portal-ext.properties] --> Done((End))
```

### Rebuild Properties ![Added in v2.11.43](https://img.shields.io/badge/Added%20in-v2.11.43-blue)

```bash
ldm config rebuild-properties [project] [--dry-run]
```

Reconstructs and synchronizes properties from all active layers, while fully preserving manual edits in your Project Customizations layer.

### Reset Properties ![Added in v2.11.43](https://img.shields.io/badge/Added%20in-v2.11.43-blue)

```bash
ldm config reset-properties [project] [--dry-run]
```

Wipes out all Project-level customizations and rebuilds properties cleanly from the remaining baseline layers (Seed + LDMP + Global Common + Local Common).

### Revert Properties ![Added in v2.11.43](https://img.shields.io/badge/Added%20in-v2.11.43-blue)

```bash
ldm config revert-properties [project]
```

Restores the project's `portal-ext.properties` using the backup saved at creation/import time (`original-portal-ext.properties`).

---

## 4. Visual Diagnostics Inspector ![Added in v2.11.43](https://img.shields.io/badge/Added%20in-v2.11.43-blue)

The Visual Diagnostics Web Dashboard (`ldm dashboard`) includes a **Properties Inspector** drawer. For every property in the project's config, it displays:

- **Active Value**: The final merged value.
- **Winning Origin**: The layer name that supplied the active value, color-coded for quick visual scan.
- **Cascade History**: Every layer that defined the property, the values they specified, and whether they marked it `!important`.

### Color-Coding Key

- **Seed**: Slate
- **LDMP**: Purple
- **Global Common**: Orange
- **Local Common**: Cyan
- **Project Customization**: Emerald
- **System/Runtime Injection**: Indigo (e.g., fast-login, feature flags, captcha config)

---

## 5. The User Section

![Added in v2.28.1](https://img.shields.io/badge/Added%20in-v2.28.1-blue)

The bottom of a project's `files/portal-ext.properties` can be kept for the developer. LDM never edits it. The section starts at a marker line and runs to the end of the file. Either of these lines starts it:

```properties
# >>> ldm: user section (LDM does not edit below this line) <<<
# >>> synced from Liferay Workspace configs/ (do not edit below this line) <<<
```

The second is the Liferay Workspace accelerators' own marker. Their `setup/sync-configs.sh` keeps everything above it and replaces everything below it with the developer's `configs/local/portal-ext.properties`, so those projects need no change. Each line must match exactly, apart from leading and trailing spaces.

When a file has one of these markers, every write LDM makes -- `ldm run`, `ldm restart --apply`, the cascade above, the dashboard -- follows four rules (LDM-#2730):

1. **Below the marker, nothing changes.** No line is rewritten, reordered or reformatted, and no key is added or removed.
2. **A key the user section sets is never written anywhere.** Not below the marker, and not above it: Liferay reads a repeated key as a list, so a second copy would change the value. If LDM wrote the key above the marker earlier, that copy is removed, so each key appears once. The user section's value stands.
3. **New keys go above the marker**, never below it.
4. **A clash with SSL or sharing is reported.** If the user section sets `web.server.host`, `web.server.protocol` or `web.server.https.port` to something other than what `--ssl`, `ldm share` or a custom domain needs, LDM prints a warning naming the key and both values. It still keeps the user section's value, so the portal may serve the wrong host through the proxy or tunnel until you change or remove the key there.

A file with neither marker behaves as before: LDM rewrites the keys it sets wherever they are, and appends new ones at the end.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-18* | *Last Reviewed: 2026-12-18*
