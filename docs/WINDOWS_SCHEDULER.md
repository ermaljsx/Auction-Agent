# Run Auction France from a Windows laptop

Install once on the Windows 10 or 11 computer that can reach Alcopa. After that you can close PowerShell, your browser and Codex. Windows starts a short Python check at sign-in and every 15 minutes while the laptop is awake and connected. There is no need to run the Google VM or pay for an AI agent to watch the clock.

The first schedule covers **Alcopa Beauvais, Monday passenger-car sale**. At the first check on or after **Tuesday 09:15 in Paris**, the worker looks for the following Monday's sale. If the laptop returns on Thursday it catches up then. If it returns several weeks later it skips sales that have ended. It never starts or publishes on the sale day for that room.

## 1. Get the code once

Use a normal, trusted local folder on this laptop. Keep it in place after installation. Avoid a cloud-synced or shared folder because it holds private keys and the SQLite database. Use one publisher per sale. Leave other machines' tasks and VM timers disabled.

**If you already have the project**, open PowerShell in its folder. Check for local edits with `git status`. Save any edits that would prevent a branch switch. Run these commands one at a time and stop if any fails.

```powershell
git fetch origin
git switch codex/auction-review
git pull --ff-only origin codex/auction-review
```

This keeps your ignored `.env`, `data` and virtual environment in place. If you have an older single-branch clone, fetch the branch with `git fetch origin codex/auction-review:refs/remotes/origin/codex/auction-review` before switching. Don't switch this working folder to a different branch while the task is enabled.

**For a fresh copy**, install Git and Python 3.11 or later with the Windows Python launcher. Use these commands instead.

```powershell
git clone --branch codex/auction-review https://github.com/ermaljsx/Auction-Agent.git
cd Auction-Agent
```

## 2. Set the private keys on the laptop

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

* Set `BLOB_READ_WRITE_TOKEN` to the read/write token for the existing private store linked to the website, **auction-agent-state**, in Vercel → Storage. If this laptop already publishes to the site, keep the existing token.
* For optional Claude verdicts, set `ANTHROPIC_API_KEY`, `LLM_PROVIDER=anthropic` and, for example, `LLM_LIMIT=20`. This limits the number of uncached vehicles selected for review per scoring pass. API billing depends on tokens and retries. The default limit is 80. Remove any old OpenAI model override if switching to Claude.
* Save as `.env` and close Notepad. Keep these values private. Never put them into a chat, a Git commit, `.env.example` or the task arguments.

## 3. Choose one installation command

**Publish with rules-based scoring and no new AI calls**

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\install_task.ps1 -Publish
```

**Publish with optional Claude reviews using your API credits**

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\windows\install_task.ps1 -Publish -Claude
```

The execution policy applies only to that PowerShell process. The installer uses `venv` or `.venv`, creating `.venv` if needed. It installs the dependencies, checks local settings and replaces **Auction Agent weekly crawl**, including the previous Thursday/Saturday version. It checks token format only. The first scheduled check is about a minute later and **can publish immediately** if a sale is due.

Omit `-Publish` to save a local catalogue only. When you later install with `-Publish`, the worker promotes that same validated file, including its original review choices. Changing Claude settings applies to the next new catalogue. There is no automatic second review for an already completed week.

### If installation stops at the configuration check

After the installer has created the virtual environment, you can repeat just the local check. It shows where settings came from without printing either token, registering a task, making API calls or uploading data.

```powershell
$python = if (Test-Path .\venv\Scripts\python.exe) { '.\venv\Scripts\python.exe' } else { '.\.venv\Scripts\python.exe' }
& $python -m auction_agent.scheduler --check-config --publish --claude
```

If a key is missing, verify that the file is named exactly `.env` in the same folder as `requirements.txt`. Check for a hidden `.txt` extension, blank values or a leading `#`. A nonempty Windows environment variable takes precedence over the same name in the file. Check the source reported by the command before editing. When the check passes, run the installer again. Only an actual run can verify the credentials with the services.

## 4. Allow operation when signed out

By default the task works while you are signed in, including when the screen is locked. To let the laptop catch up after a reboot **before you sign in**, do this once after registration.

1. Press **Win + R**, enter `taskschd.msc` and press Enter.
2. Open **Task Scheduler Library** and double-click **Auction Agent weekly crawl**.
3. On **General**, select **Run whether user is logged on or not**. Use your regular Windows account. Leave **Do not store password** unchecked for network access. Administrator privileges for the crawler are unnecessary.
4. Save with your Windows account password in the Windows prompt. A Windows Hello PIN is different. If passwordless sign-in or device policy prevents saving, leave the task in signed-in mode and lock the screen instead. Recheck this setting after reinstalling the task or changing the password.

A powered-off or sleeping computer cannot crawl. The task does not wake the machine repeatedly. It can start on battery and requests that Windows stay awake during an active run. Closing the lid, forcing sleep, power loss or a restart can interrupt it. Allow time for a full catalogue, often 15–90 minutes. On return Windows can start a missed task, and the next 15-minute check also looks for unfinished work.

## 5. Verify the setup

These read-only commands show the Windows task and the local state. They make no auction, AI or Blob requests.

```powershell
Get-ScheduledTask -TaskName 'Auction Agent weekly crawl' | Select-Object TaskName,State
Get-ScheduledTaskInfo -TaskName 'Auction Agent weekly crawl' | Select-Object LastRunTime,LastTaskResult,NextRunTime
$python = if (Test-Path .\venv\Scripts\python.exe) { '.\venv\Scripts\python.exe' } else { '.\.venv\Scripts\python.exe' }
& $python -m auction_agent.scheduler --status
```

A successful Windows check can mean there was nothing due. Look for **published** in the local state, then refresh [the private site](https://auction-agent-mvp.vercel.app/) and compare the sale date and lot count. Existing Vercel sign-in rules still apply. Blob caching can take about a minute. Only the redacted summary goes to the private store. The web API reads `snapshot/latest.json` without a Git push or deployment. The optional Claude step also sends its [review inputs](../README.md) to Anthropic.

| Local result | What happens next |
|---|---|
| `waiting` | Check again after the due time. Idle checks do not scrape, call AI, upload or write a log line. |
| `retry` | Recheck after the saved UTC time. Network and upload delays increase from 15 minutes to 1 hour, 4 hours and then 6 hours. An absent, ambiguous or incomplete sale waits at least 2 hours. |
| `staged` | A validated local file is ready. Installation with `-Publish` enables upload. |
| `published` | This sale is done. Further checks skip it. The next cycle begins on the day after the sale. |
| `access-paused` | An access restriction, challenge, sustained rate limit or robots issue stopped the source. Check the source rules and logs. Only after resolving the issue and confirming permission, rename `data\scheduler\access-paused` to `access-reviewed` to resume. |

The schedule uses the usual weekly sale day as the previous close. It checks the upcoming dated passenger-car sale before proceeding. A holiday change or ambiguous calendar may require checking the auction house's published timetable. A successful catalogue reflects the inventory available at collection time. Later additions are outside this once-per-week schedule.

Jobs run serially and use a local lock. The crawler reuses completed vehicle records after interruptions. Before upload it checks the sale, date, announced lot count, detail status, links, scores and shortlist. A failed upload leaves the validated file on disk for reuse. An interrupted acknowledgement can repeat a write to the same Blob path. The previous good catalogue stays in place if checks fail. A Claude error can leave rule-based rankings with partial verdicts. Check `ai_error` in the status.

Activity is recorded under `data\logs\scheduler-YYYY-MM.log`, with per-sale state and saved files under `data\scheduler\<room>\<sale-date>\` by default. Keep the whole `data` directory together. The identity key and database belong together. GitHub only distributes code changes. Scheduled jobs never run Git or install packages.

## Change the schedule or pause the task

The default [auction_schedule.json](../auction_schedule.json) contains the confirmed Beauvais schedule. To adjust it locally, copy the file to `data\auction_schedule.json` once and edit the copy. It replaces the entire default list. Use a lowercase Alcopa room slug, the sale weekday in English and the **following day's** Paris time in 24-hour format. The next check reads your changes, even when travelling outside France.

```json
{
  "beauvais": {"sale_day": "monday", "check_at": "09:15"}
}
```

Only add confirmed weekly Alcopa passenger-car sales with permitted access. Each additional room gets separate state, database and `snapshot/<room>/latest.json`. **The current website displays only Beauvais.** Other rooms need a site selector and API support before they can be displayed. Other auction houses need their own adapter.

To pause future starts, run the first command. To resume, run the second. Disabling future starts does not cancel a running job.

```powershell
Disable-ScheduledTask -TaskName 'Auction Agent weekly crawl'
Enable-ScheduledTask -TaskName 'Auction Agent weekly crawl'
```

## Recover a catalogue rejected for a duplicate lot number

Two listings can share a provisional lot number. The export now leaves that number blank on every affected car, preserves the original numbers in SQLite and still requires distinct Alcopa vehicle IDs. The returned `ambiguous_lots` count refers to cars whose number was suppressed.

If the current sale has a complete saved crawl and assessments, run this once from the updated project folder to publish the saved assessments without scraping again or calling Claude.

```powershell
.\.venv\Scripts\python.exe -m auction_agent.scheduler --recover --publish
.\.venv\Scripts\python.exe -m auction_agent.scheduler --status
```

This checks the latest complete crawl, assessment timestamps, vehicle counts and sale window. It refuses to publish incomplete data. It preserves saved verdicts and cannot generate missing ones. The scheduled task keeps its existing Claude settings for future sales. A successful recovery reports `published`. The next scheduled check skips the sale.


## Publish a catalogue missing one advertised car

If the last successful listing pass found exactly one fewer unique vehicle than announced and every available detail was collected, you can explicitly publish a provisional catalogue. The previous retry reason does not control eligibility. Run from the project folder.

```powershell
.\.venv\Scripts\python.exe -m auction_agent.scheduler --recover --allow-one-missing --publish
```

The worker checks the latest sale and excludes withdrawn vehicles. When scores are missing or out of date it computes rules-based scores in a temporary in-memory database, leaving your saved assessments untouched. It never requests AI reviews during recovery. The site warns that the catalogue is incomplete. A larger gap, a failed detail or a duplicate vehicle ID still blocks publication.

Look for `published_partial` with the observed and advertised counts. The provisional file is separate from completed uploads. The regular task checks for a complete catalogue after two hours and retries later if needed, until the sale day. A complete upload replaces the provisional one. Your normal Claude settings still apply to that scheduled run.
