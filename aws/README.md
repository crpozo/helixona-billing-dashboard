# The dashboard on Helixona's AWS account

This folder puts the company overview inside Helixona's own AWS account instead of a public page and a
scheduled assistant session:

- **Private, with one account for everything.** The dashboard is only shown after signing in, and people sign in
  with the account they already have for the Helixona AI Assistant (ai.helixona.com): same e-mail, same password,
  same authenticator app. Nothing in storage is public.
- **Refreshes itself.** Staff drop the eCW exports on an upload page; about two minutes later the figures are current.
- **Monday e-mail from AWS.** The same weekly report, sent by a schedule in California time.

Status: the code is complete and tested on a laptop against a simulated AWS (see [What has been tested](#what-has-been-tested)).
**It has not been deployed yet.** Deploying needs someone with administrator access to the AWS account.

## How it works

```
 staff browser ──HTTPS──▶ load balancer ──sign-in (Cognito)──▶ "site" function ──▶ private bucket
                                                                                     ▲      │
 upload page ── file goes straight into the bucket's inbox ──────────────────────────┘      │ a new file starts
                                                                                            ▼
 schedule: every day 5:00 am, Mondays 7:40 am (California) ──────────────▶ "pipeline" function
                                                                             runs scripts/build_data.py etc.
                                                                             writes data.js, the worklist,
                                                                             sends the Monday e-mail (SES)
```

The pipeline runs the same scripts in `scripts/` that have been run by hand until now, so the numbers are
produced the same way. A file is recognised by its columns, not by its name:

| Report | What it feeds |
|---|---|
| eCW 361.05 Financial Analysis at Claim Level – Detail | everything by claim: billed, collected, balance, unlocked, unbilled |
| eCW 31.01 Aging Summary Analysis Report | aging |
| eCW 13.07 Visit Counts | appointments, locked and unlocked notes, new-patient journey |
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
| `reports/` | the weekly e-mails that were sent | no, totals only |
| `pending/`, `rejected/` | files not processed (rejected ones are deleted after 30 days) | possibly |

## Before deploying

1. **AWS agreement for health data.** The uploaded exports contain patient names. Before any real export is
   uploaded, Helixona must have accepted the AWS Business Associate Addendum for this account
   (AWS Artifact → Agreements). Every service used here is on AWS's HIPAA-eligible list, but that only
   counts once the agreement is in place. This is a decision for Helixona's compliance owner, not a technical step.
2. **An address**, for example `dashboard.helixona.com`, and someone who can add two DNS records for it.
3. **The SES sender** already used for the Monday e-mail, in the same account.
4. **Who gets access.** A list of e-mail addresses of people who have a Helixona AI Assistant account. Having an
   account is not enough to open the dashboard: each person is added to the `dashboard` group (see below).

## Deploying

From [AWS CloudShell](https://console.aws.amazon.com/cloudshell) in the account, region us-west-2:

```bash
git clone https://github.com/crpozo/helixona-billing-dashboard.git
```

```bash
cd helixona-billing-dashboard && cp aws/config.example.env aws/config.env
```

Fill in `aws/config.env` (at least the address and the sender; each setting is explained in the file), then:

```bash
bash aws/deploy.sh
```

The script first shows which AWS account it is signed in to and asks before creating anything. It can also be run
from your own computer if the AWS command line tool there is signed in to Helixona's account with administrator
rights. The first run requests the certificate and prints one DNS record to add; it stops there. A few minutes after
the record exists, run the same command again. That run creates everything (about five minutes) and ends by
printing the second DNS record (the address → the load balancer) and the next steps.

Give people access:

```bash
bash aws/add_user.sh person@helixona.com another@helixona.com
```

This adds each person to the group that may open the dashboard. They sign in with their Helixona AI Assistant
account; nothing new to remember. Someone who has no account yet gets one first in the Assistant
(ai.helixona.com → Administration → Users). `bash aws/add_user.sh --list` shows who has access and
`bash aws/add_user.sh --remove person@helixona.com` takes it away without touching the rest of their account.
Anyone else who signs in sees a page saying their account has no access to the company overview.

The last step of `deploy.sh` gives the dashboard's sign-in page Helixona's logo and colours
(`aws/login-classic.css`, or `aws/login-style.json` where the directory uses the newer pages). Only the
dashboard's own sign-in page is styled; the Assistant's is not touched. If that step fails, the sign-in page keeps
the plain AWS look and still works.

Running `deploy.sh` again later is how updates are applied. It never overwrites the figures already in the
bucket.

### Switching the Monday e-mail over

The Monday schedule is created **switched off**, so that nobody receives the report twice while the old job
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
- **Taking access away:** `bash aws/add_user.sh --remove person@helixona.com`. Disabling the person in the
  Assistant's Administration page closes everything at once; an open dashboard session ends within the hour.

## Cost

Roughly 25–30 USD a month, almost all of it the load balancer and its two public addresses. The functions,
storage, sign-in and e-mail are cents at this volume.

## Security choices, in short

- Sign-in is required for every page and file; the load balancer enforces it before anything reaches the code.
- One directory of accounts for every Helixona tool (the Assistant's): created by an administrator only, with a
  password and an authenticator-app code. The dashboard is registered there as one more application and only
  lets in members of the groups in `ALLOWED_GROUPS` (`dashboard` by default), so not everyone who uses the
  Assistant sees billing, finance or the worklist. Sessions end after eight hours; "Sign out" ends them earlier.
- `SHARED_POOL_NAME=` (empty) in the config gives the dashboard separate accounts of its own instead.
- The bucket blocks all public access, encrypts everything, refuses unencrypted connections and keeps earlier
  versions for 90 days. Deleting the stack does **not** delete the bucket or the user directory.
- Uploads go from the browser straight into the bucket through a one-time form that only accepts one file,
  up to 60 MB, into the inbox.
- E-mails (the weekly report and failure alerts) contain totals only, never patient detail.
- `ALLOWED_CIDR` can limit the site to the office's network address.

**Sign in with Microsoft 365 (optional, separate accounts only, not exercised yet).** The template can add it
(`ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID`, secret exported as `ENTRA_CLIENT_SECRET`). Two things to know first:
with it, *any* account allowed by the Microsoft app registration can sign in, so access must be limited there
("Assignment required" on the enterprise application, and only the right people assigned); and the app
registration must send the `email` claim. Its redirect address is
`https://<prefix>.auth.us-west-2.amazoncognito.com/oauth2/idpresponse`. Treat this path as untested until
someone has tried it against the real tenant.

## What has been tested

On a laptop, against a simulated AWS (moto), with made-up reports:

```bash
python3 -m pip install "moto[server]" openpyxl boto3
```

```bash
python3 -m unittest discover -s aws/tests -v
```

- the site function: pages, files, the 1 MB limit, refusal of anything outside the allowed folders, the
  upload form, sign-out;
- the pipeline: each of the four reports, a claim counted once even when the export has several rows for it,
  a broken file next to a good one, an unknown file, one run at a time, the Monday e-mail sent exactly once;
- in a real browser (`python3 aws/tests/local_demo.py`): dashboard, upload, refresh, worklist download;
- the real 29 Nov 2026 exports, run privately through the pipeline, reproduce the published `data.js`
  cell for cell;
- `template.yaml` passes `cfn-lint`; `deploy.sh` and `add_user.sh` were rehearsed against the simulator.

The stack was first created in Helixona's account on 2 Dec 2026 (separate accounts at that point): the address,
certificate, load balancer and redirect to the sign-in page were checked from outside.

Not yet confirmed on the real account: a complete sign-in through the Assistant's directory, the group check with
real tokens, the styled sign-in page, real SES sending from the function's role, and the Microsoft 365 option.

## Not in this stage

- Reading bank statements and QuickBooks automatically.
- The insurance-checks feed: its server currently asks for a PIN. Once it can be read by the pipeline
  (`CHECKS_FEED_URL`), the daily run picks it up. Until then, upload its JSON export on the upload page.
- Pulling the reports out of eCW automatically.
