"""Show which repo automations are loaded in HA and when they changed.

After `make deploy`, a repo automation that failed to load is a silent
failure. This asks HA (POST /api/template) for every automation and
template-integration entity, matches the repo's automation ids against
them and exits non-zero if any is missing. It also fails on a repo
sensor that is missing and on duplicate `_N` entity ids of repo sensors
and template entities. Stdlib only: HA YAML has custom tags, so the
repo files are scanned for their top-level id rather than parsed.

Run via `make verify-deploy`, or:
  python3 -I tools/verify_deploy.py --url http://HOST:8123 \
      --token-file PATH
"""

import argparse
import json
import re
import sys
import unicodedata
import urllib.error
import urllib.request
from collections.abc import Collection
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ID_RE = re.compile(r"^id:\s*([\"']?)([^\"'\s#]+)\1\s*(#.*)?$")
SENSOR_NAME_RE = re.compile(r"^(  |- )name:\s*([\"']?)(.+?)\2\s*(#.*)?$")

# Automations are looked up by attributes.id, not entity id: entity ids
# are fixed at first registration and are not derived from the current
# alias. Template entities use integration_entities("template") because
# templates cannot look up by unique_id; this also lists GUI-created
# template helpers, which is accepted.
TEMPLATE = """\
{%- set ns = namespace(a=[], t=[], d=[], s=[]) -%}
{%- for s in states.automation -%}
{%- set ns.a = ns.a + [{"id": s.attributes.get("id"), "entity_id": s.entity_id, "state": s.state, "last_changed": s.last_changed.isoformat()}] -%}
{%- endfor -%}
{%- set te = integration_entities("template") -%}
{%- for s in states | selectattr("entity_id", "in", te) -%}
{%- set ns.t = ns.t + [{"entity_id": s.entity_id, "state": s.state, "last_changed": s.last_changed.isoformat()}] -%}
{%- endfor -%}
{%- for s in states.sensor -%}
{%- set ns.s = ns.s + [{"entity_id": s.entity_id, "state": s.state, "restored": s.attributes.get("restored", false)}] -%}
{%- endfor -%}
{%- set ids = states | map(attribute="entity_id") | list -%}
{%- for e in ids if e is match(".*_[0-9]+$") -%}
{%- set base = e | regex_replace("_[0-9]+$", "") -%}
{%- if base in ids -%}
{%- set ns.d = ns.d + [{"entity_id": e, "state": states(e), "base": base, "base_state": states(base)}] -%}
{%- endif -%}
{%- endfor -%}
{{ {"automations": ns.a, "templates": ns.t, "duplicates": ns.d, "sensors": ns.s} | to_json }}"""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib's default handler forwards the Authorization header to the
    # redirect target; the curl reload targets do not follow redirects.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def collect_ids(root: Path) -> list[tuple[str | None, str]]:
    found = []
    for path in (root / "automations").rglob("*.yaml"):
        rel = path.relative_to(root).as_posix()
        auto_id = None
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            m = ID_RE.match(line)
            if m:
                auto_id = m.group(2)
                break
        found.append((auto_id, rel))
    return sorted(found, key=lambda t: t[1])


def slugify(name: str) -> str:
    # NFKD leaves ss/ae/o-style letters whole, so a wrong id shows up as a
    # MISSING repo sensor rather than silently out of scope.
    text = unicodedata.normalize("NFKD", name)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def collect_sensor_ids(root: Path) -> list[str]:
    found = set()
    for path in (root / "sensors").glob("*.yaml"):
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            m = SENSOR_NAME_RE.match(line)
            if m:
                found.add("sensor." + slugify(m.group(3)))
    return sorted(found)


def fetch(url: str, token: str) -> dict:
    req = urllib.request.Request(
        url.rstrip("/") + "/api/template",
        data=json.dumps({"template": TEMPLATE}).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with OPENER.open(req, timeout=15) as resp:
        return json.loads(resp.read())


def format_report(
    repo_ids: list[tuple[str | None, str]],
    data: dict,
    sensor_ids: Collection[str] = (),
) -> tuple[list[str], int]:
    by_id = {a["id"]: a for a in data["automations"]}
    rows = [(i, rel, by_id.get(i) if i is not None else None) for i, rel in repo_ids]
    present = [a for _, _, a in rows if a is not None]
    id_w = max([len(i) for i, _ in repo_ids if i is not None] + [len("NO-ID")])
    ent_w = max([len(a["entity_id"]) for a in present] + [len("MISSING")])
    st_w = max((len(a["state"]) for a in present), default=0)

    lines = [f"Automations ({len(repo_ids)} in repo):"]
    missing = unavailable = no_id = 0
    for i, rel, a in rows:
        if i is None:
            no_id += 1
            lines.append(f"  {'NO-ID'.ljust(id_w)}  {rel}".rstrip())
        elif a is None:
            missing += 1
            lines.append(f"  {i.ljust(id_w)}  {'MISSING'.ljust(ent_w)}  {rel}".rstrip())
        else:
            if a["state"] == "unavailable":
                unavailable += 1
            lines.append(
                f"  {i.ljust(id_w)}  {a['entity_id'].ljust(ent_w)}"
                f"  {a['state'].ljust(st_w)}  {a['last_changed']}".rstrip()
            )

    templates = sorted(data["templates"], key=lambda t: t["entity_id"])
    lines.append(f"Template entities ({len(templates)}):")
    te_w = max((len(t["entity_id"]) for t in templates), default=0)
    ts_w = max((len(t["state"]) for t in templates), default=0)
    for t in templates:
        lines.append(
            f"  {t['entity_id'].ljust(te_w)}  {t['state'].ljust(ts_w)}"
            f"  {t['last_changed']}".rstrip()
        )

    # HA writes state unavailable with restored: true for a registry
    # entry no integration provides; a plain unavailable is a source
    # that is down, which is not a registry problem.
    live_sensors = {
        s["entity_id"]: "RESTORED" if s.get("restored", False) else s["state"]
        for s in data["sensors"]
    }
    repo_sensors = sorted(sensor_ids)
    sensors_missing = sum(
        1 for e in repo_sensors if live_sensors.get(e, "MISSING") in ("MISSING", "RESTORED")
    )
    lines.append(f"Repo sensors ({len(repo_sensors)}):")
    rs_w = max((len(e) for e in repo_sensors), default=0)
    for e in repo_sensors:
        lines.append(f"  {e.ljust(rs_w)}  {live_sensors.get(e, 'MISSING')}")

    template_ids = {t["entity_id"] for t in templates}
    dupes = sorted(
        (
            d
            for d in data["duplicates"]
            if d["base"] in sensor_ids
            or d["entity_id"] in template_ids
            or d["base"] in template_ids
        ),
        key=lambda d: d["entity_id"],
    )
    lines.append(f"Duplicate entities ({len(dupes)}):")
    de_w = max((len(d["entity_id"]) for d in dupes), default=0)
    ds_w = max((len(d["state"]) for d in dupes), default=0)
    for d in dupes:
        lines.append(
            f"  {d['entity_id'].ljust(de_w)}  {d['state'].ljust(ds_w)}"
            f"  ({d['base']}: {d['base_state']})".rstrip()
        )

    failed = missing + unavailable + no_id
    if not repo_ids:
        lines.append("FAIL: no automation files found under automations/")
        return lines, 1
    if failed:
        lines.append(
            f"FAIL: {failed} of {len(repo_ids)} automation(s) not OK "
            f"(MISSING: {missing}, unavailable: {unavailable}, NO-ID: {no_id})"
        )
    if sensors_missing:
        lines.append(
            f"FAIL: {sensors_missing} repo sensor(s) MISSING or RESTORED "
            "(no provider); see DEPLOY.md, \"Changing a sensor's platform\""
        )
    if dupes:
        lines.append(
            f"FAIL: {len(dupes)} duplicate entity id(s); see DEPLOY.md, "
            "\"Changing a sensor's platform\""
        )
    if failed or sensors_missing or dupes:
        return lines, 1
    lines.append(
        f"OK: all {len(repo_ids)} automation ids loaded, "
        f"all {len(repo_sensors)} repo sensors present, no duplicate entities"
    )
    return lines, 0


def main(argv: list[str] | None = None, fetch=fetch) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", required=True)
    ap.add_argument("--token-file", required=True)
    ap.add_argument("--root", type=Path, default=ROOT)
    args = ap.parse_args(argv)

    try:
        token = Path(args.token_file).read_text().strip()
    except (OSError, UnicodeDecodeError):
        print(
            f"verify-deploy failed: cannot read token file {args.token_file}",
            file=sys.stderr,
        )
        return 2
    if not token or any(not 33 <= ord(c) <= 126 for c in token):
        print(
            f"verify-deploy failed: token file {args.token_file} does not "
            "hold a single-line token",
            file=sys.stderr,
        )
        return 2

    try:
        repo_ids = collect_ids(args.root)
    except (OSError, UnicodeDecodeError) as e:
        print(f"verify-deploy failed: cannot read automations: {e}", file=sys.stderr)
        return 2
    try:
        sensor_ids = collect_sensor_ids(args.root)
    except (OSError, UnicodeDecodeError) as e:
        print(f"verify-deploy failed: cannot read sensors: {e}", file=sys.stderr)
        return 2

    try:
        data = fetch(args.url, token)
        lines, code = format_report(repo_ids, data, sensor_ids)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError) as e:
        print(f"verify-deploy failed: {e}", file=sys.stderr)
        return 2
    except ValueError:
        print(
            "verify-deploy failed: invalid request (check URL and token)",
            file=sys.stderr,
        )
        return 2
    except Exception as e:
        print(f"verify-deploy failed: unexpected {type(e).__name__}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
