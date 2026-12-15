# The dashboard on Helixona's AWS account

This folder runs the company overview inside Helixona's own AWS account:

- **One account for everything.** People sign in with the account they already have for the Helixona AI Assistant
  (ai.helixona.com): same e-mail, same password, same authenticator app. The sign-in screen has the Assistant's look.
- **Private.** Nothing is shown or downloadable without signing in, and only members of the `dashboard` group get in.
- **Refreshes itself.** Staff drop the eCW exports on an upload page; about two minutes later the figures are current.
- **Weekly e-mail from AWS.** The same weekly report, sent by a schedule every Sunday at 6:00 pm California time, for the week that ends that day.

Status: created in Helixona's account on 2 Dec 2026 at `dashboard.helixona.com`. See
[What has been tested](#what-has-been-tested) for what is and is not confirmed on the real account.

## How it works

```
 browser ──HTTPS──▶ firewall ▶ load balancer ▶ "site" function ───────────────▶ private bucket
                                                 │  sign-in screen                 ▲      │
                                                 │  checks the account with ──▶ the Assistant's directory of accounts
                                                 └─ open sessions (table)          │      │
 upload page ── file goes straight into the bucket's inbox ───────────────────────┘      │ a new file starts
                                                                                          ▼
 schedule: every day 5:00 am, Sundays 6:00 pm (California) ────────────▶ "pipeline" function
                                                                           runs scripts/build_data.py etc.
                                                                           writes data.js, the worklist,
                                                                           sends the weekly e-mail (SES)
```

The pipeline runs the same scripts in `scripts/` that have been run by hand until now, so the numbers are
produced the same way. A file is recognised by its columns, not by its name:

| Report | What it feeds |
|---|---|
| eCW 361.05 Financial Analysis at Claim Level – Detail | everything by claim: billed, collected, balance, unlocked, unbilled |
| eCW 31.01 Aging Summary Analysis Report | aging |
| eCW 13.07 Visit Counts | appointments, locked and unlocked notes, new-patient journey |
| eCW 13.07 Visit Counts, run for a date range and grouped by Appointment Date, Visit Status, Visit Type, Patient Name | visits attended per day with the note locked or still open, so a week or month shows every attended visit and not only the billed ones |
| eCW 36.22 Claim Level Denials | denials |
| Insurance-checks reconciliation (JSON) | checks received and not posted |

Bank statements (PDF) and QuickBooks exports are accepted and stored, but **not read automatically yet**;
the upload page says so when one arrives.

What is in the bucket:

| Folder | Contents | Patient information |
|---|---|---|
| `inbox/` | files just uploaded | yes |
| `current/`, `archive/` | the latest and all earlier accepted reports | yes |
| `private/worklist.xlsx` | the workbook with detail by patient, for signed-in users | yes |
| `site/` | the pages and `data.js` / `checks.js` | no, totals only |
| `site/public/` | the sign-in screen, its fonts and logo, and `version.json` (which commit is live and when it was deployed): the only folder served without signing in | no |
| `reports/` | the weekly e-mails that were sent | no, totals only |
| `pending/`, `rejected/` | files not processed (rejected ones are deleted after 30 days) | possibly |

## Signing in

The dashboard has its own sign-in screen, built to match the Assistant's (`aws/public/login.html`), and its own
server-side check (`aws/site/auth.py`, a port of the Assistant's `auth/password.ts` and `auth/session.ts`):

- e-mail and password go to the dashboard's server, which checks them with the Assistant's directory (Amazon
  Cognito, `helixona-prod-users`); then the authenticator code. First-time steps (replace the temporary password,
  set up the authenticator with a QR code) and "forgot your password" work here too;
- **having an account is not enough**: only members of the groups in `ALLOWED_GROUPS` (`dashboard` by default) get
  a session. Anyone else is told their account is correct but has no access to the company overview;
- **the Finance tab has its own group**: bank and QuickBooks figures are shown, and the QuickBooks file is sent, only to members of the groups in `FINANCE_GROUPS` (`finance` by default). Everyone else who may open the dashboard sees the other tabs
- **the authenticator code is asked once per browser, not every time.** After one complete sign-in the dashboard
  remembers that browser and lets it in by itself: no code and no password. Each use renews it. It is forgotten
  after a year without opening the dashboard (`TRUST_DEVICE_DAYS`, 365 by default), when the person presses "Sign out", and as
  soon as the account is disabled or taken out of the group. `TRUST_DEVICE_DAYS=0` switches this off and asks for
  the code at every sign-in. This is the dashboard's own behaviour: the Assistant is a separate application and
  keeps asking for the code at every sign-in. Note what it means: anyone who can use a remembered browser on an
  unlocked computer can open the dashboard, so it belongs on people's own computers, with "Sign out" on shared ones;
- a session ends after two hours without activity and after twelve hours at the latest (`SESSION_IDLE_SECONDS`,
  `SESSION_SECONDS`); on a remembered browser the next visit simply opens a new one. "Sign out" really ends it;
- every ten minutes an open session is checked against the directory: disabling the account in the Assistant, or
  removing it from the group, closes the dashboard within ten minutes;
- sign-ins, failed attempts, downloads of the worklist and uploads are written to the function's log
  (`/aws/lambda/helixona-dashboard-site`), without passwords or codes.

It is the same account, not a shared session: being signed in to the Assistant does not sign you in here.

Give people access:

```bash
bash aws/add_user.sh person@helixona.com another@helixona.com
```

This adds each person to the group. Someone who has no account yet gets one first in the Assistant
(ai.helixona.com → Administration → Users). `bash aws/add_user.sh --list` shows who has access and
`bash aws/add_user.sh --remove person@helixona.com` takes it away without touching the rest of their account.

## Before deploying

1. **AWS agreement for health data.** The uploaded exports contain patient names. Before any real export is
   uploaded, Helixona must have accepted the AWS Business Associate Addendum for this account
   (AWS Artifact → Agreements). Every service used here is on AWS's HIPAA-eligible list, but that only
   counts once the agreement is in place. This is a decision for Helixona's compliance owner, not a technical step.
2. **An address**, for example `dashboard.helixona.com`, and someone who can add two DNS records for it.
3. **The SES sender** already used for the weekly e-mail, in the same account.
4. **The Assistant's directory in the same AWS account** (it is: `helixona-prod-users`, us-east-1).

## Deploying and updating

**Once, by an administrator of the AWS account**, from [AWS CloudShell](https://console.aws.amazon.com/cloudshell):

```bash
git clone https://github.com/crpozo/helixona-billing-dashboard.git
```

```bash
cd helixona-billing-dashboard && cp aws/config.example.env aws/config.env
```

Fill in `aws/config.env` (at least the address and the sender; each setting is explained in the file), then:

```bash
cd ~/helixona-billing-dashboard && git pull && bash aws/admin_setup.sh
```

`admin_setup.sh` shows which AWS account it is signed in to and asks before changing anything. It registers the
dashboard with the Assistant's directory of accounts (one more application and the `dashboard` group; nothing about
the Assistant is changed), stores that registration's secret where only the dashboard can read it, offers to switch
on automatic deployment, and deploys. The very first deployment requests the certificate and prints one DNS record
to add; it stops there until the record exists. Each deployment publishes the repository's `data.js` and `checks.js` (the eCW figures, built from the reports and committed, aggregated only); `finance.js` and `inquiries.js` are filled inside AWS and are never overwritten.

Run it again when the sign-in settings change **or when a new version adds permissions** (it says so in the notes
of that version): it brings the cap on the dashboard's roles up to date and deploys. Everything else is applied by
`bash aws/deploy.sh`, by hand or automatically.

### Automatic deployment

With it switched on, every change pushed to the repository's `main` branch is tested and then applied by GitHub
(`.github/workflows/deploy-aws.yml`); nobody types commands. `admin_setup.sh` asks whether to switch it on and, if
so, prints one value to paste into GitHub once (the repository variable `AWS_DEPLOY_ROLE_ARN`).

Which version is live can be read without signing in: `https://<your domain>/public/version.json` shows the
commit that was deployed and when. It holds nothing else.

What it is allowed to do is written in `aws/ci-role.yaml`:

- only runs of this repository's `main` branch can use it; forks and pull requests cannot, and no key or password
  is stored anywhere (GitHub proves where the run comes from each time). The repository is recognised by its name
  together with GitHub's permanent numbers for it and for its owner, which is how GitHub identifies runs of
  repositories created after July 15, 2026; `admin_setup.sh` looks the numbers up. If AWS ever refuses a run, the
  run's log shows the name it presented, to compare with the role's trust rule;
- it can change the dashboard's own resources, in the dashboard's region only;
- in the Assistant's directory it can only look up ids: it cannot touch accounts, groups or registrations, and it
  cannot read any secret;
- the roles of the dashboard are capped by a fixed policy, so a deployment can never give the dashboard more access
  than it has today;
- it cannot change itself or that cap.

Worth knowing before switching it on: whoever can push to `main` can change what the dashboard does, including the
code that reads the uploaded reports, so the GitHub account needs two-step sign-in and the list of people who can
push should stay short. The repository is public, so are the logs of each run; addresses and the account number are
masked in them. `aws cloudformation delete-stack --stack-name helixona-dashboard-ci` switches it off.

## Connections: QuickBooks and the tracker in SharePoint

The dashboard can read two outside sources by itself every morning (and on demand), from Helixona's own AWS account:

| Connection | What it reads | Where it shows |
|---|---|---|
| QuickBooks Online | Profit and Loss (cash, by month), Balance Sheet, Accounts receivable aging summary | Finance tab |
| Microsoft 365 | the admissions tracker workbook in SharePoint / OneDrive | Marketing / Inquiries tab |

Both are read-only. Customer names (QuickBooks) and patient names (tracker) are never copied into the dashboard's
data files; only totals and counts are. How it works is described at the top of `aws/shared/connections.py`.

Each connection needs three things, once:

**1. Register the dashboard with the service** (whoever administers it; about ten minutes each).

*QuickBooks*, at [developer.intuit.com](https://developer.intuit.com), signed in with an Intuit account that has
access to Helixona's QuickBooks:

1. Create an app for **QuickBooks Online (Accounting)**, for example "Helixona Dashboard".
2. Open its **Production** keys. Intuit first asks a short questionnaire about the app (it is an internal tool for
   one company; launch and disconnect address: `https://dashboard.helixona.com/connections`).
3. Add this redirect URI: `https://dashboard.helixona.com/connect/quickbooks/callback`
4. Keep the **Client ID** and **Client secret** (Production) for step 2 below.

*Microsoft 365*, at [entra.microsoft.com](https://entra.microsoft.com) → App registrations → New registration:

1. Name "Helixona Dashboard", accounts in this organisation only, redirect URI of type **Web**:
   `https://dashboard.helixona.com/connect/microsoft/callback`
2. On the app's overview, keep the **Application (client) ID** and the **Directory (tenant) ID**.
3. Certificates & secrets → New client secret → keep its **Value** (it is shown once).
4. API permissions → Microsoft Graph → Delegated → add **Files.Read.All** and **offline_access**. If the tenant
   requires it, an administrator presses "Grant admin consent". (Delegated means the dashboard can read what the
   person who connects can already open, nothing more.)

**2. Store those values in AWS** (an administrator of the AWS account, in CloudShell). What is typed for a secret is
not shown and is not written anywhere else:

```bash
cd ~/helixona-billing-dashboard && git pull && bash aws/connect_setup.sh
```

**3. Press Connect** on `https://dashboard.helixona.com/connections` (there is a link at the bottom of the dashboard):
"Connect QuickBooks" and sign in on Intuit's page choosing Helixona's company; paste the link to the tracker
workbook, save it, then "Connect Microsoft 365" and sign in with an account that can open that workbook.
"Read them now" brings the data straight away; after that it is read every morning at 5:00 (California).

If a permission is revoked or expires, the page says "Needs attention" and the tab keeps its last figures until
someone presses Connect again. "Disconnect" removes the permission from AWS at once.

Not confirmed against the real services yet: the code follows Intuit's and Microsoft's published sign-in and
reports interfaces and is tested against stand-ins, but the first real connection is the real test.

## The eCW reports, downloaded every night

Every night at 12:00 am California time the dashboard downloads its five eCW reports by itself from the practice's
eBO (eCW's report portal): claims (361.05), aging (31.01), denials (36.22) and the visit counts (13.07, all dates and
by appointment date). Each report is left in the bucket's `inbox/` and read like a file a person uploaded, so the
Upload page shows when each one arrived. Uploading a report by hand still works.

An administrator stores the eCW user once, in CloudShell (the password is typed there, never in a chat or a file):

    cd ~/helixona-billing-dashboard && git pull && bash aws/ecw_setup.sh

- Use a user created for this, with access to the reports only: every download is recorded in eCW under its name.
  When its password changes, run the script again. `bash aws/ecw_setup.sh remove` stops the downloads.
- eBO is asked through its report service with the same answers a person gives on each report's prompt page
  (`aws/pipeline/ecw.py`). If eCW changes a report's prompts, that report is refused; the alert address gets an
  e-mail, and the dashboard keeps the last good data.
- Nothing is published from a report that comes back empty.
- The worklist's visit sheets need one row per visit (Encounter ID), which only the Excel export of 13.07 carries:
  they follow the last 13.07 file uploaded by hand. The rest of the worklist follows the nightly claims.
- A deployment publishes the repository's `data.js` only when it is newer than the one in the bucket.

### Switching the weekly e-mail over

The Sunday evening schedule is created **switched off**, so that nobody receives the report twice while the old job
still runs. To switch over:

1. Upload the current exports on the upload page and check the dashboard.
2. Try the e-mail without sending it (it only reports who would receive it):

   ```bash
   aws lambda invoke --function-name helixona-dashboard-pipeline --cli-binary-format raw-in-base64-out --payload '{"mode":"weekly","dryRun":true}' /dev/stdout
   ```

3. Switch the old Monday job off.
4. Set `WEEKLY_EMAIL=enabled` in `aws/config.env` and run `bash aws/deploy.sh`.

The job records each week it has sent, so a second run for the same week does nothing.

## Day to day

- **Refreshing the data:** open `/upload`, drop the exports. The page shows which file each section is using,
  who uploaded it and when, and says in plain words if a file was not recognised or could not be read. A bad
  file never changes the dashboard.
- **Worklist:** the "Worklist" button in the dashboard header downloads the workbook with patient detail.
- **If a refresh fails:** the address in `ALERT_TO` gets a short e-mail (no file contents); the detail is in
  CloudWatch Logs under `/aws/lambda/helixona-dashboard-pipeline`. The dashboard keeps the last good data.

## Cost

Roughly 35 USD a month: the load balancer and its two public addresses (about 25), the firewall (about 8), and
cents for the functions, storage, session table, the stored secret and e-mail at this volume.

## Security choices, in short

- The function is the only thing that can read the bucket, and it serves nothing but the sign-in screen without a
  valid session. The session cookie is a random id signed by the server; it is not readable by page scripts and the
  table stores only its hash.
- Sign-in requests must come from the site's own page, are limited per address (in the function and again in the
  firewall), and answer the same for a wrong password and an unknown account.
- The bucket blocks all public access, encrypts everything, refuses unencrypted connections and keeps earlier
  versions for 90 days. Deleting the stack does **not** delete the bucket.
- Uploads go from the browser straight into the bucket through a one-time form that only accepts one file,
  up to 60 MB, into the inbox.
- E-mails (the weekly report and failure alerts) contain totals only, never patient detail.
- `ALLOWED_CIDR` can limit the site to the office's network address.

## What has been tested

On a laptop, against a simulated AWS (moto) and a stand-in for the directory of accounts, with made-up reports:

```bash
python3 -m pip install "moto[server]" openpyxl boto3
```

```bash
python3 -m unittest discover -s aws/tests -v
```

- nobody gets a page, a file or the worklist without a session; forged, altered or expired cookies are refused;
- sign-in: password then code, wrong password, unknown account, an account outside the group, first-time
  password and authenticator setup, forgot password, too many attempts, nothing secret in the log or the table;
- the remembered browser: the code is asked once and not again there, it survives a session that runs out, it is
  forgotten on sign-out, after thirty days without use and when access is taken away, it cannot be forged, and it
  only ever sends the browser back to a page of this site;
- sessions: inactivity, the limit of a working day, sign-out, and closing when the account is disabled, deleted or
  removed from the group, or when the directory cannot be asked;
- the pipeline: each of the four reports, a claim counted once even when the export has several rows for it,
  a broken file next to a good one, an unknown file, one run at a time, the weekly e-mail sent exactly once;
- in a real browser (`python3 aws/tests/local_demo.py`): every step of the sign-in screen, the dashboard, upload,
  refresh, worklist download, automatic sign-out after inactivity;
- the real 29 Nov 2026 exports, run privately through the pipeline, reproduce the published `data.js`
  cell for cell;
- every call to the directory is checked against AWS's own definition of the service; `template.yaml` and
  `ci-role.yaml` pass `cfn-lint`; `admin_setup.sh`, `deploy.sh` and `add_user.sh` were rehearsed against the simulator.

On the real account, checked from outside: the address, certificate and load balancer answer, and nothing is served
without signing in.

Not yet confirmed on the real account: a complete sign-in against the real directory (the stand-in follows the
Assistant's working code, but it is a stand-in), the firewall and session table as created by the template, real
SES sending from the function's role, and automatic deployment (its permissions are written to be just enough, so
the first runs may show one that is missing). Expect to fix small things when these first run for real.

## Not in this stage

- Reading bank statements automatically.
- The insurance-checks feed: its server currently asks for a PIN. Once it can be read by the pipeline
  (`CHECKS_FEED_URL`), the daily run picks it up. Until then, upload its JSON export on the upload page.
- Pulling the reports out of eCW automatically.
- A single shared session with the Assistant (signing in once for both).
