# BOQForage

Maps BOQ lines to Item Master components, learns from verified historical BOQs and review decisions, lets engineers review every choice, and writes approved components into a copy of the original workbook with its macros and formatting intact.

Any BOQ layout is accepted: the company's Sales BOM template and client BOQs with their own sheet names, column names and column order. Only BOQ items with both a unit and a quantity are mapped; the rest are listed as `Skipped – Unit/Quantity Missing`. An item whose quantity or unit is 0 (`0`, `0.00`, `0 Qty`, `0 Unit`) is skipped entirely with status `zero`: it is not matched, gets no suggestions, never enters review and is not counted as a mapping failure.

**Project type and worksheets.** HVAC or MEP is chosen before a BOQ is uploaded; mapping is the same for both. Every relevant worksheet of a client BOQ is processed together, and the final Kytes BOQ has a heading for each category, read from the sheet name and, for unnamed sheets such as `Sheet1`, from its contents. Hidden sheets, summaries, make lists and sheets without a BOQ table are left out, and sheets whose columns need confirming are listed on the Setup tab. A workbook with a Sales BOM sheet (the company template) is processed from that sheet as before.

**Floors / levels in the Kytes BOQ.** When a client BOQ gives quantities per floor, level or block, the Kytes BOQ card asks how the client wants it: **Floor-wise (separately)**, one group per floor with that floor's quantities (the default), or **All floors combined**, each item once with its total quantity. The choice is shown only for BOQs with two or more floors and is remembered from the run's last Kytes BOQ.

**Cost build-up rows.** In a costing BOQ, the unnumbered rows under a numbered, priced item ("1.2 Thickness 0.80 mm sheet" / "Ducting with Freight", "Acce & supporting", "Paint") are the item's build-up: they are written to the Kytes BOQ under their item but never mapped. Only rows with a Sr. No. are mapped. Layouts saved before "SR" was recognised as HTL's supply rate (and taken for the serial number) are corrected when read, so a revised upload of such a BOQ is read correctly.

Technical documentation: [architecture](docs/PROJECT_ARCHITECTURE.md), [codebase guide](docs/CODEBASE_GUIDE.md), [AI mapping logic](docs/AI_MAPPING_LOGIC.md), [historical knowledge base](docs/HISTORICAL_KNOWLEDGE_BASE.md), [database schema](docs/DATABASE_SCHEMA.md), [API reference](docs/API_REFERENCE.md), [ingestion guide](docs/INGESTION_GUIDE.md), [changelog](docs/CHANGELOG.md).

Read [docs/PHASE1_FINDINGS.md](docs/PHASE1_FINDINGS.md) first: it covers scope decisions the business needs to make. Accuracy results are in [docs/EVALUATION.md](docs/EVALUATION.md).

## Run it

Requires Python 3.11+ and Node 20+.

```bash
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --port 8000
```

In a second terminal:

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. To try it, upload the workbooks in `sample_data/`.

With no `DATABASE_URL`, the app uses local SQLite. For PostgreSQL, run `docker compose up -d` and set `DATABASE_URL` in `backend/.env`. Tables are created on startup.

### Sign-in and accounts

Every page and API endpoint (except `/health`) needs a signed-in user. There is no public sign-up.

1. Set `JWT_SECRET_KEY` in `backend/.env` (generate one with `python -c "import secrets; print(secrets.token_urlsafe(64))"`). In production also set `AUTH_COOKIE_SECURE=true` (HTTPS) and, optionally, `ALLOWED_EMAIL_DOMAINS=yourcompany.com`.
2. Create the first administrator (the password is asked for and never echoed):
   ```bash
   cd backend
   python scripts/create_admin.py --username admin --email admin@yourcompany.com --name "Your Name"
   ```
3. Sign in, open **Users**, and add everyone else with a temporary password; they choose their own at first sign-in.

Roles (defined in `app/core/permissions.py`, overridable with `ROLE_PERMISSIONS_JSON`):

| Role | Can |
|---|---|
| Admin | Everything: users and roles, Item Master uploads, knowledge base management, settings, and every project (open, assign people, rename, archive, delete) |
| BOQ User | Upload BOQs, run mapping, review, edit **and approve**, export; only own and assigned projects. Can rename, archive and delete projects they created |

A BOQ project, with its versions, runs, mappings and exports, is visible to its creator, people assigned to it (project menu, **Project access**) and administrators. Any other id returns 404.

Passwords are hashed with Argon2id. Access tokens (JWT, 15 minutes by default) are kept in memory in the browser; the refresh token is an httpOnly cookie, stored server-side only as a hash, rotated on every use, and revoked on sign-out, password change, deactivation or reuse. Failed sign-ins are throttled per account and per address. The rate limiter is in memory, so run a single backend process (or move it to Redis) and set `JWT_SECRET_KEY` explicitly before running several.

### BOQ projects

The home page, **My BOQ Projects**, lists one card per BOQ: name, client, status, progress and last update, with **Continue** and a menu for pause/resume, rename, revised BOQ, version history and archive. Everything else (setup, mapping, review, export, details, history) is inside the project's workspace at `/projects/<id>`.

- **Data.** `boq_projects` owns everything of a BOQ. Each workbook version is a `boq_uploads` row (`project_id`, `version`, `previous_upload_id`, `change_summary`), stored in its own folder and never overwritten. Each run is a `processing_history` row with `project_id`; descriptions, mappings, review history (`mapping_approvals`) and exports hang off the run. `project_assignments` and `project_status_history` complete it. At most one run per project can be active, enforced by a partial unique index.
- **Status** is derived from what actually happened (`app/services/projects.py: state`): draft, uploaded, processing, paused, failed, in progress (mapped, nothing reviewed), under review, approved (every suggested component approved), completed (verified export newer than the last review change). Every change is recorded in the status history.
- **Delete a BOQ uploaded by mistake.** The project menu's **Delete project** permanently removes the project with every version, run, review decision and export, and its approvals stop guiding future mappings (archive instead to keep it). In **Version history**, **Delete** on the newest version removes a wrong revision and makes the previous version current again. Creators and admins only; refused while mapping is running.
- **Pause and resume.** Each line's result is committed as soon as it is ready, so every line is a checkpoint. Pausing stops new lines from starting; lines already being matched finish and are saved. Resuming matches only the lines without a result. A run interrupted by a server restart comes back **paused**, not failed. A paused or archived project refuses changes on the server.
- **Revisions.** Upload a revised BOQ from the menu. The previous column layout is reused, the versions are compared line by line (unchanged / quantity changed / changed / added / removed), and mapping starts at once. Lines whose text, section, unit and Cost Sheet Type are unchanged keep their components and every decision (approved, rejected, manual); only new or changed lines go to the engine. Earlier versions, their runs and review history stay available, and each version's workbook can be downloaded.
- **Updating a run.** Besides the existing review actions, a line's text, unit or quantity can be corrected (the workbook values are kept alongside, and the workbook itself is not changed) and selected lines can be matched again in the background (`POST /api/jobs/{id}/rerun`).
- **Concurrency.** `MAX_CONCURRENT_JOBS` (default 2) runs go side by side, each sending up to `AI_CONCURRENCY` lines at once; further runs wait queued. A failure in one run never affects another, and a failed run can be retried from where it stopped.
- **Earlier data.** On first start each existing upload becomes a project (version 1) linked to its runs; only new columns are filled in. These projects belong to the pre-login "local" user, so administrators see them and can assign them to people.

### Enable AI matching

Without a key the app runs rule-based, and the sidebar says so. To use a model, set one of these in `backend/.env` and restart the backend:

| Provider | Settings | Default model |
|---|---|---|
| Claude | `ANTHROPIC_API_KEY=...` | `claude-opus-5-5` (`ANTHROPIC_MODEL`) |
| OpenAI | `AI_PROVIDER=openai` and `OPENAI_API_KEY=...` | `gpt-5.5` (`OPENAI_MODEL`) |
| Gemini | `AI_PROVIDER=gemini` and `GEMINI_API_KEY=...` | `gemini-3.8-flash` (`GEMINI_MODEL`) |

Both providers get the same prompt and the same shortlist, and their answers pass the same Item Master checks. If the provider is unavailable, a line falls back to rule scoring and is forced to manual review. For Claude, server-side refusal fallback is on.

## How matching works

Accuracy against real engineer-mapped BOQs, and what changed, is in [docs/MATCHING_IMPROVEMENTS.md](docs/MATCHING_IMPROVEMENTS.md). Re-run it with `python scripts/evaluate_real.py --item-master <master.xlsx> --boq <mapped.xlsm>`.


1. **Understand.** Each sales line is combined with its parent sections to extract make, model, size, capacity, material and activities, then split into scope items (for example pipe supply, pipe installation, insulation).
2. **Recall.** The knowledge base is searched for similar verified descriptions. A past description counts only when its model, capacity, size, material and equipment type are compatible with the line.
3. **Filter.** Each scope item searches only the FAISS index for its Cost Sheet Type. Records are filed under the type verified BOQs give them, so an item the Item Master lists as Lowside but verified BOQs use as Highside is found.
4. **Retrieve.** Word and character TF-IDF blended with LSA embeddings. Exact model hits and components used for similar verified descriptions always make the shortlist. Set `EMBEDDING_BACKEND=sentence-transformers` for neural embeddings.
5. **Score.** A wrong size, material, model, make or capacity removes a candidate regardless of wording or history. Verified use for a compatible description adds weight and, when strong, decides among compatible items.
6. **Decide.** The AI model chooses from the shortlist and the verified examples with a Pydantic-validated answer, or the rule engine picks the top score. Components that similar verified BOQs consistently include (an installation item for an equipment line, say) are suggested for review.
7. **Scope check.** A line that looks like Lowside or other work (by verified examples, the Item Master, or the AI) is flagged `Review – outside Highside scope` and gets no automatic components.
8. **Validate and classify.** Every Item No. is re-read from the master; anything unknown is discarded. The Cost Sheet Type follows the priority below, and the Item Master's value is kept beside it.

### Knowledge base and classification priority

Add completed, verified BOQs on the **Knowledge base** page: upload files (several at once, `.xlsx` or `.xlsm`, any layout) or **scan a folder** and all its subfolders. Processing starts automatically. Each file's parent descriptions with their components, Item Numbers and Cost Sheet Types are extracted with their source file, folder, sheet and rows, stored in the database and indexed. Components of the enabled types (all four by default) are knowledge; overheads and other types are kept as out-of-scope evidence. Which stored mappings are in scope follows `ENABLED_COST_SHEET_TYPES` at every start (`knowledge.rescope`), so enabling or disabling a type never needs re-ingestion. A file counts as learned only when its status is **Ingested** or **Partially ingested**. Identical files are refused or marked **Duplicate**; rescanning a folder only processes new or changed files. Files can be searched, viewed, retried, reprocessed, replaced or removed. See [docs/INGESTION_GUIDE.md](docs/INGESTION_GUIDE.md).

Cost Sheet Type priority, highest first:

1. Verified historical BOQs (the closest technical context first; disagreement is flagged for review).
2. Corrections and approvals made in this app's review (stored as feedback after every review action).
3. The Item Master record.
4. AI or rule inference.

Item Numbers always come from the Item Master. Each suggestion keeps the Item Master type, the recommended type, how it was decided, and the verified examples behind it.

### Engineering checks, confidence and auto-approval

- **Hard checks (reject, whatever the score):** a different model, make, equipment type, indoor/outdoor side, refrigerant, material, capacity, cable size, core or gauge; a **diameter that is not exactly the line's** (inch sizes match their mm equivalents: 5/8" = 15.88 mm, 1-1/8" = 28.58 mm; 20 mm never matches 25 mm); a **wall or insulation thickness** that differs ("13 MM THICK" is a thickness, never a diameter); and the wrong **piping service** (refrigerant, drain or water: copper is never drain piping, PVC never refrigerant piping). Verified historical descriptions with another size, thickness or service are not used as evidence.
- **Cost Sheet Type in context:** verified BOQs, then approved corrections, then the Item Master. A record whose own wording is installation work but which the Item Master files under a supply type ("FIXING CPVC DRAIN PIPE 25 MM" under Lowside Supply) is treated as the same group's installation type for the mapping (shown as *Corrected from function*), keeps the Item Master value alongside, and always goes to review. The Item Master itself is never changed.
- **Confidence is built from evidence** (`app/services/ai_matching/confidence.py`), never taken from the AI's own percentage (that is recorded only): technical requirements verified on the component, match quality, distinctness from the next candidate, verified historical use, and earlier approvals of the same line, minus unresolved concerns. Each factor is stored with the mapping and shown on the review screen.
- **Add every match (default):** every component that passes the hard checks is added straight away, with no review queue; anything that would have needed a second look is kept as a *Check:* note on it. A match with confidence below `ADD_MIN_CONFIDENCE` (45) is not added: the line keeps it as the closest candidate and is listed as unmatched. Everything is checked and corrected in the final BOQ review before export. Turn it off per run (Mapping, Advanced settings) or with `ADD_ALL_MATCHES=false` to use the evidence threshold below instead.
- **Refrigerant pairs:** a piping line stating two diameters under a gas/liquid heading ("41.3 mm dia 19.1 mm dia") gets two pipes, the larger as the gas line and the smaller as the liquid line, as verified BOQs map it. Adhesive, glass cloth, tape and similar finishing materials in a description are workmanship, not separate components.
- **Auto-approval (when "add every match" is off):** a component is approved without a human only when no hard check fails, every size, thickness, material, model and capacity the line states is verified on it, nothing is uncertain (no equal alternative, disputed or wording-based Cost Sheet Type, AI review request, unnamed/inferred component, data flag), and its confidence reaches the run's threshold (default 85). Settings: `AUTO_APPROVE_ENABLED`, `AUTO_APPROVE_THRESHOLD`, `CONFIDENCE_WEIGHTS_JSON` (calibration); each run can change the first two (Mapping, Advanced settings).
- **Review:** the **exceptions queue** lists only lines with a component that needs a decision or a gap, each with the reason. The **final BOQ review** lists every component (auto-approved, approved by hand, changed), with replace, add, remove, Cost Sheet Type correction, re-match, confirm and undo approval. Only approved components are exported.
- **Learning:** only engineers' decisions become feedback and precedent. An auto-approval is learnt only once an engineer confirms it (Confirm, or Confirm line), so the engine never confirms itself. Every auto-approval, confirmation, undo and correction is in the audit history.

Items with data problems or low confidence get status `review` and must be approved one by one; **Approve all pending** skips them.

## Export safety

- Uploads are stored in a new folder, and the writer refuses to overwrite its source file.
- Approved components are inserted directly below their BOQ item and highlighted yellow across the row. Sales BOM template: the template's own columns. Other BOQs: the description column holds the component description, and existing `Cost Sheet Type` / `Component Item No.` columns are used or, if missing, added to the right of the data.
- Every component row carries its parent item's **quantity** and unit, copied as the number it is (never multiplied, summed or recalculated) into the column the layout detected as the quantity, found from its header and not by position, including the "Total" sub-column of a split quantity. Template: Billable Qty. The parent's **unit** is copied too, as written, into the detected unit column. Nothing else is copied (rate, amount and other columns stay blank), and the cells keep the parent's formatting. A re-read of an exported file still sees these rows as components (a row repeating its parent's quantity and unit with no serial number of its own).
- Inserting rows moves every reference the way Excel's Insert Row does: formulas on all sheets, totals, defined names, merged cells, conditional formats, validations, hyperlinks, tables, comments, drawings and charts.
- Item Numbers and descriptions are re-read from the Item Master at export time; the Cost Sheet Type is the reviewed one. Only approved components are written.
- Each export is verified before download: macro hash, every original row at its new position, every inserted row against the master, the run's Cost Sheet Types and its parent's quantity and unit, and sheet protection, validations, drawing and filter. A failure blocks the download.
- `calcChain.xml` is removed and full recalculation is set, so Excel rebuilds the Summary totals on open.

## Tests and evaluation

```bash
cd backend
pytest
python scripts/evaluate.py --sample-dir ../sample_data --out ../docs/EVALUATION.md
```

Regenerate the samples from the originals, which are only read:

```bash
python scripts/generate_samples.py --boq "<BOQ.xlsm>" --item-master "<ITEM MASTER.xlsx>" --out ../sample_data
```

### Excluded brands (Daikin)

Daikin components are never suggested, selected, replaced in, approved or exported, whatever their similarity score, historical frequency or confidence. One rule (`app/services/item_master/exclusions.py`, setting `EXCLUDED_BRANDS`, default `Daikin`) stamps each Item Master record, and every step reads that stamp:

- **What counts as Daikin:** a record that names the brand in *any* column (Item Brief, Description, Family, Make, Model...), plus records that carry a Daikin model series without ever saying the name (`REFNET KHRP…`, `FILTER CHAMBER FOR DUCTABLE FXMQ…`, `EKEXV…` valve kits). A series is learned from the records that do name the brand, and dropped if a record naming another brand uses it. `EXCLUDED_MODEL_PREFIXES` adds series the master doesn't reveal.
- **Where it is enforced (backend):** the search indexes (Item Master and vector search) never contain excluded records; verified history and approved reviews are ignored for them; the AI is never shown them and anything it names is discarded; validation drops any that slip through; manual add and replace refuse them (400) and the replacement search hides them; approving, bulk-approving and re-typing an existing excluded suggestion is refused (409); re-mapping drops excluded components even if approved; a revision does not carry them forward; and export is blocked, and re-verified after writing, if any is present.
- **Nothing is deleted or changed:** records stay in the Item Master, the database and every historical BOQ, findable by Item No. and shown on the review screen as *Excluded*. Existing suggestions are marked, not removed: an engineer removes or replaces them.
- **A line that names a Daikin model** gets a note saying the model exists only as an excluded component; an eligible non-Daikin alternative is suggested only if the usual matching finds one, and otherwise the line is left unmatched for review.
- The general test suite runs with the rule off (its fixtures are Daikin records and it tests brand-independent mechanics); `tests/test_exclusion.py` runs with it on.

### Highside and Lowside

All four Cost Sheet Types run through the one engine: Highside Supply, Highside Installation, Lowside Supply and Lowside Installation. Each run chooses which of them to map (Run mapping, Cost Sheet Types).

- **A Sales BOM row maps to its own type.** In verified BOQs 97.5% of components carry their parent row's type, even when the row is worded "supply and installation" (the installation is its own row). So a typed row gets components of that type only.
- **A client BOQ line (no type) is read from its wording.** Supply and/or installation come from words such as supply, providing, installation, fixing, laying, erection. The line's main item stays in the group (Highside or Lowside) that fits the line as a whole; a separately named item ("... along with PVC drain tee 75 mm") may come from the other group when it fits there clearly better, so one line can need both.
- **The company's boundary, learned from verified BOQs, is not the textbook one.** Highside is the packaged equipment itself (VRV/VRF and split indoor and outdoor units, refnet joints, gas charging). Copper refrigerant piping, drains, cables and trays, insulation, ducting, grilles, dampers, AHUs/FCUs, chilled-water piping, valves, controls, supports and testing are Lowside in 80-96% of verified uses. The AI prompt states this, and verified evidence outranks it.
- **Classification priority is unchanged** (verified BOQs, then approved corrections, then the Item Master): it is type-agnostic, so it already corrects Item Master records filed under the wrong side (for example drain pumps and drip trays filed as Highside but used as Lowside Supply) and flags items whose verified uses disagree.
- **A run that maps only Highside** keeps the previous behaviour: lines that look like Lowside work are flagged for review, never given components.
- **Lowside Installation is limited by the Item Master.** 95% of verified Lowside Installation mappings (and nearly all Highside Installation ones) use `IN-` installation codes; the Item Master has only `CO-` codes, so those cannot be suggested until an installation master is loaded. Suggestions for installation are reported as gaps rather than filled with a supply item.

## Extending scope

`ENABLED_COST_SHEET_TYPES` lists the types the app maps (all four by default). Types not yet in `app/core/cost_sheets.py` need one line there.

## Known limits

- No login: every action is recorded against one `local` user. Add authentication before wider rollout.
- Jobs run in an in-process thread pool. A restart marks running jobs as failed; they are not resumed.
- The knowledge index is rebuilt in memory from the database when the knowledge changes (embeddings are not persisted). Historical BOQs uploaded before any Item Master are reprocessed automatically when one becomes ready.
- Confidence weights and the auto-approval threshold are starting values; calibrate them (`CONFIDENCE_WEIGHTS_JSON`, `AUTO_APPROVE_THRESHOLD`) against engineer-verified results before relying on auto-approval at scale.
- `sample_data/ground_truth.json` was written by the developer, not verified by an engineer.
