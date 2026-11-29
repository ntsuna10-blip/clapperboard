# Studio frontend–API contract (base b29cd27)

Scope: `web/*.js` callers, Studio HTTP dispatch and local static assets. Line numbers refer to the base commit. `OK` means the inspected path/method is present, not that every runtime integration was exercised. `UNUSED UI` means a backend route has no matching caller in this inventory; `DEAD UI` means no handler. No dead literal `fetch('/api/...')` was found. Dynamic `request`/`fetch` helpers were also inventoried; a table row may cover related paths.

| Endpoint | UI caller file:line | Backend handler file:line | Method / status / shape | Status | Minimal fix |
|---|---|---|---|---|---|
| `/api/auto-production/jobs` | `web/auto-production.js:20,115` | `studio.py:621,942,1675` | GET 200 `{jobs}`; POST 200 job; errors `{message}` | OK | Keep job fields consumed by UI. |
| `/api/auto-production/jobs/{id}/{verb}` | `web/auto-production.js:35,41` | `studio.py:945,1730` | POST 200 or 202 job/control; 404/409 `{message}`, conflict can include `code` | DRIFT | Add `request-pause`, `cancel`; reflect `control.pending` and 202, and state-aware availability. `pause` and `request-pause` share handler. |
| `/api/auto-production/jobs/{id}/artifacts` | — | `studio.py:630,948,1797` | GET 200 artifacts; POST `{action,artifact_id,expected_revision}` 200; 400/422, 404, 409 with `code`, optional revisions | UNUSED UI | Add lock/unlock/adopt/reject/select controls only when supported by the frontend workflow; refresh revision on conflict. |
| `/api/auto-production/jobs/{id}/media` | `web/auto-production.js:62,69` | `studio.py:627` | GET media; range/status depends on file | OK | Preserve preview/download handling. |
| `/api/auto-production/{contracts,issues,preflight}` | — | `studio.py:624,807` | GET 200 documents | UNUSED UI | Surface only if useful to workflow. |
| `/api/resources?limit=&offset=&q=` | `web/plugins.js:336` | `studio.py:645,2422` | GET 200 `{entries,total,limit,offset,truncated,...}`; 422 `{message}` | OK | Continue pages using total/offset; treat `truncated` as inventory limit. |
| `/api/plugins`, `/index` | `web/plugins.js:239,285,362` | `studio.py:639,642,2343,2445` | GET 200 `{plugins}` / `{entries}` | OK | Keep list and index response keys. |
| `/api/plugins/action` | `web/plugins.js:95,130,174,228,270` | `studio.py:1020,2455` | POST `{action,...}` 200 `{ok,...}`; 422 `{message}` | OK | Preserve install, enable, disable, remove, rollback, install-index, control, configure dispatch. |
| `/api/plugins/{deploy,upload}` | `web/plugins.js:241,299` | `studio.py:1026,1029` | POST JSON deploy / binary upload; success or error JSON | OK | Keep content types and error messages. |
| `/api/plugins/{run,resolve}` | — | `studio.py:648,1023` | GET resolve / POST run | UNUSED UI | No change required. |
| `/api/onboarding`, `/recommendation`, `/confirm`, `/progress` | `web/onboarding.js:6` | `studio.py:485,488,1065,1068,2500` | GET state/recommendation; POST confirm/progress; 200 JSON, 422 `{message}` | OK | Preserve recommendation query and confirmation/progress payloads. |
| `/api/adaptive-deployment/catalog` | `web/encyclopedia.js:118` | `studio.py:636` | GET 200 catalog | OK | Keep `/capabilities.json` fallback. |
| `/api/adaptive-deployment/{recommend,state}` | — | `studio.py:651,662` | GET JSON | UNUSED UI | Separate from onboarding recommendation. |
| `/api/providers/hub` | `web/provider-hub.js:17` | `studio.py:633` | GET JSON | OK | Keep provider data keys. |
| `/api/provider-settings` | `web/services.js:52,102` | `studio.py:832,999` | GET/POST JSON | OK | Preserve settings response and validation. |
| `/api/preproduction/gemini-adapters` | `web/provider-hub.js:40,234` | `studio.py:668,1002` | GET/POST JSON | OK | Preserve configuration keys. |
| `/api/managed-schedule/{status,config,action}` | `web/provider-hub.js:84,117,135` | `studio.py:814,817,1017,2272` | GET status, PUT config, POST action | OK | Show returned validation/conflict errors. |
| `/api/youtube-publisher/config` | `web/provider-hub.js:148,198` | `studio.py:801,2269` | GET/PUT JSON | OK | Preserve configuration keys. |
| `/api/adaptive-router/{summary,quotas}` | `web/provider-hub.js:256,290` | `studio.py:823,2286` | GET summary; PUT quotas | OK | Preserve quota schema. |
| `/api/ui-settings` | `web/locales/ui.js:12` | `studio.py:838,2266` | GET/PUT JSON | OK | Preserve locale setting. |
| `/api/about`, `/favicon.ico` | `web/about.js:1`; browser favicon | `studio.py:464,467` | GET about 200 / 503 `{message}`; favicon 204 | OK | Do not parse favicon as JSON. |
| `/api/production/first-episode` | `web/episode.js:193` | `studio.py:681` | GET 200 episode or `{state:'unavailable',reason:'no_local_plan'}` | OK | Keep unavailable state visible. |
| `/api/production/first-episode/{assets,assets/library,assets/comfy-references}` | `web/episode-assets.js:1,16,286` | `studio.py:574,584,593,951` | GET/POST and item routes; JSON or media | OK | Preserve asset IDs and adoption states. |
| `/api/production/first-episode/dialogue-track` | `web/episode-audio.js:1,52` | `studio.py:578,939,1132` | GET/POST and item GET | OK | Preserve dialogue/audio fields. |
| First episode review, exports, compositions, animatic, batch-plan, video-review | `web/episode.js:34,39,199,238,460,489` | `studio.py:494,497,500,503,596` | GET/POST as applicable; JSON/media | OK | Preserve receipt IDs and state. |
| `/api/vision-batches` | `web/episode-assets.js:309` | `studio.py:590,969` | POST create / GET item | OK | Preserve batch identifiers. |
| `/api/story-queue/{preflight,status}`; `/api/ls5/runtime` | `web/preflight.js:9,38`; `web/queue-status.js:33` | `studio.py:473,603,606` | GET JSON | OK | Keep held/preflight results visible. |
| `/api/control-center/{overview,logs}` | `web/control-center.js:13,39` | `studio.py:612,618` | GET JSON | OK | Preserve log query ID. |
| `/api/operations`, `/api/operations/{id}`, `/api/shot-search` | `web/home.js:240,333,355`; `web/studio.js:167,261` | `studio.py:694,706,853,877` | GET; POST operations | OK | Preserve operation IDs on retry. |
| `/api/jobs`, `/preview`, `/plan-preview`, `/{id}/...` | `web/workflow.js:1481,1516,1752,1778,1808,2188,2268` | `studio.py:715,721,724,978,990,993` | GET/POST jobs, progress, verify, retry, dispatch | OK | Preserve original operation IDs and revision conflicts. |
| `/api/workflow/{catalog,validate}`, `/api/workflows[/{id}]` | `web/workflow.js:1059,1283,2292` | `studio.py:747,750,996,2159` | GET catalog/templates; POST validate/save | OK | Preserve template IDs. |
| `/api/story-{human-reviews,reviews,cuts,production,assets}` | `web/workflow.js:449,510,580,656,731,825,897` | `studio.py:756,957,960` | GET receipts/items; POST create/adopt | OK | Preserve review/adoption receipts. |
| `/api/shot-assist[/{id},/settings,/quote]` | `web/assist.js:3,79,146,163,175` | `studio.py:877,1171` | GET/POST JSON | OK | Keep consent/quote and operation ID. |
| `/api/prompt-format[/preview,/story-h3]` | `web/prompt-format.js:1,74,124`; `web/workflow.js:2075` | `studio.py:491,926,929` | GET formats; POST preview/story-h3 | OK | Preserve formats key. |
| `/api/styles`, `/api/style-preview` | `web/styles.js:36,69` | `studio.py:841,1071` | GET/POST JSON | OK | Preserve style IDs. |
| `/api/review-vlc` | `web/vlc.js:3` | `studio.py:920` | POST JSON | OK | Show local review errors. |
| `/locales/{locale}.json` | `web/locales/index.js:41` | `studio.py:847` static files | GET JSON | OK | Keep locale filename mapping. |
| `/tutorial/tutorials.{locale}.json`, `/tutorial/strings.{locale}.json`, `/tutorial/tutorials.json` | `web/onboarding.js:5,410,644` | `studio.py:847`; `onboarding.py:40` | GET static JSON; UI has fallback | OK | Keep localized files and fallback path aligned. |

Error bodies are not globally uniform: many handlers use `{message}`, some add `status` and `code`; media/static routes can return non-JSON. Route checks are static and selected handlers are exercised with stubs; they do not verify production data or external providers. Auto-production action tests cover all six backend verbs and all five artifact actions without starting a runner.
