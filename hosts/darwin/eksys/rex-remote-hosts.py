import json
import plistlib
import subprocess
import sys


KEY = "RexSync.servers"


def read_directory(domain):
    plist = subprocess.check_output(["/usr/bin/defaults", "export", domain, "-"])
    return plistlib.loads(plist).get(KEY)


def valid_record(record):
    return (
        isinstance(record, dict)
        and isinstance(record.get("id"), str)
        and isinstance(record.get("name"), str)
        and isinstance(record.get("locators"), list)
        and all(isinstance(address, str) for address in record["locators"])
    )


def parse_directory(data):
    if data is None:
        return {"formatVersion": 1, "records": []}
    try:
        directory = json.loads(data) if isinstance(data, bytes) else None
    except ValueError:
        directory = None
    if not isinstance(directory, dict) or directory.get("formatVersion") != 1:
        raise SystemExit("Unrecognized Rex server directory. Leaving it unchanged.")
    records = directory.get("records")
    if not isinstance(records, list) or not all(map(valid_record, records)):
        raise SystemExit("Invalid Rex server list. Leaving it unchanged.")
    return directory


def add_servers(domain, servers):
    original = read_directory(domain)
    directory = parse_directory(original)
    records = directory["records"]
    initial_count = len(records)
    for server in servers:
        for saved in records:
            if any(address in saved["locators"] for address in server["locators"]):
                break
            same_id = saved["id"].lower() == server["id"].lower()
            same_name = saved["name"].casefold() == server["name"].casefold()
            if same_id or same_name:
                raise SystemExit(f"Rex already has a different address for {server['name']}.")
        else:
            records.append(server)

    if len(records) == initial_count:
        return
    if read_directory(domain) != original:
        raise SystemExit("Rex changed its server directory during activation. Leaving it unchanged.")

    value = json.dumps(directory, separators=(",", ":")).encode()
    update = plistlib.dumps({KEY: value})
    subprocess.run(["/usr/bin/defaults", "import", domain, "-"], input=update, check=True)


if __name__ == "__main__":
    add_servers("com.superlogical.rex", json.loads(sys.argv[1]))
