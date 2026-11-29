# 10. Skills

A **skill** is a folder with a `SKILL.md` file (frontmatter plus instructions) and optional helper files. The
agent sees an index of available skills in its system prompt and loads a skill's full text on demand with
`skill_view`. Skills are the main way to add capability without growing the core (root `AGENTS.md`,
"Footprint ladder").

Area rules: `skills/AGENTS.md`. Upstream long form: `website/docs/developer-guide/creating-skills.md`.

## 10.1 Where skills live

| Location | Meaning |
|---|---|
| `skills/` (repo) | Bundled skills, active by default, grouped by category |
| `optional-skills/` (repo) | Shipped but inactive; install with `hermes skills install official/<category>/<skill>` (`tools/skills_hub_official.py::OptionalSkillSource`) |
| `<HERMES_HOME>/skills/` | Runtime copies per profile; `tools/skills_sync.py` seeds and updates them from `skills/` with a hash manifest (`.bundled_manifest`) and skips skills the user customized |
| Extra roots | project, local, `skills.create_dir`, `skills.external_dirs` (order documented on `build_skills_system_prompt` in `agent/prompt_builder.py`) |
| Plugins | Plugins can contribute skill rows (`_plugin_skill_prompt_rows` in `agent/prompt_builder.py`) |

## 10.2 SKILL.md

Frontmatter fields (`skills/AGENTS.md`, `creating-skills.md`): `name`, `description`, `version`, `author`,
`license`, `platforms`, and under `metadata.hermes`: `tags`, `category`, `related_skills`, `config`,
`requires_toolsets`, `requires_tools`, `fallback_for_toolsets`, `fallback_for_tools`, `blueprint`
(schedule, deliver, prompt, no_agent for a cron blueprint). Also `required_environment_variables`. Authoring
rules are enforced by `tests/skills/test_authoring_standards.py` (for example a short description, a fixed
section order, helpers in `scripts/`, `references/` and `templates/`).

## 10.3 How a skill reaches the model

```mermaid
sequenceDiagram
    participant PB as prompt builder
    participant M as model
    participant ST as skills tools
    participant FS as HERMES_HOME/skills

    PB->>FS: scan skill roots (cached on file signatures)
    PB->>PB: filter by requires and fallback rules, compact categories
    PB-->>M: available_skills index in the volatile prompt tier
    M->>ST: skill_view(name)
    ST->>FS: read SKILL.md and listed files
    ST-->>M: full instructions as a tool result
    M->>M: follow the skill
    opt agent writes or patches a skill
        M->>ST: skill_manage(operations)
        ST->>FS: create, patch, write_file, delete
        ST-->>PB: next turn: skills index delta note, full rebuild at next compaction
    end
```

- The index is built by `agent/system_prompt.py::_skills_prompt`, which calls
  `agent/prompt_builder.py::build_skills_system_prompt`. It is empty when none of `skills_list`, `skill_view`,
  `skill_manage` is available, and empty in safe-worker mode.
- `skills.index_mode` (`agent/skill_index_focus.py`): `full` (default) or `usage`, which renders large,
  rarely opened categories (at least 20 skills, under 10 percent ever opened) as names only. No name is ever
  hidden. The coding posture adds its own compact categories.
- Tools (toolset `skills`): `skills_list` and `skill_view` in `tools/skills_tool.py`, `skill_manage` in
  `tools/skill_manager_tool.py` (an `operations` array: create, patch, edit, write_file, remove_file,
  delete). `skill_manage` is a sequential tool because later calls resolve against its result
  ([chapter 2](02-agent-turn-loop.md)).
- Pinned auto-load skills are part of the stable prompt tier (`_auto_load_parts`).
- A mid-session skill change does not rebuild the prompt; `agent/skills_index_delta.py` sends a one-shot note
  on the user-message channel ([chapter 3](03-prompt-construction.md)).

## 10.4 Skill slash commands

`agent/skill_commands.py` (shared by CLI and gateway) turns `/<skill-name> args` into a **user message** that
carries the skill content (`_build_skill_message`), so the system prompt stays untouched. Stacked
multi-skill invocations are supported, and `skills.config.<key>` values are injected
(`_inject_skill_config`).

## 10.5 Curator, usage and the hub

- **Usage tracking:** `tools/skill_usage.py` writes `<HERMES_HOME>/skills/.usage.json`.
- **Curator** (`agent/curator.py`, `hermes_cli/curator.py`): runs when the agent is idle, moves
  agent-created skills between active, stale and archived, never deletes (archives to
  `skills/.archive/`), leaves pinned skills alone, and can run a separate auxiliary agent that consolidates or
  patches skills through `skill_manage`. Config block `curator:`; CLI
  `hermes curator status | run | pause | resume | pin | unpin | archive | restore | prune | backup | rollback`.
- **Background review** (`agent/background_review.py`): after a turn, a separate fork may write to memory and
  skills (disabled for cron with `skip_background_review=True`). Diagnostics: `docs/background-review-trace.md`.
- **Skills hub:** `tools/skills_hub.py` with install, search and source adapters (`skills_hub_github.py`,
  `skills_hub_clawhub.py`, `skills_hub_skillssh.py`, `skills_hub_official.py`); security scanning in
  `tools/skills_guard.py`; CLI `hermes skills ...` and the `/skills` slash command.

## 10.6 Skills and cron

Cron jobs list skills in `skills`; they are loaded into the job prompt in order
(`cron/scheduler_prompt.py::_load_cron_skill_parts`). A skill's `metadata.hermes.blueprint` can describe a
ready-made scheduled job ([chapter 14](14-cron.md)).
