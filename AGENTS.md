# Deploying this project with DeployOn

For the coding agent. Read all of it first, then follow the steps in order.
**When a step fails: STOP, show the user the exact error, and wait.** Do not fix code.
The DeployOn skill always wins over this file. Every preview and confirmation it
requires still needs the user's answer.

## What this is

One container application. Hosting type: **container**, never static. The root
`Dockerfile` contains everything: database, cache, router, portal, bot and APIs.
`deploy/allinone.py` starts them. It listens on port **8080** only,
because DeployOn calls 8080. Never change the port.

Storage, so you can report it correctly: the app does **not** use SQLite. It runs
PostgreSQL inside the container and keeps its files on the persistent volume that the
SQLite database type provides at `/var/lib/deployon/data`. One replica, no backup.
Tell the user this in the storage preview and get their explicit yes.

## Never do these

1. Never edit, create or delete a file in this project.
2. Never change the Dockerfile, the base image, a dependency or a lock file. Never run
   `npm install`, `npm audit fix` or `pip install` here.
3. Never skip, weaken or evade a scan.
4. Never ask for, accept, print or store a secret value. Never create `.env`.
5. Never split the app, and never add a database or a cache. They are already inside.
6. Never run more than one replica.
7. Never build or run the image on the Mac. Never run any script of this project.
8. Never use "Prepare for the demo" and never turn on `features.demo_prepare_enabled`.
   It overwrites real SharePoint files.
9. Never send messages to the bot.
10. Never request `BOT_ENABLED` or `SEED_PILOT_DATA` unless the user asks for it. Request
    `ALLOW_NO_VOLUME` and `DATA_DIR` only in a trial (Step 3).
11. Never remove an app or its storage unless the user asks for exactly that.
12. Never say "done" before every check in Step 6 passed.

## Step 1. Check the folder

    pwd
    test -f deploy/allinone.py && test -f deploy/roles.yaml && test ! -e .env && echo OK
    git status --short --ignored

The folder is a clone of the repository `se-agentic-engine-a`; the name of the folder
itself does not matter. The second command prints `OK`. The third prints nothing, or only
`.DS_Store` lines. Otherwise STOP: check-in sends this folder, so it must hold nothing but
the clone.

## Step 2. Register

Name: `SE Agentic Engine A`. Slug: exactly `se-agentic-engine-a`. Hosting: `container`.
List the user's apps first. If the slug exists, STOP and ask. If another SE Engine app
is running, STOP and ask. Keep the app **private**.

## Step 3. Check in, then choose storage or trial

Check in this folder with container hosting. If it reports possible credentials, STOP
and show the files and lines. Do not edit them.

Then read the SQLite settings of the app. This changes nothing.

- **It returns a storage size and a storage class:** normal deployment.
- **It is refused or not supported:** show the user the exact answer and ask: "Storage
  is not available. Do a trial without storage? Every restart erases all data." Only
  after a yes, it is a **trial**.

## Step 4. Secrets

Request each name below, one at a time, and show the user the full link. A link works
once and for 10 minutes. Wait until its status is `set`. The user types the value in
the browser.

| Name | What the user enters |
|---|---|
| `ADMIN_PASSWORD` | The portal password, 12 characters or more. The user name is `admin` |
| `OKTA_CLIENT_ID` | CIRCUIT |
| `OKTA_CLIENT_SECRET` | CIRCUIT |
| `CIRCUIT_APPKEY` | CIRCUIT |
| `GRAPH_TENANT_ID` | SharePoint |
| `GRAPH_CLIENT_ID` | SharePoint |
| `GRAPH_CLIENT_SECRET` | SharePoint |
| `SHAREPOINT_SITE_ID` | SharePoint |
| `SHAREPOINT_SITE_URL` | SharePoint, the site address |
| `SHAREPOINT_FILE_IDS` | SharePoint, one line of JSON |

**Trial only**, as the last one: `ALLOW_NO_VOLUME`. The user enters `true`.

Do not request database, cache or session secrets. The container creates them.
Request `PUBLIC_URL` only if the URL is not
`https://deployon.cisco.com/app/se-agentic-engine-a`.

## Step 5. Deploy

Show the deploy preview: app, slug, namespace, URL, and who gets access (the owner only,
unless the user says otherwise). Get the user's yes.

- **Normal:** also show the storage preview with the storage note above, and get a yes.
  Deploy with `--database-type sqlite` and those exact settings.
- **Trial:** say once more that every restart, every new release and every changed secret
  erases all data. Deploy WITHOUT any database option.

If the build or a scan fails: STOP and show the output.

## Step 6. Check

1. DeployOn reports route, TLS, SSO and health as complete.
2. The user opens `https://deployon.cisco.com/app/se-agentic-engine-a/readyz` and sees
   status ok. DeployOn's "healthy" only means that the container runs; this page is the
   proof that the app works. The first start can take five minutes. Wait and try again.
   Do not deploy again because of it.
3. The user opens `.../app/se-agentic-engine-a/portal/`, sees a styled login page, and
   can sign in as `admin`.

Report all three, including anything that failed.

## Later, only when the user asks

- **Turn the bot on.** First ask: "Is every other copy that uses this Webex bot
  stopped?" Only after a yes, request the secrets `WEBEX_BOT_TOKEN`, `WEBEX_BOT_ID`,
  `WEBEX_BOT_EMAIL` and, last, `BOT_ENABLED`. The user enters `true` for `BOT_ENABLED`.
  The app restarts itself.
- **Turn the bot off.** Request `BOT_ENABLED` again. The user enters `false`.
- **Knowledge search (RAGaaS).** Request `RAGAAS_INGEST_API_KEY`,
  `RAGAAS_INGEST_CLIENT_ID`, `RAGAAS_INGEST_CLIENT_SECRET`, `RAGAAS_SEARCH_API_KEY`,
  `RAGAAS_SEARCH_CLIENT_ID` and `RAGAAS_SEARCH_CLIENT_SECRET`.
- **Add the pilot data.** Request `SEED_PILOT_DATA`. The user enters `true`.
- **New version.** Check in and deploy the SAME app again, with the same storage.
- **From trial to real storage.** Read the SQLite settings. When they are available, do
  Step 5 "Normal" for the SAME app. Then confirm and remove the secret `ALLOW_NO_VOLUME`
  (and `DATA_DIR` if it was set).

## If it does not work

| Log or symptom | What to do |
|---|---|
| `PREFLIGHT FAILED` | Tell the user the names it lists |
| `no volume is mounted` | STOP, show the log. In a trial: `ALLOW_NO_VOLUME` is missing |
| `not writable` in a trial | Request the secret `DATA_DIR`. The user enters `/tmp/data` |
| `not writable`, not in a trial | STOP, show the log |
| `another copy is running on this volume` | STOP, tell the user two replicas are running |
| `SHAREPOINT_FILE_IDS has no entry for` | Tell the user the file names it lists |
| `sqlite_provision_failed` or `SQLite deployment timed out` | STOP. Read the SQLite status and the app status, list the secret names, show all three unchanged. Do not guess the cause and do not deploy again |
| `the database belongs to user id` | STOP, show the log. The data is intact |
| `secrets.env is missing or damaged` | STOP, show the log. The data is intact. Never remove the app or its storage |
| `Liveness probe failed` or `Readiness probe failed` | STOP, show the whole line: the address, the port and the reason |
| `the memory limit is` | Tell the user the number. Ask DeployOn for 2 GiB. Do not deploy again before that |
| `OOMKilled` | Tell the user the memory limit is too low. Ask DeployOn for 2 GiB |
| `no healthy upstream` in the browser | STOP. Show the app status and the SQLite status unchanged. Do not guess the cause and do not deploy again |
| `... stopped with code ...` | STOP, show the 50 log lines before it |
| Page without styling, or 404 | The slug does not match. STOP and ask |
| Anything else | STOP, show the log |
