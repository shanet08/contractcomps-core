# Setting up your college's copy of ContractComps

For a college IT person. About an hour, once. Your copy is yours alone: no other college, and not the library
operator, can see what your staff load into it.

## What it is and what it sends out

- A small web app (Python, FastAPI) that your staff open in a browser.
- Proposals, costing workbooks and the employee census are read in memory only. They are never saved, and are
  cleared on restart, after 4 idle hours, or with Forget.
- What leaves your copy, and only then:
  - **Your AI provider** gets a prompt when a user ticks "approve one paid model call".
  - **The contract library** sends a release when an admin presses Check for updates.
  - **One contract file** goes to the library when a user presses Submit to library.
- No tracking and no automatic reporting. The usage log (Admin screen) records date, provider, model, tokens and
  estimated cost only.

## 1. Host it

Any small Linux container host works: your own server, Azure Container Apps, AWS, Fly.io or Render. About 1 GB RAM.
Put it behind HTTPS (your host's TLS, or your campus reverse proxy).

```
docker build -t contractcomps .
docker run -d -p 8000:8000 -v contractcomps-data:/data --env-file contractcomps.env contractcomps
```

## 2. Settings (contractcomps.env)

| Setting | What it is |
|---|---|
| `CC_PASSWORD` | Sign-in password for staff (any user name). Required. |
| `CC_ADMIN_PASSWORD` | Turns on the Admin screen; needed to change the AI key, cap, or pull library updates. |
| `CC_SECRET_KEY` | A long random string used to encrypt the stored API key. Keep it in your host's secret store, not in the data volume. If it changes, re-enter the API key. |
| `CC_COSTING_PASSWORD` | Separate passphrase for the census and costing screens. Required for multi-user copies. |
| `CC_HOME` | Your college's name as the library spells it, e.g. `Lane CC`. Highlights it in comparisons and prefills census rates. |
| `CC_LIBRARY_URL` | The library address you were given. |
| `CC_LIBRARY_TOKEN` | Your college's library token (you get it from the library operator). |

Generate secrets with, for example, `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

## 3. Choose an AI provider (Admin screen)

1. Sign in and open `/admin`.
2. Choose Anthropic, OpenAI or Google and a model, paste an API key from your own paid account, and set the
   monthly cap (default $25).
3. Press Save and test.

- The key is encrypted and only its last 4 characters are ever shown.
- Also set a spending limit in the provider's own console. That limit is the real backstop.
- Use paid API tiers only. Google's free tier may use prompts to improve Google's products.
- A chat subscription (ChatGPT Plus, Claude Pro, Gemini) can't be used as a key. Staff who have one can use the
  free copy-and-paste option on the Counter options panel instead. The pasted reply is checked the same way.

## 4. Load the library

On `/library`, press Check for updates (admin password). The footer of every page, and every Word export, shows
"Library as of <date>". Repeat whenever the operator announces a release.

## 5. Help keep the library current

When your college ratifies a contract, side letter or MOA, or publishes new benefit rates or salary schedules,
press Submit to library and send the signed, final copy.

- The library accepts a document only after matching it to a public copy, and the public copy is what gets
  stored and cited. Public copies are your website, a board packet, a records-request copy, or an OEBB, PEBB or
  PERS publication.
- Rates and schedules are kept by plan year.
- Files with tracked changes, comments or highlights get a warning first, because those can carry bargaining
  notes.

## Updating the app

Pull the new image and restart. The data volume keeps your settings, key, usage log, named logins, peer groups,
scenarios, review decisions and last library release. Back up that volume; nothing else in the container needs keeping.

---

# Running the library hub (operator)

The hub is a normal copy started with:

- `CC_HUB=1`
- `CC_LIBRARY_TOKENS="Lane CC=<token>;Rogue CC=<token>"` (one token per college)
- `CC_ADMIN_PASSWORD`

Run it from a git checkout or from the container. Accepted documents are written into the checkout (`pdfs/`,
`library.csv`, `manifest.csv`, `data/library_rates.csv`, `data/shared_reviews.csv`) and a copy is kept in the data
folder under `hub/`, which is put back at every start, so a container update keeps them. To give a containerised
hub the contract PDFs, put them in the data folder's `hub/pdfs/`. Commit the public files to the repository as the
library's history.

To process a submission:

1. Open it from the review queue on `/library`.
2. Add the public copy (PDF) and say where it came from.
3. Press Compare. Contracts must match word for word (98%). Rate sheets and schedules must have every number
   present.
4. Accept it, or Reject it.

Accepting a contract adds it to `manifest.csv`. Extraction is then the usual paid run, with two independent model
runs that must agree, started with `run_extract.py` after approval. After extraction and review, press
**Publish a library release**.
