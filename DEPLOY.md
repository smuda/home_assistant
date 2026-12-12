# Deploying to the live Home Assistant

This repo is source-of-truth only. Home Assistant does not pull from
GitHub. Changes reach the running instance through `make deploy`,
which rsyncs files over SSH and reloads automations via the REST API.

## One-time setup

### 1. Deploy key (already generated)

A dedicated key lives at `~/.ssh/ha_deploy` on the Mac. The public
half is `~/.ssh/ha_deploy.pub`.

### 2. Enable SSH on the add-on (security step)

The "Advanced SSH & Web Terminal" add-on is installed but was in an
Error state because it had neither a password nor an authorized key.
Add the deploy key and start it:

1. Settings -> Apps -> Advanced SSH & Web Terminal -> Configuration.
2. Open the `ssh` section and set `username: hassio`, then add the
   public key (contents of `ha_deploy.pub`) under `authorized_keys`.

   In the GUI list field, paste the key with NO surrounding quotes:

   ```text
   ssh-ed25519 AAAA... ha-deploy@mac
   ```

   Quotes are only correct in the raw-YAML editor (three-dot menu ->
   Edit in YAML). A key stored with literal quotes is rejected by SSH
   with "Permission denied (publickey)" even though the add-on starts.

3. Save. The Network port is already `22 -> 22/tcp`, so no port change
   is needed.
4. Info tab -> Restart. The Error clears once a valid key is present.

The SSH login user is `hassio` (it matches `ssh.username`), which is the
Makefile's `HA_USER` default.

Protection mode can stay on; `/config` is still reachable for rsync.
The add-on already includes `rsync`. If a future update drops it, add
`rsync` under the `packages` option.

## Deploying

```sh
make check-ssh      # verify the channel is up
make deploy         # rsync blueprint(s) + reload automations
make verify-deploy  # after deploy: which automations are loaded
```

`make deploy` ships:

- `blueprints/automation/smuda/tank_full_notify.blueprint.yaml` to
  `/config/blueprints/automation/smuda/`.
- the `templates/` directory to `/config/templates/`, then
  `template.reload`.
- every `.yaml` under `automations/` (kept in subdirs for
  readability) FLATTENED into `/config/automations/`, with `--delete`
  so removed automations are pruned, then `automation.reload`.
- the `sensors/` directory to `/config/sensors/`.
- the `dashboards/` directory to `/config/dashboards/` (YAML-mode
  Lovelace dashboards).

It then pulls `configuration.yaml` back from the live host into
`config/configuration.yaml` as a read-only mirror (see below).

Add more files by extending the Makefile.

## Verifying a deploy

```sh
make verify-deploy   # after make deploy
```

It prints one line per automation id in the repo: id, entity id,
state and last_changed, then the template-integration entities
(which include GUI-created template helpers). A repo automation id
that is not loaded in HA prints as MISSING. A repo automation that
is MISSING, `unavailable`, or whose file has no top-level `id:`
(NO-ID) makes the command exit non-zero. That is the silent failure
it guards against.

It also lists the repo's sensors (the `name:` entries under
`sensors/*.yaml`) with their state. A sensor id that is not in HA
prints as MISSING, and one whose registry entry has no provider
prints as RESTORED (HA writes state `unavailable` with attribute
`restored: true`, `RegistryEntry.write_unavailable_state` in
`homeassistant/helpers/entity_registry.py`, 2026.11.3). A plain
`unavailable` without `restored` is a source that is down and still
passes. It lists duplicate `_N` entities (`sensor.foo_2` next to
`sensor.foo`) of repo sensors and template entities. It exits
non-zero on a MISSING or RESTORED repo sensor, or while any
duplicate remains. Right after a restart a slowly loading platform
can briefly show `restored: true`; re-run once startup settles
before treating it as a broken swap.

It uses `POST /api/template` because
`GET /api/config/automation/config/<id>` 404s for `!include_dir_list`
automations and `GET /api/error_log` 404s on this HA version.

Comment-only reload gotcha: HA reloads only automations and template
entities whose parsed config changed. A comment-only (or
whitespace-only) edit leaves last_changed untouched. That is not a
failed deploy. Example: `Battery_hold.yaml` on 2026-11-19.

Entity ids are fixed at first registration, not derived from the
current alias, so the check matches on the automation's `id:`.
Example: id `1792555200000` (alias "Battery hold while the car
charges") is `automation.battery_charge_cap_while_the_car_charges`.

last_changed also moves on any state change (on/off), so it is a
hint, not proof, of a reload.

## Changing a sensor's platform

Switching a sensor to another platform while keeping its name (#63:
`sensor.p1_fas_N_filtrerad` from `platform: filter` to `platform:
statistics`) registers the new sensor as `..._2`. The old id stays in
the entity registry as `unavailable` (not provided), so anything
reading the original id reads `unavailable` until the swap below is
done.

Why: in HA 2026.11.3 the registry is keyed by (domain, platform,
unique_id), and an entity id is taken while any registered entry
holds it. In `homeassistant/helpers/entity_registry.py`,
`EntityRegistry.async_get_or_create` pops
`deleted_entities[(domain, platform, unique_id)]` and restores that
entry's entity_id only if `_entity_id_available`, which is false
while the id is registered or in the state machine. `async_remove`
stores the removed entry in `deleted_entities` under that key. The new
platform is a new key, so it cannot get the old entry's id. Deleting
only the `_2` does not help: its id is restored when an entity with
the same key is created again.

Observed after the #70 restart (2026-11-29, `POST /api/template`):
`sensor.p1_fas_N_filtrerad` was `unavailable` and
`sensor.p1_fas_N_filtrerad_2` was numeric.

Steps, as done for #63 after #70. Steps 2 and 3 are the
maintainer's, in the GUI (see "Deploying from an agent session"):

1. `make deploy`, then restart Home Assistant. Platform sensors have
   no reload service; see "Automations and sensors (one-time step)".
2. Settings -> Devices & services -> Entities. Search for the sensor.
   On the old entry (shown as not provided, integration Filter): cog
   -> Delete.
3. On the `_2` entry (integration Statistics): cog -> Entity ID,
   change it to the original id, Update. No restart needed.
4. `make verify-deploy`. It fails on a remaining `_2` duplicate, on a
   repo sensor id that is MISSING (a half-done swap: old entry
   deleted, `_2` not yet renamed), and on a repo sensor with no
   provider (RESTORED: the wrong entry was deleted in step 2, or the
   new platform failed to set up). The last one rests on
   `RegistryEntry.write_unavailable_state`
   (`homeassistant/helpers/entity_registry.py:500`, 2026.11.3),
   which writes state `unavailable` with attribute `restored: true`;
   live, `sensor.torktumlare_effekt` shows exactly that. Right after
   a restart a slowly loading platform can briefly show
   `restored: true`; re-run once startup settles before treating it
   as a broken swap.

History stays attached to the id. `GET
/api/history/period/2026-11-29T04:30:00+00:00?filter_entity_id=sensor.p1_fas_1_filtrerad`
returned 146 states from 04:30 to 05:04 UTC under the one id,
spanning the filter-era and statistics-era values. Deleting the old
entries before the restart was not tried.

## Deploying from an agent session

- The agent runs plain `make deploy`, and only after the
  maintainer, in their own message, gives an explicit go-ahead for
  that deploy. Approval for one
  deploy is not approval for the next. The standalone
  `make reload-*` and `make deploy-*` targets change the live
  instance too, so they need the same per-deploy go-ahead.
- "Plain" means a bare command: `make deploy` or `make check-ssh`
  alone on the line, with no `cd ...;`, `&&`, `;` or pipe around it.
  The sandbox exclusion and the allow rule match only when the
  whole command line is that make command. Observed:
  `cd <repo>; make check-ssh` failed with "ssh: ... Operation not
  permitted", while plain `make check-ssh` printed "SSH OK".
- The only permitted argument is `HA_HOST=192.168.60.10`, for
  example `make deploy HA_HOST=192.168.60.10`, and only as the
  fallback for when mDNS does not resolve `homeassistant.local`.
  No other variables (`SSH=`, `RSYNC=`, `HA_URL=`, ...), no flags
  (`-f`, `-C`) and no extra targets. `make check-ssh` runs alone,
  never combined with another target. The rules match the command
  prefix only, so this text is the gate.
- The committed project settings (`.claude/settings.json`: the
  `permissions.allow` rules for `make deploy` and `make check-ssh`,
  and the matching `sandbox.excludedCommands`) run `make deploy*`
  and `make check-ssh*` outside the sandbox without a prompt. SSH is
  raw TCP and cannot pass the sandbox's network proxy. Reloads run
  inside `make deploy`, so they are outside the sandbox too. HTTP
  calls to the HA REST API, such as `make verify-deploy`, work
  inside the sandbox.
- `make verify-deploy` works inside the sandbox only when the
  command declares the HA host as an allowed network destination:
  `homeassistant.local:8123`, or `192.168.60.10:8123` with
  `HA_HOST=192.168.60.10` when mDNS fails. The committed sandbox
  network allowlist does not include it.
- Registry edits are maintainer GUI steps, whether the agent runs
  inside or outside the sandbox, until the maintainer, in their own
  message, approves a registry tool. The registry is reachable only
  over HA's WebSocket API
  (`homeassistant/components/config/entity_registry.py` in 2026.11.3
  registers only `websocket_api` commands, no HTTP view).
  The upgrade fails inside the sandbox: curl with upgrade headers to
  `http://homeassistant.local:8123/api/websocket` got `HTTP/1.1 400`
  ("No WebSocket UPGRADE hdr: None") inside it and `101 Switching
  Protocols` outside it (2026-11-29). Registry steps go in the PR's
  deploy steps as maintainer GUI steps; see "Changing a sensor's
  platform".
- A restart a deploy needs is listed in the PR's deploy steps. The
  agent restarts only after the maintainer, in their own message,
  gives a go-ahead that names it. The command, in the same form as
  the Makefile reload targets:

  ```sh
  curl -sf -X POST -H "Authorization: Bearer $(tr -d '\r\n' < metrics/vmconfig/homeassistant-token)" http://homeassistant.local:8123/api/services/homeassistant/restart
  ```

  It runs inside the sandbox with `homeassistant.local:8123` declared
  as an allowed network host, as for `make verify-deploy`. Run it
  without `-v`, `--trace` or `-L`, so the token is never printed.
  There is no make target for it. A restart not listed there needs
  its own go-ahead.
- After any deploy, whether the agent ran it or the maintainer did,
  the agent runs `make verify-deploy` and reports which automations
  are loaded and whether their last_changed moved, instead of
  assuming it worked. See "Verifying a deploy" above: last_changed
  is a hint, not proof, and a comment-only edit leaves it
  untouched.

## Dashboards (one-time step)

YAML-mode dashboards live under `dashboards/` and deploy to
`/config/dashboards/`. Each is registered in the live
`configuration.yaml` under `lovelace:`. The built-in auto-generated
Overview is left intact because no top-level `mode:` is set:

```yaml
lovelace:
  dashboards:
    home-hemma:
      mode: yaml
      title: Hemma
      icon: mdi:sofa
      show_in_sidebar: true
      filename: dashboards/home.yaml
```

The dashboard url slug (`home-hemma`) MUST contain a hyphen -- HA
rejects a slug without one. A brand-new dashboard needs one HA RESTART
to register the `lovelace:` entry; after that, edits to the YAML file
show on a browser refresh (there is no reload service for YAML
dashboards). Each user selects their own default under Profile ->
Default dashboard, so the admin Overview and this everyday view can
coexist without anyone compromising.

The "Hemma" dashboard uses the ApexCharts custom card (installed via
HACS) for the electricity-price curve. It reads the `today` /
`tomorrow` attributes of `sensor.elpris_serie_se3`
(`templates/electricity_price_series.yaml`), which fetches the day-ahead
prices via the `nordpool.get_prices_for_date` action because the
official Nord Pool integration exposes no raw hourly arrays.

## Config mirror (configuration.yaml)

This repo is NOT the source of truth for `configuration.yaml`. Edits are
made on the live host (File editor or SSH). `make deploy` (and
`make pull-config`) fetch the live file back into
`config/configuration.yaml` so its history is visible in git and diffs
over time are easy to see. The mirror is read-only -- deploy never
pushes it back.

`pull-config` refuses to write if it finds an inline secret (anything
other than a `!secret` reference), so credentials never reach git.
Review `git diff config/` before committing.

## Automations and sensors (one-time step)

Automations and platform/filter sensors use the same directory model
as templates. In the live `configuration.yaml`:

```yaml
automation: !include_dir_list automations/
sensor: !include_dir_merge_list sensors/
```

`automation` uses `!include_dir_list` because each file holds ONE
automation (a dict); `sensor` uses `!include_dir_merge_list` because
each file holds a LIST of sensor configs. Deploy flattens the
automation subdirs into `/config/automations/`, so basenames must be
unique across `avfuktare/`, `golvvärme/`, `zaptec/`, etc.

RESTART Home Assistant once after adding these keys. Automations then
reload live via `automation.reload` on each deploy, but changed
platform sensors under `sensors/` need a restart (no reload service).

## Helpers (one-time step)

Helpers live under `helpers/`, one file per helper, in a subdirectory
per domain, and deploy to `/config/helpers/`. A directory include is
bound to one domain, so each domain gets its own key in the live
`configuration.yaml`:

```yaml
input_boolean: !include_dir_named helpers/input_boolean/
input_number:  !include_dir_named helpers/input_number/
input_datetime: !include_dir_named helpers/input_datetime/
```

Each file's basename becomes the helper's object id, so
`helpers/input_number/elbil_laddfonster_timmar.yaml` is
`input_number.elbil_laddfonster_timmar`.

RESTART Home Assistant once after adding a domain's key; a reload
cannot register a brand-new top-level key. After that, edits
hot-reload via that domain's `reload` service, which `make deploy`
calls for every domain listed in the Makefile's `HELPER_DOMAINS`. A
new domain needs its subdirectory, its key, one restart, and its name
added to `HELPER_DOMAINS`.

ORDER MATTERS: edit the live `configuration.yaml` BEFORE the first
`make deploy` that moves helpers between directories, not after.
`!include_dir_named` walks the tree recursively, so an include still
pointing at `helpers/` would pick up every domain subdirectory and
feed, say, an `input_number` file to the `input_boolean` schema. The
whole domain then fails validation, and because `<domain>.reload`
answers 200 even when it rejected the config, the deploy reports
success while nothing reloaded -- the breakage only shows at the next
restart, as a missing entity. `deploy-helpers` syncs with `--delete`,
so the old file is gone by then. Run `ha core check` on the host
after the edit and before restarting.

`deploy-helpers` syncs with `--delete`, so a helper removed from the
repo is removed from the live host. Nothing else writes to
`/config/helpers` -- helpers created in the GUI live in `.storage`,
not here.

## Template sensors (one-time step)

Template entities under `templates/` need a single manual step the
first time. In the live `configuration.yaml`, add:

```yaml
template: !include_dir_merge_list templates/
```

This merges the list in every `.yaml` file under `templates/` into
one `template:` list, so new template files deploy without touching
`configuration.yaml` again. Each file must be a YAML list of template
blocks (starting with `- sensor:` etc.), not its own `template:` key.

Then RESTART Home Assistant once -- a reload cannot register a
brand-new `template:` key. After that first restart, `make deploy`
picks up new and edited files via `template.reload`, no restart
needed.

The electricity-price template also depends on the Workday
integration: Settings -> Devices & services -> Add integration ->
Workday, Country = Sweden. Without it the template falls back to a
plain Mon-Fri check.

Overrides, if anything differs from the defaults:

```sh
make deploy HA_USER=hassio HA_HOST=192.168.60.10
```

The reload token is read from `metrics/vmconfig/homeassistant-token`.
