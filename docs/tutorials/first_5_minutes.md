# The First 5 Minutes: Getting Started with LDM

> [!NOTE]
> This tutorial takes you from a working LDM install to a running Liferay DXP, then shows the handful of commands you will use every day: logs, snapshots, linking a workspace, and stopping.
>
> **It assumes LDM and Docker are already installed and working.** If you still need to install them, or something is broken, start with [Installation & Setup](quick_start.md) instead.

---

## ⏱️ Step 1: Check your machine

Work from a folder of its own. LDM creates each project as a subfolder of the folder you run it from, and warns if that is your home directory.

```bash
mkdir -p ~/ldm && cd ~/ldm
ldm doctor
```

On Windows PowerShell, make the folder with `New-Item -ItemType Directory -Force "$HOME\ldm"; Set-Location "$HOME\ldm"`.

`ldm doctor` checks Docker, memory and the host, and tells you what to fix before a boot fails on it.

---

## 🚀 Step 2: Start your first Liferay

```bash
ldm run my-first-project -y
```

`-y` accepts every default, so nothing stops to ask:

- the latest LTS release of Liferay DXP
- a PostgreSQL database for the project
- a pre-warmed database seed, which spares Liferay creating its database from scratch on the first boot

Leave out `-y` and LDM asks for each of these instead. To pick the version yourself, pass a tag: `ldm run my-first-project -t 2026.q1.7-lts`.

When Liferay is ready, LDM prints where to find it:

<!-- ldm-check: skip -- program output, not a command -->
```text
✅  Liferay is ready  (1m 12s awaiting readiness)

  🌐  http://localhost:8080
  📁  /Users/you/ldm/my-first-project

  Next:  ldm logs my-first-project  View live logs
         ldm snapshot my-first-project  Take a backup

  👤  [ADMIN] test@liferay.com / [ •••••••• ]
```

Open the URL and sign in as `test@liferay.com`. The password is masked; this shows it:

```bash
ldm info my-first-project --credentials
```

---

## 📜 Step 3: Watch the logs

```bash
ldm logs -f my-first-project
```

`-f` follows the log as Liferay writes it. Press `Ctrl+C` to stop watching; the containers keep running.

---

## 💾 Step 4: Take a snapshot, and go back to it

A snapshot saves the project's database and volumes, so you can experiment and then return to a known state.

```bash
ldm snapshot my-first-project --name "fresh-install"
```

Later, list the snapshots and restore one:

```bash
ldm restore my-first-project --list
ldm restore my-first-project --name "fresh-install"
```

[Data Management & Snapshots](../how-to/data_management.md) covers retention, pruning and seeds.

---

## 🔗 Step 5: Link a Liferay Workspace

If you build modules or client extensions in a Liferay Workspace, link it to a project. LDM watches the workspace, and deploys what you build into the running container.

```bash
ldm link ./my-workspace my-first-project
```

[Liferay Workspace Local Dev](workspace_development.md) walks through this in full, including cloning a workspace with `ldm clone`.

---

## ⏹️ Step 6: Stop, and find your projects again

```bash
ldm stop my-first-project
```

Stopping keeps the database and volumes; `ldm run my-first-project` starts it again on them.

To list every project LDM manages on this machine, and whether it is running:

```bash
ldm list
```

---

## 🧭 Where next

- `ldm guide` is an interactive tour built into the CLI. Its topics are the quickstart workflow, LDM's conventions and defaults, customising defaults (databases and ports), data management and snapshots, compute and sharing, and Liferay Cloud deployment.
- `ldm dashboard` starts a local web dashboard for your projects.
- [Fresh Vanilla Start](../how-to/vanilla_start.md) boots with no seed, for a truly pristine database.
- [LDM Conventions & Features](../explanation/conventions.md) explains the defaults this tutorial accepted.

<!-- markdownlint-disable MD049 -->
---
*Last Updated: 2026-12-09* | *Last Reviewed: 2026-12-09*
