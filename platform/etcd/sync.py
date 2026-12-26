"""Validate the restricted YAML mapping format and reconcile via etcd's v3 JSON gateway."""
import argparse
import base64
import json
from pathlib import Path
import re
import ssl
import urllib.request

SCHEMA = {
    "user": {
        "app.registration.enabled": None,
    },
    "event": {
        "app.events.creation-enabled": None,
        "app.events.max-events-per-organizer": (1, 10000),
        "app.events.default-page-size": (1, 100),
        "app.events.max-page-size": (1, 500),
    },
    "invitation": {
        "app.invitations.sending-enabled": None,
        "app.invitations.max-batch-size": (1, 100),
    },
    "guest": {
        "app.guests.max-guests-per-event": (1, 50000),
        "app.guests.csv-import-enabled": None,
        "app.guests.csv-max-rows": (1, 10000),
        "app.guests.csv-max-file-size-bytes": (1024, 10485760),
        "app.guests.default-page-size": (1, 100),
        "app.guests.max-page-size": (1, 500),
    },
}

# To retire a key remove it from SCHEMA and both files and explicitly list it here.
RETIRED = {"user": (), "event": (), "guest": (), "invitation": ()}


def validate(directory):
    expected = {f"{service}-service.yaml" for service in SCHEMA}
    if {p.name for p in directory.glob("*.y*ml")} != expected:
        raise ValueError("Unexpected or missing configuration files")
    result = {}
    for service, schema in SCHEMA.items():
        data = {}
        path = directory / f"{service}-service.yaml"
        for index, line in enumerate(path.read_text().splitlines(), 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            match = re.fullmatch(r'([a-z.-]+): +"(true|false|[0-9]+)" *', line)
            if not match:
                raise ValueError(f"{path}:{index}: expected quoted scalar")
            key, value = match.groups()
            if key in data or key not in schema:
                raise ValueError(f"{path}:{index}: duplicate or unknown key")
            bounds = schema[key]
            if bounds is None:
                valid = value in ("true", "false")
            else:
                valid = value.isdecimal() and bounds[0] <= int(value) <= bounds[1]
            if not valid:
                raise ValueError(f"{path}:{index}: invalid value")
            data[key] = value
        if data.keys() != schema.keys():
            raise ValueError(f"{path}: incomplete configuration")
        for key in RETIRED[service]:
            if key in schema or not re.fullmatch(r"app\.[a-z.-]+", key):
                raise ValueError("Invalid retirement")
        result[service] = data
    return result


def encode(value):
    return base64.b64encode(value.encode()).decode()


def sync(environment, configs):
    secret = Path("/auth")
    context = ssl.create_default_context(cafile=str(secret / "ca.crt"))
    headers = {"Content-Type": "application/json"}

    def post(path, body):
        request = urllib.request.Request(
            "https://etcd.eventflow-config.svc.cluster.local:2379/v3/" + path,
            data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(request, context=context, timeout=10) as response:
            result = json.load(response)
            if "error" in result:
                raise RuntimeError("etcd rejected request")
            return result

    headers["Authorization"] = post("auth/authenticate", {
        "name": f"sync-{environment}", "password": (secret / "password").read_text()
    })["token"]
    reconcile(environment, configs, post)


def reconcile(environment, configs, post):
    if environment not in ("dev", "prod") or configs.keys() != SCHEMA.keys():
        raise ValueError("Invalid sync scope")
    checks, writes = [], []
    for service, data in configs.items():
        prefix = f"/eventflow/{environment}/{service}/"
        response = post("kv/range", {"key": encode(prefix), "range_end": encode(prefix[:-1] + "0")})
        existing = {entry["key"]: entry for entry in response.get("kvs", [])}
        for name in [*data, *RETIRED[service]]:
            key = encode(prefix + name)
            entry = existing.get(key, {})
            checks.append({"key": key, "target": "MOD", "result": "EQUAL",
                           "mod_revision": entry.get("mod_revision", "0")})
            if name in data:
                value = encode(data[name])
                if entry.get("value") != value:
                    writes.append({"request_put": {"key": key, "value": value}})
            elif entry:
                writes.append({"request_delete_range": {"key": key}})
    if writes and not post("kv/txn", {"compare": checks, "success": writes}).get("succeeded"):
        raise RuntimeError("Concurrent configuration update, retry with latest revision")
    print(f"{environment}: {len(writes)} changes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("environment", choices=["dev", "prod"])
    parser.add_argument("directory", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    settings = validate(args.directory)
    if args.apply:
        sync(args.environment, settings)
