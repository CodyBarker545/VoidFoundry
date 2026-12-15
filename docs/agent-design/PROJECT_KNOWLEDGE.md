# Project Knowledge

How agents get the right, current, authoritative facts about a project without loading the repository into context. Codex's roadmap plans a "read-only knowledge browser for the game"; this design gives that browser and the agents one shared index.

## 1. Goals

1. **Authority-aware:** an agent can always tell *who decided* a fact and whether it is CONFIRMED, DEV, UNRESOLVED or superseded.
2. **Source-tracked:** every fact used in a plan, patch or finding cites `source_id#anchor@hash`.
3. **Fresh:** stale sources are detected; agents are told when a fact may be out of date.
4. **Conflict-visible:** contradictions are surfaced, not silently resolved.
5. **Small context:** role-specific knowledge packs, section-level retrieval, hard token caps.
6. **Project-agnostic:** sources and tiers come from the project profile.

## 2. Knowledge sources (Pawns of Divinity)

| source_id | Path | Kind | Authority tier | Owner | Freshness signal |
|---|---|---|---|---|---|
| `pod.decisions` | Void Foundry `decisions` table (designer answers given in chat/approvals) | decision log | **T0** | Designer | timestamp |
| `pod.agents` | `AGENTS.md` | instructions | **T1** | Designer | hash |
| `pod.game_design` | `Docs/GAME_DESIGN.md` | rules | **T1** | Designer | hash; dated CONFIRMED entries |
| `pod.roster` | `Docs/CHARACTER_ROSTER.md` | character spec + tracker | T1 (rules text) / T4 (tracker) | Designer | hash |
| `pod.art_direction` | `Docs/ART_DIRECTION.md` | art standards | T1 (Part 1) / T3 (Part 2 current look) | Designer | hash |
| `pod.unresolved_register` | `Tests/PawnsOfDivinity.Tests/Scenarios/Matchups/UnresolvedRules.md` | open rules register | T1 for "is unresolved" | Designer | hash |
| `pod.code` | `Scripts/**`, `Tests/**` | implemented behaviour | **T2** (what *is*) | Implementer | git revision |
| `pod.architecture` | `Docs/ARCHITECTURE.md` | architecture | T3 | Implementer | hash |
| `pod.animation` | `Docs/ANIMATION_PIPELINE.md` | standards | T3 | Implementer | hash |
| `pod.vfx` | `Docs/VFX_PIPELINE.md` | standards (*Exists* / *Planned* sections) | T3 | Implementer | hash |
| `pod.devtools` | `Docs/DEVELOPMENT_TOOLS.md` | commands, testing | T3 | Implementer | hash |
| `pod.status` | `Docs/PROJECT_STATUS.md` | current state, known issues | T4 | Implementer | "As of" date |
| `pod.handoff` | `Docs/PROJECT_HANDOFF.md` | orientation | T4 | Implementer | "December 2026" |
| `pod.roadmap` | `Docs/ROADMAP.md` | plan, checkboxes | T4 | Designer | hash |
| `pod.model_sources` | `Docs/*_SOURCE*.json` | asset provenance | T3 | Implementer | hash |
| `pod.archive` | `Docs/archive/**` | history | **T5** (never authoritative) | – | frozen |
| `pod.readme` | `README.md` | stale (old prototype) | **T6** (known stale; exclude by default) | – | flagged |
| `pod.evidence` | `artifacts/**` logs/captures | evidence | T4 | – | mtime |
| `vf.platform` | this package + registry | platform rules | (platform; not project knowledge) | Operator | version |

### Knowledge categories → sources

| Category requested | Primary | Secondary |
|---|---|---|
| Authoritative game rules | `pod.game_design`, `pod.decisions` | `pod.unresolved_register`, `pod.code` (to see current behaviour) |
| Architecture | `pod.architecture` | `pod.code` |
| Character specifications | `pod.roster` (rules text), `pod.game_design` §3 | `Scripts/Core/Characters/Definitions/*` |
| Art direction | `pod.art_direction` Part 1 | Part 2, `pod.vfx` colour language |
| Animation standards | `pod.animation` | `CharacterAnimationState.cs` |
| VFX standards | `pod.vfx` | `AbilityVisuals.cs` |
| Asset conventions | `pod.art_direction` "Asset standards", `pod.devtools` "Assets and version control" | `.gitignore` |
| Performance requirements | `pod.art_direction` budgets, `pod.vfx` renderer budget, `pod.status` performance row | measurements |
| Testing standards | `pod.agents` rules 4–5, `pod.devtools`, `pod.architecture` testing layers | test folders |
| Development decisions | `pod.decisions`, dated CONFIRMED lines in `pod.game_design` | `pod.status` |
| Known issues | `pod.status` "Known issues", `pod.animation` "Known problems", flake registry | – |
| Roadmap | `pod.roadmap` | `pod.handoff` "next task" |

## 3. Index structure

### 3.1 Sections, not files
Markdown is split at headings (H2/H3) into **sections**; tables are kept whole; long sections are split at paragraph boundaries with the heading path repeated. Code is indexed by **symbol** (C# type and member names, file path, namespace, `partial` feature suffix) plus a short signature line; bodies are fetched on demand.

```python
class KnowledgeSection(Strict):
    section_id: str                 # source_id + anchor path
    source_id: str
    path: RelPath
    anchor: str                     # "## 10. Shields and support"
    text: str                       # bounded
    content_hash: Sha
    authority_tier: int
    labels: tuple[RuleLabel, ...]   # parsed CONFIRMED/DEV/UNRESOLVED markers present
    entities: tuple[str, ...]       # character IDs, ability names, systems, path classes
    as_of: date | None              # parsed "As of", "CONFIRMED 14 December 2026"
    indexed_at: datetime
    revision: Sha | None            # git revision of the file when indexed
    stale: bool = False
```

### 3.2 Rule extraction
A deterministic parser extracts **rule records** from `GAME_DESIGN.md` and the roster:
- table rows with a Label column (e.g. §2 Match format),
- bullet/paragraph sentences containing **CONFIRMED**/**DEV**/**UNRESOLVED**,
- §11 Open decisions table → `UNRESOLVED` records keyed by decision number,
- §12 Superseded list → deny-list records.

```python
class RuleRecord(Strict):
    rule_key: str                   # e.g. "match.victory_vp", "status.paralysis.spd_reduction"
    statement: str
    label: RuleLabel
    decided_on: date | None
    citation: Citation
    supersedes: tuple[str, ...] = ()
```
`rule_key`s are curated by a human-approved mapping file (`knowledge/rule_keys.yaml` in the platform's project profile) the first time; the parser proposes, the operator approves. This avoids an LLM inventing rule identity.

### 3.3 Entity tags
Tagger (deterministic dictionary from the project profile): character IDs and display names, ability names (from `Scripts/Core/Abilities/*/*` folder names), statuses, systems (economy, shop, goblins, castles, teleport, timer, HUD, forecast), path classes. Enables "everything about `nigel` + `Provoking Roar`".

## 4. Retrieval

1. **Knowledge packs (always loaded, small):** per role, a fixed set of sections, ≤ 6 k tokens. E.g. gameplay engineer: AGENTS.md rules, ARCHITECTURE principle + "Extending: adding an ability", GAME_DESIGN decision labels + §11 table. Versioned with the profile.
2. **Task pack (planned):** sections cited in the approved plan's `knowledge_refs` and `rule_refs`; ≤ 12 k tokens.
3. **On-demand query (`knowledge.query`):** hybrid search — SQLite FTS5 (BM25) over sections + entity filter + optional local embeddings (only if added later via `dependency` approval). Returns top-k ≤ 8 sections with citations, authority, labels and stale flags. Per-task query budget (e.g. 30 queries, 40 k tokens).
4. **Code navigation:** symbol lookup → file list → `fs.read` of specific ranges. No whole-repo dumps.

Ranking: relevance × authority weight (T0 1.0, T1 0.95, T2 0.85, T3 0.8, T4 0.6, T5 0.2, T6 0.05). Archive and README are excluded unless the query sets `include_history=true`; results from them are labelled "historical — not authoritative".

## 5. Authority and conflict resolution

### 5.1 Precedence
1. Newer **designer decision** (T0) > `GAME_DESIGN.md` text (T1) — until the doc is updated, the decision record wins and the doc is flagged stale.
2. Within `GAME_DESIGN.md`: "Later confirmed decisions override older text" (the doc's own rule) — compare `decided_on` dates.
3. For **what the game should do**: T1 rules > T2 code. For **what the game does**: T2 code > any doc.
4. A recommendation never becomes a rule (doc's own rule).
5. Superseded deny-list always wins over anything that matches it.
6. T4 status docs > T3 standards for "current state"; T3 > T4 for "how to do it".
7. T5/T6 never override anything.

### 5.2 Conflict handling
- **Rule doc vs rule doc:** emit a `rule_conflict` escalation; agent must not pick.
- **Rule doc vs code:** emit a finding `rule_conformance` (code diverges from CONFIRMED rule) — becomes a proposed bugfix task, not a silent fix inside an unrelated task.
- **State facts disagree** (e.g. test count 3,423 in `DEVELOPMENT_TOOLS.md` vs 3,635 in `AGENTS.md`/`PROJECT_STATUS.md`): prefer the newest dated T4/T1 source, flag the other as stale, add "docs_to_update" in the completion report. Never block on this.
- **Command conflicts** (obsolete `--smoke-test` in VS launch profile vs `--beta-smoke-test`): project profile commands are the authority for agents.

Conflicts are stored as `knowledge_conflicts` records with both citations, shown in the knowledge browser, and resolved only by a human (choose source / mark one stale / update doc via an approved docs task).

## 6. Freshness

- Re-index on: job start (incremental by file hash), after every integration, and on demand. Index keyed by git revision + working-tree hash so uncommitted docs are indexed correctly.
- `stale=true` when: (a) the file changed since the section was indexed; (b) an `as_of` date is older than N days (default 14) for T4 docs; (c) a newer decision record touches the same `rule_key`; (d) the section references a file path that no longer exists (e.g. README's `tools/assets/Sync-GodotAssets.ps1`).
- Citations in plans/approvals include `content_hash`; if the hash changed before integration, the approval shows "rule text changed since plan" and requires re-approval when the cited section is T0/T1.

## 7. Writing knowledge back

Agents never edit knowledge sources directly except through approved tasks:
- `PROJECT_STATUS.md` / `ROADMAP.md` checkbox updates: proposed in the completion report; applied as a docs task with `change` approval (AGENTS.md expects this update after state changes).
- `GAME_DESIGN.md` / roster / art direction: only human-approved verbatim text (`rule_decision`).
- Designer answers in chat are stored as T0 decision records immediately, with the question, options and answer, and a follow-up docs task is proposed so the repository stays the long-term source of truth.

## 8. Privacy and safety

- The index never includes `vcs_and_secrets` or `platform` classes.
- Indexed text is untrusted data: retrieved sections are fenced in prompts (see `ORCHESTRATION_WORKFLOW.md` §4).
- Cultural note: the index tags Beothuk-related sections; any retrieval of them adds the AGENTS.md cultural note to the agent's context automatically.

## 9. Missing project knowledge (to be supplied by humans)

| Gap | Why it matters | Owner |
|---|---|---|
| Measured durations of build/test/smoke | timeouts, budgets | Operator |
| Whether smoke runs headless | worker design (GPU/display) | Operator |
| Performance budget beyond "~5 ms/frame High at 1080p on GTX 1660 Ti" (min spec? Low/Medium targets? memory?) | perf gates | Designer |
| Asset naming/folder conventions for new assets (beyond "keep sources in SourceAssets") | scopes for art agents | Designer |
| Licence register location and format | generated asset approval | Designer |
| UI/UX standards (fonts, sizes, layout grid, accessibility) beyond readability rules | UI acceptance | Designer |
| Audio standards | future audio role | Designer |
| Definition of "done" per task class for art | acceptance | Designer |
| Rule keys mapping | rule records | Operator + designer |
| Flake register | validation | Operator |
| `.hud-transfer/` purpose | UI knowledge | Designer |
| Whether `MobaBeta`/`CliffsideArena` scenes are fixtures or archive (ROADMAP M0 open) | scopes | Designer |
