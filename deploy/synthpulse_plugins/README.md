# Canvas and Advanced Delegation for SynthPulse

Run from the root of a provisioned SynthPulse engine checkout on Linux. Use the
engine's Python environment and select the intended profile with `HERMES_HOME`.
Keep a private backup of that profile's config before deploying. Git and access
to the two upstream repositories are required for a fresh installation.

```sh
python -m deploy.synthpulse_plugins.install
python -m deploy.synthpulse_plugins.install --check
hermes delegation config --show
```

The installer fetches each plugin at the Git revision pinned in `install.py`.
It verifies the installed files and refuses to replace an unexpected tree or
conflicting model routes. Repeating an unchanged installation skips downloads
and config writes. The check loads the plugins and verifies the route schema
without launching a subagent or making a model request.

- **Hermes Canvas** uses 0xbyt4/hermes-canvas 0.1.0 with a manifest-only
  compatibility change tested on the SynthPulse 0.22.5 fork. Upstream requires
  Hermes 0.22.7. Revalidate this change before upgrading the engine. Canvas
  observes tool arguments and results, stores revisions in the profile and
  can block writes to removed boxes. Open the pane in Hermes Desktop.
- **Advanced Delegation** uses NousResearch/hermes-official-plugins 1.2.1.
  The installer builds a snapshot of `model.routing.candidates` from the local
  profile. Each candidate needs a model and a one-line description.
  The provider must be `custom:omniroute`. Both `delegation.model` and the
  `general` candidate must select `synthwave-auto`. This preserves automatic
  selection for tasks without an explicit option. Named options select their
  configured models. The installer leaves authorization, concurrency limits,
  other profiles and credentials alone. Daybreak stays off.

After installation, let active tasks finish before restarting long-running
WebUI or gateway processes that still have an old plugin list. Open a new
chat to pick up the updated tool schema. Use `/hermes-canvas:hermes-canvas`
to start a plan. Check that `delegate_task` offers the expected option names.

To roll back, switch delegation to Default with `hermes delegation config`
before disabling the plugins with `hermes plugins disable advanced-delegation`
and `hermes plugins disable hermes-canvas`. This preserves Canvas history.
