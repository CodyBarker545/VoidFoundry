# Game Development Workflows

Eight worked orchestration plans for Pawns of Divinity. Each shows the participating agents, the dependency graph, tools, validation and the human approval checkpoints (**⛔ H**). The project-profile command IDs are in `GUARDRAIL_POLICIES.md` §5.

Notation: `A → B` means B depends on A's verified artifact. Every implementation task implicitly includes: patch gate → validation profile → independent review → correction loop (≤ 3) (`SELF_CORRECTION.md`).

Common validation profiles:

| Profile | Commands |
|---|---|
| `gameplay` | `build`, `test.full`, `godot.smoke`, test-integrity, rule-ref gate |
| `presentation` | `build`, `test.full`, `godot.smoke`, relevant `godot.capture.*` |
| `art_env` | `godot.export_layout` (must equal base), `godot.smoke`, `godot.review.battlefield`, captures |
| `art_char` | `godot.anim.verify`, `godot.gallery.verify`, `godot.smoke`, captures |
| `vfx` | `build`, `test.full`, `godot.smoke`, `godot.gallery.verify`, captures at Low/Medium/High |

---

## W1. Implementing a character ability

**Example request:** "Make Nigel's Brutal Knockback usable in the Hollow Court match."
**Verified context:** the ability exists and is unit-tested in Core (`Scripts/Core/Abilities/Nigel/BrutalKnockback/`). It is not exposed in the match (`CHARACTER_ROSTER.md`). Open decision #12, "Brutal Knockback blocked pushes and map edges", is UNRESOLVED. `ARCHITECTURE.md` "Extending: adding an ability" defines the pattern.

```
orchestrator: interpret → CLARIFY (decision #12 UNRESOLVED; also: does Nigel get two actives in the match, or does this replace Provoking Roar?)
      │  designer answers / chooses "reject unresolved cases" ⛔ H rule_decision
      ▼
engineering_lead: TechnicalDesign (session partial MobaHotseatSession.Knockback.cs, battlefield partial, tests, smoke extension)
      ▼ ⛔ H plan
gameplay_engineer: session CanUse/Preview/Execute + xUnit (Levels/MobaNigelKnockbackTests.cs) + smoke step
      ├──────────────► ui_engineer: ability button, targeting highlights from Preview, forecast text
      │                     (lease: MobaBetaBattlefield.Knockback.cs, HUD files)
      ├──────────────► animation_engineer: map existing Nigel clip/cue to the cast (no new clip unless the brief asks)
      └──────────────► vfx_engineer: Priority A "impact + collision dust" from the forced-movement result
                                 ▼
code_reviewer (all patches) · qa_engineer (smoke + manual-play checklist) · security_reviewer (sampled)
                                 ▼
art_director: captures review (readability of push preview)
                                 ▼ ⛔ H change (one approval per patch or bundled) → integrate → post-integration validation
orchestrator: CompletionReport (+ proposed PROJECT_STATUS.md/ROADMAP.md updates)
```

- **Tools:** `fs.*`, `knowledge.query`, `cmd.build`, `cmd.test`, `godot.smoke`, `godot.capture.*`.
- **Validation:** `gameplay` for session; `presentation` for UI/anim/VFX; the rule-ref gate requires CONFIRMED/DEV refs for every behaviour; blocked-push/map-edge cases return the `Unresolved` rejection, with tests asserting it.
- **Approvals:** rule decision, plan, change. The scene is touched only when a new node is required (lease + layout invariant).

## W2. Creating and integrating a character animation

**Example request:** "Add a Block / shield reaction for the Gravebound Colossus." (This is item 2 of "Next animation work" in `ANIMATION_PIPELINE.md`. The state contract says Block "needs authoring".)

```
orchestrator → CLARIFY: is Block triggered by a gameplay event that exists? (No block rule exists in GAME_DESIGN → presentation-only reaction
               to an existing result, e.g. a hit absorbed by shield/DEF; designer confirms trigger) ⛔ H rule_decision if a new trigger is implied
art_director: ArtBrief (pose read at tactical distance, timing, shield silhouette)
      ▼ ⛔ H plan
animation_engineer: author/bake clip via allowlisted Tools/BakeCourtActions.py → pack via PackCourtActions.gd
                    → add state mapping in CharacterAnimationState + tests (filter CharacterAnimationState)
      ▼
qa_engineer: godot.anim.verify, godot.gallery.verify, smoke
code_reviewer: no fixture transform tracks; presentation doesn't wait on clip for outcomes
art_director: review captures artifacts/animation_Block.png (both teams)
      ▼ ⛔ H change (+ ⛔ H protected_resource if a packed cinematic scene is overwritten)
```

- **Protected:** `.blend` sources are read-only. If the source rig must change, escalate to the human, who edits it in Blender.
- **Risk:** `Tools/BakeCourtActions.py` rebakes all five rigs. The animation engineer must restrict it to one character or request a protected-resource approval. **[A]** Per-character filtering is documented for `BakeMixamoAnimations.py` (`--character`) but not confirmed for `BakeCourtActions.py`.

## W3. Creating combat VFX

**Example request:** "Add physical hit spark, magic hit burst and miss whiff" (Priority A, `VFX_PIPELINE.md`).

```
engineering_lead: decide whether to introduce EffectDirector/EffectLibrary now (architecture change) ⛔ H architecture
art_director: ArtBrief (team-neutral, small, ≤256² textures, additive, colour language)
      ▼ ⛔ H plan
vfx_engineer: EffectLibrary entries + effect scenes + director subscription to AttackResolved at Impact cue
              + xUnit: event→effect mapping; reconciliation; no effect without result
      ▼
performance_engineer: frame time Low/Medium/High, overview + close combat views; flag > 0.5 ms
code_reviewer: effects never mutate state; no gameplay waits on particles
qa_engineer: smoke (no orphaned nodes after Reset), gallery verify
art_director: captures, readability (grid, units, HP bars not hidden)
      ▼ ⛔ H change
```

## W4. Modifying a battlefield environment

**Example request:** "Add weathered banners to the Red forward castle pillars."

```
art_director: ArtBrief (Forgebound Ridge identity, no change to gate widths or sight blockers, budget)
      ▼ ⛔ H plan (⛔ H paid_service if Meshy generation is proposed)
environment_artist: new decorative mesh/material under Assets/Levels/...; add decoration nodes to the entry scene
                    (lease on entry_scene; decoration subtree only)
      ▼
deterministic: godot.export_layout must equal base (GP-PROT-8) · smoke · ReviewBattlefield captures
performance_engineer: frame time at stationary overview (baseline ≈5 ms High)
art_director: review captures from the default tactical view, both teams' perspectives
      ▼ ⛔ H change (+ ⛔ H protected_resource for any overwritten binary or a landscape re-bake)
```

- **Never:** rerun `Tools/Build*Stage30*` builders; change `Routes/tree_cover` or `BetaLevelElement` tags; add collision.

## W5. Fixing a gameplay regression

**Example request:** "Since yesterday a counterattack happens after Brutal Knockback; that shouldn't be possible."
**Rule:** "No counters to AoE, delayed attacks or Brutal Knockback" (CONFIRMED, `GAME_DESIGN.md` §5).

```
qa_engineer: reproduce → write a failing xUnit test (test_authoring task; scope: new test only) → confirm it fails on base, cite rule
      ▼ (failing test is the oracle; it is locked: implementer may not modify it)
engineering_lead (optional for small fixes): locate cause (git.read log/blame on CombatExchangeResolver, executors)
      ▼ ⛔ H plan (lightweight: auto-generated for bugfix with a cited CONFIRMED rule)
gameplay_engineer: minimal fix in core; no other behaviour change
      ▼
validation: gameplay profile; the locked test must now pass; full suite ≥ baseline
code_reviewer: root cause actually addressed (not special-cased); no test edits
      ▼ ⛔ H change
```

- If the investigation shows the doc and code disagree on an UNRESOLVED edge case, the job stops with a designer question.

## W6. Updating the combat UI

**Example request:** "Show status icons and cooldown readiness in the unit panel" (ROADMAP M1).

```
engineering_lead: is the data exposed by MobaHudPresentation.Capture? if not, a small session task first
art_director: ArtBrief (icons paired with shape/text; colour-blind safe; status colours)
      ▼ ⛔ H plan
[gameplay_engineer: expose read-only status/cooldown view data + tests]   (only if needed)
      ▼
ui_engineer: icons + panel layout in MobaTacticalHud/MobaHudPresentation; view-model tests; --capture-hud
      ▼
code_reviewer: UI computes nothing (durations come from session)
art_director: readability review on captures
qa_engineer: smoke + hover card unchanged behaviour
      ▼ ⛔ H change
```

## W7. Creating a new character

**Example request:** "Add a seventh character."
The roster is designer-owned. `GAME_DESIGN.md` confirms six characters and a 5v5 draft from the roster of six. A seventh character changes CONFIRMED rules, so agents cannot invent its stats, weapon, abilities, lore or look.

```
orchestrator: CLARIFY → requires a designer character spec (ID, name, role, 8 stats, weapon + Power + range,
              2 actives + 1 passive with full rules, VFX/animation intent, cultural considerations)
              Agents may provide a *blank template* and *consistency checks* (e.g. ID format, stat names), not content.
      ▼ ⛔ H rule_decision (designer supplies spec; GAME_DESIGN.md + CHARACTER_ROSTER.md updated verbatim)
engineering_lead: TechnicalDesign (definition, ability folders, registry, tests, match exposure)
art_director: character ArtBrief from designer's visual intent ⛔ H (art direction sign-off)
      ▼ ⛔ H plan (multi-stage; usually split into several jobs)
Stage A  gameplay_engineer: CharacterDefinition + abilities in Core + xUnit (per ability)       [parallel per ability, disjoint folders]
Stage B  character_artist: model/texture/masks/props (⛔ H paid_service if generated) → animation_engineer: 5 base clips + signature
Stage C  gameplay_engineer + ui_engineer: match exposure (session partial, battlefield partial, HUD)
Stage D  vfx_engineer: signature effect(s)
Stage E  qa_engineer: matchup scenarios (Scenarios/Matchups), smoke; performance_engineer
each stage: review → ⛔ H change
```

## W8. Optimizing game performance

**Example request:** "Frame time is worse in the north jungle; investigate and fix."

```
performance_engineer (measure): baseline captures with fixed camera views, Low/Medium/High, N≥30 samples;
                                identify cost centres (scatter, lights, particles, Terrain3D, shaders)
      ▼ report → orchestrator proposes options with trade-offs
⛔ H plan (designer chooses: e.g. MultiMesh LOD/culling vs density reduction — the latter is an art decision → art_director)
environment_artist / vfx_engineer / ui_engineer (whoever owns the hot path): change
      ▼
performance_engineer (re-measure): same views and settings; median and p95 improvement; no regression elsewhere
art_director: visual parity check (captures before/after)
code_reviewer: correctness; quality-profile behaviour preserved
      ▼ ⛔ H change
```

- **[A]** No deterministic in-engine frame-time benchmark flag exists. A prerequisite task, approved separately, should add `--benchmark-frame-time` with fixed camera paths that writes CSV to `artifacts/`.

---

## Cross-workflow checklist (applied by the plan validator)

- [ ] Every gameplay behaviour cites a CONFIRMED or DEV rule; UNRESOLVED behaviour is rejected or escalated.
- [ ] Art passes keep `--export-authored-layout` unchanged.
- [ ] Presentation never decides outcomes (review category `authority_boundary`).
- [ ] New `.uid` files are allowed; existing ones are never edited.
- [ ] `.blend` and `SourceAssets/` are untouched.
- [ ] Test count ≥ baseline; no existing assertions changed without approval.
- [ ] Captures and logs go under `artifacts/voidfoundry/<task>/`.
- [ ] The completion report proposes `PROJECT_STATUS.md` / `ROADMAP.md` updates, and no new stage-report files in `Docs/`.
- [ ] Beothuk-related content sets `cultural_review_required` and gets human review.
