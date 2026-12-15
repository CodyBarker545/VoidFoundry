# Pawns of Divinity integration inventory

Default project D:\SoftwareEng\Game. Verified project.godot name PawnsOfDivinity. The parent Git branch was main with an origin remote and existing uncommitted work. AGENTS.md at the game root is the tracked instruction file. Read Docs/PROJECT_HANDOFF.md next. Consult Docs/GAME_DESIGN.md for rules, Docs/PROJECT_STATUS.md for current work and Docs/ROADMAP.md for open decisions. Preserve confirmed, provisional and unresolved distinctions.

| Area | Evidence and integration rule |
|---|---|
| Logic | Scripts/Core contains Abilities, Characters, Classes, Combat, Economy, Equipment, Gameplay, Neutral, Statuses, Terrain and Turns. Core and sessions decide gameplay. Scripts/Gameplay contains Battlefield, Levels, Movement and Units. |
| Godot | Godot .NET 4.7.2, project.godot and Scenes/CliffsideArenaHollowCourt.tscn. Use authored gameplay data, never infer traversability from visuals. |
| Models | Assets/Characters and SourceAssets/characters including hooded_assassin and goblin. Source examples include Goblin.blend and GoblinRig.blend. Some binaries are ignored by Git. Preserve source and UID files. |
| Animation | Assets/Animations contains Cinematic, Court and Mixamo. SourceAssets/Animations and Tools/BakeMixamoAnimations.py support the pipeline. Read Docs/ANIMATION_PIPELINE.md. |
| Presentation | Assets/Shaders/Creek.gdshader, RangeZone.gdshader and Scenes/Assets/Levels/GoldMine/Portal/MineRunoff.gdshader. Docs/VFX_PIPELINE.md describes WorldEffects.gd, crystal effects and ward lights. Effects mirror authoritative state. |
| Tooling | Docs/DEVELOPMENT_TOOLS.md identifies Blender 5.2 LTS and Godot .NET 4.7.2. Both documented executable paths exist. Codex MCP entries include blender, godot and node_repl. Game .mcp.json declares godot. No live MCP operation was performed. Assets/Meshy contains generated GLBs and textures. Meshy API access is unverified and paid generation needs approval. |
| Validation | PawnsOfDivinity.sln references the net8.0 game project and Tests/PawnsOfDivinity.Tests/PawnsOfDivinity.Tests.csproj. xUnit is the game test framework. Reviewed scoped tool scans and game test paths. Keep new validators scoped to game paths. |

## Game commands for future authorized work only
Run at the game root. These are documented commands, not Phase 1 test results.

~~~powershell
dotnet build PawnsOfDivinity.sln
dotnet test Tests/PawnsOfDivinity.Tests/PawnsOfDivinity.Tests.csproj -m:1
$godot = 'D:\Downloads\Godot_v4.7.2-stable_mono_win64\Godot_v4.7.2-stable_mono_win64\Godot_v4.7.2-stable_mono_win64_console.exe'
& $godot --path . -- --beta-smoke-test
~~~

Void Foundry now lives in a sibling directory. No Foundry-specific exclusions are required by the game. No game logic, rendering or asset changes are part of this migration.
