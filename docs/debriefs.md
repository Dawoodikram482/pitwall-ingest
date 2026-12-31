# Race debriefs (PW-19)

After every race, Pit Wall writes a short report of it: who won, how the tyre strategies
played out, what the safety cars and red flags did, and who had the pace. This page explains
who does what, why it is built this way, and how to run it, including a replay of the
2026 Qatar Grand Prix.

## What happens after a race, in one paragraph

Two hours after the chequered flag the scheduler loads the race (see
[automation.md](automation.md)). The tick that loads it lists the race under `debriefs`, and
n8n starts the *Pit Wall: race debrief* workflow. That workflow first asks the ingest
service whether this race still needs a debrief (the claim). If yes, it asks the agent to
write one (`POST /v1/run` with the skill `race.debrief`). The agent's strategist answers four
questions about the race with the data tools, the grounding check marks any number it could
not find in the data, and the agent puts the answers together as Markdown. n8n hands that
text back to the ingest service, which stores it as a **draft** in the `debriefs` table, and
your phone gets a "debrief ready" message. Nothing is published: a draft waits for you
(PW-20 adds the review step).

```text
scheduler tick ──► debriefs: [race]          (post-session loads workflow)
                     │
                     ▼
n8n: race debrief workflow
 ├─ 1. POST /debriefs           ingest: "write it?"  go=true once per race
 ├─ 2. POST agent /v1/run       agent: four grounded answers -> Markdown (minutes)
 ├─ 3. PUT  /debriefs/{key}     ingest: stored as a draft
 └─ 4. ntfy                     "debrief ready for the 2026 Qatar Grand Prix"
         on failure: POST /debriefs/{key}/failed (reason kept) + "no debrief" alert
```

## Who does what, and why

| Part | Does | Why there |
| --- | --- | --- |
| The agent (`pitwall-agent`, skill `race.debrief`) | Writes the text: four questions to the strategist, each answer grounding-checked, put together as Markdown. | It already knows how to answer race questions with the data tools and to check its numbers. |
| The ingest service (`pitwall-ingest`) | Keeps the debriefs: one row per race, its state, the text, how it was written. Decides whether to write. | It owns the database and the schema. The agent stays stateless and holds no database writer login. |
| n8n | Carries the request from one to the other and sends the messages. | It is already the clock and the messenger (ADR 7). It holds no state of its own. |

Why: [ADR 8](adr/0008-debriefs-stored-by-ingest-written-by-the-agent.md).

## One per race: the claim

The `debriefs` table has one row per race (`session_key`), in one of four states:

| State | Means | A new request for the race |
| --- | --- | --- |
| `writing` | The agent is writing it right now. | Does nothing (`go: false`), unless the claim is older than 30 minutes: then the run is taken as abandoned and it is written again. |
| `draft` | Written, waiting for review; its text can be edited. | Does nothing. Add `force` to write it again. |
| `approved` | A person approved this exact text (PW-20); locked until reopened. | Does nothing. With `force` it is written again and the review starts over. |
| `failed` | The agent could not write it; `error` says why. | Writes it again. |

The claim is one database transaction with the row locked, so two requests at the same time
(a tick and you by hand, say) start one writer, not two. `attempts` counts the writes.

If the agent fails (all models rate limited, the MCP server down, a timeout), n8n records the
reason and sends a "no debrief" alert. A late failure never replaces a draft or an approved
debrief.

## Review (PW-20)

A person reviews each draft, in the web UI ([pitwall-ui](https://github.com/Dawoodikram482/pitwall-ui),
*Debriefs* tab) or with the endpoints below:

- **Edit** replaces a draft's text. The agent's own text stays in `agent_markdown`, and
  `edited` says the two differ: the grounding check passed on the agent's text, not on the
  edits. The pairs are also a record of where the agent needed correcting.
- **Approve** locks the draft's current text and records who (`approved_by`) and when
  (`approved_at`), so what was approved is what is published.
- **Reopen** makes an approved debrief a draft again, to edit and approve anew.

A step that does not fit the state (editing an approved debrief, approving one still being
written) is refused with 409 and the reason.

## Start it

The agent and the MCP server run in the same Docker stack as n8n, built from their own clones
next to this one:

```text
C:\Agent Avengers\pitwall-ingest     this repo (docker compose runs here)
C:\Agent Avengers\pitwall-agent      its .env holds GROQ_API_KEY, GEMINI_API_KEY, LLM_PROVIDERS
C:\Agent Avengers\pitwall-mcp        its .env holds DATABASE_URL, the read-only pitwall_reader login
```

Pull `main` in all three, then in `pitwall-ingest`:

```powershell
docker compose up -d --build
docker compose ps        # db, ingest, mcp, agent and n8n up; n8n-setup exited 0
```

| Setting in `pitwall-ingest\.env` | What it is |
| --- | --- |
| `PITWALL_DATABASE_URL` | Neon, owner login: the service stores the debriefs there (migration 0004 runs when it starts). |
| `PITWALL_ALERT_URL` | Your ntfy topic, for "debrief ready" and "no debrief". |
| `AGENT_PORT` | The agent on `http://localhost:8080` (its card is at `/.well-known/agent-card.json`). If `docker compose up` says the port is not available, something else has it (`Get-NetTCPConnection -LocalPort 8080 -State Listen`): set another, e.g. `AGENT_PORT=18080`. Only you use this port; n8n reaches the agent inside Docker. |

The agent and the MCP server read their own `.env` files, exactly as when you run them
without Docker: the model keys and pool for the agent, the read-only `DATABASE_URL` for the
MCP server. Nothing is copied into this repo's `.env`. Inside the containers a few settings
win over those files: both listen on `0.0.0.0:8000` (their `.env` say `127.0.0.1`, which
would make them unreachable from the other containers), log as JSON, and the agent talks to
the MCP server at `http://mcp:8000/mcp`.

To read the debriefs from your terminal with the reader login (the `DATABASE_URL` in
`pitwall-ingest\.env`), give it access once, in Neon's SQL editor:

```sql
GRANT SELECT ON debriefs TO pitwall_reader;
```

## Demo: the 2026 Qatar Grand Prix (29 November)

The season is over, so no tick will ask for a debrief now. Ask for one by hand: this is the
same request the post-session loads workflow sends after a race.

1. Find the race's `session_key` (the Race session of the Qatar Grand Prix):

   ```powershell
   uv run pitwall-ingest schedule show --year 2026 | Select-String "Qatar"
   ```

2. Ask for the debrief (n8n answers at once; the writing takes a few minutes):

   ```powershell
   $race = @{ session_key = <race key>; meeting_name = "Qatar Grand Prix"; year = 2026 } | ConvertTo-Json
   Invoke-RestMethod -Method Post -Uri http://localhost:5678/webhook/pitwall-debrief -ContentType application/json -Body $race
   ```

3. Watch it in n8n: <http://localhost:5678>, *Executions* of *Pit Wall: race debrief*. Your
   phone gets "Pit Wall: debrief ready for the 2026 Qatar Grand Prix".

4. Read it:

   ```powershell
   uv run pitwall-ingest debrief list --year 2026
   uv run pitwall-ingest debrief show --session-key <race key>
   ```

   or open <http://localhost:8000/debriefs/RACE_KEY/markdown> (with your key) in the browser.

5. Send the same request again: nothing happens (the execution stops at *Only new*), because
   the race has a draft. To write it again, add `force = $true` to `$race`.

If it fails, `debrief show` prints the reason, and `docker compose logs agent` shows what the
agent did. Asking again retries a failed debrief.

## Debriefs for past races (PW-30)

Races that ended before the scheduler was running never got the tick that asks for their
debrief. `debrief request` sends the same request n8n gets after a race, for each finished
race of a season, **one at a time**:

```powershell
docker compose up -d                       # n8n, ingest, agent and mcp running
uv run pitwall-ingest debrief request --year 2026 --from "United States"
```

```text
Asking for 6 debrief(s), one at a time; each takes a few minutes.
   11396  2026 United States Grand Prix     WRITTEN    every number checked
   11404  2026 Mexico City Grand Prix       WRITTEN    every number checked
   ...
   11428  2026 Qatar Grand Prix             FAILED     llm_unavailable: every LLM provider is rate limited (HTTP 429)
   11436  2026 Abu Dhabi Grand Prix         NOT SENT   the models are rate limited; run it again later
```

- **One at a time, waiting for each.** A debrief is four strategist questions; two at once on
  Groq's free tier only queue behind the per-minute limit. After each request the command
  watches the `debriefs` row until the debrief is written or failed (`DEBRIEF_WAIT_MINUTES`,
  default 15, before it moves on).
- **Stops when the models are rate limited.** The next race would fail the same way. Run the
  same command later: races that already have a draft or an approved debrief are skipped, so
  it carries on where it stopped. `--force` writes them again.
- **The same path as after a race.** The request goes to n8n's *race debrief* workflow
  (`DEBRIEF_WEBHOOK_URL`, default `http://localhost:5678/webhook/pitwall-debrief`), so each
  debrief is claimed, written, stored as a draft and alerted on exactly as usual.
- `--from` and `--to` match part of a race's name (`"Abu Dhabi"`); `--session-key` asks for
  one race. The races come from the stored calendar (`schedule show`).

Then review each draft in the web UI (*Debriefs* tab): read it, edit if needed, approve.

### Publishing the approved ones

The published 2026 debriefs: [docs/debriefs/2026](debriefs/2026/README.md).


```powershell
uv run pitwall-ingest debrief export --year 2026 --out docs/debriefs/2026
```

writes one Markdown file per **approved** debrief (`2026-11-08-sao-paulo-grand-prix.md`) and a
`README.md` index: race, whether every number was checked, whether a person edited it, and
which races are not approved yet. The agent's "draft" line becomes the review record (approved
by whom and when), and an edited debrief says that the check covered the agent's text, not the
edits. `--drafts` includes drafts too, to preview.

## The endpoints

| Endpoint | Token | Does |
| --- | --- | --- |
| `POST /debriefs` (`?force=true`) | yes | Claim: `{"go": true}` with 201 means write it now; `{"go": false}` with 200 means it is written or being written. |
| `PUT /debriefs/{session_key}` | yes | Store what the agent wrote as the draft. |
| `POST /debriefs/{session_key}/failed` | yes | Record a failed attempt and its reason. |
| `PUT /debriefs/{session_key}/text` | yes | A person's edit of a draft (`{"markdown": ...}`); 409 unless it is a draft. |
| `POST /debriefs/{session_key}/approve` | yes | Approve the draft's current text (`{"by": "name"}`); 409 unless it is a draft. |
| `POST /debriefs/{session_key}/reopen` | yes | Make an approved debrief a draft again; 409 unless it is approved. |
| `GET /debriefs?year=2026` | no | The season's debriefs, without their text. |
| `GET /debriefs/{session_key}` | no | One debrief: the Markdown and `details` (each section's check, model calls, tokens). |
| `GET /debriefs/{session_key}/markdown` | no | Just the text, as `text/markdown`. |

## What a debrief looks like

The agent's Markdown has a title, a "draft" line, four sections (*Result*, *Strategy*,
*Safety cars and red flags*, *Pace*), and a footer that says how it was written (questions,
tool calls, model calls, tokens). When the grounding check finds a number that is not in the
data, the section gets a "Check before publishing" note listing it, and `grounded` is false:
the "debrief ready" message then says some numbers need checking.

## How it was checked

- The claiming rules case by case (new, draft, forced, failed, writing, abandoned), the
  endpoints and the CLI in memory; the Postgres store round trip, and eight claims at the
  same moment giving exactly one writer.
- The workflow ran in n8n 2.49.9 against the real ingest service on Postgres and stand-ins
  for the agent and the ntfy topic: a request was written and stored as a draft with a ready
  message; the same request again did not reach the agent; an agent failure (503, retried
  once) was recorded with a readable reason and alerted, and the next request retried it; a
  forced rewrite and an ungrounded draft were stored; with the ingest service stopped, one
  "not answering" alert.
- The agent's side (the `race.debrief` skill) is tested in `pitwall-agent` 0.6.0.
