"""Exercise the root worker in a disposable NixOS guest with no network card."""

import datetime as dt
import hashlib
import json
import shlex


def ssh(command: str, *, tty: bool = True) -> str:
    terminal = "-tt" if tty else "-T"
    return (
        f"ssh -F /dev/null {terminal} -p 2222 -i /run/client -o IdentitiesOnly=yes "
        "-o StrictHostKeyChecking=yes -o UserKnownHostsFile=/run/known "
        "-o GlobalKnownHostsFile=/dev/null -o BatchMode=yes "
        # Keep OpenSSH from reading the VM driver's serial control channel.
        # The interactive wrapper allocates its own local and remote PTYs.
        f"operator@127.0.0.1 {shlex.quote(command)} </dev/null"
    )


server.wait_for_unit("multi-user.target")
server.wait_for_unit("sshd.service")
server.wait_for_unit("tailscaled.service")
server.succeed('test -z "$(ip route)"')
a = server.succeed("realpath /run/current-system").strip()
b = server.succeed("realpath /run/current-system/specialisation/candidate").strip()
approved = "@approved-worker@"
worker = server.succeed(
    f"nix-store --store dummy:// --print-fixed-path sha256 {approved} fleet_trial.py"
).strip()
profile = "/nix/var/nix/profiles/system"
receipt = "/var/lib/eksys-deploy/receipt.json"
roots = "/nix/var/nix/gcroots/eksys-deploy"
key = "/var/lib/eksys-fleet-key/id_ed25519"
public_key = "/run/eksys-fleet-key/id_ed25519.pub"
revision = "a" * 64
identity = "b" * 64
python = f"{b}/sw/bin/python3"
server.succeed(
    f"nixos-rebuild boot --store-path {a}",
    "umask 077; cat /proc/sys/kernel/random/uuid > /run/operator-password",
    'echo "operator:$(cat /run/operator-password)" | chpasswd',
    "ssh-keygen -q -t ed25519 -f /run/client -N ''",
    "install -d -m 0700 -o operator /home/operator/.ssh",
    "install -m 0600 -o operator /run/client.pub /home/operator/.ssh/authorized_keys",
    "echo '[127.0.0.1]:2222' $(cat /etc/ssh/ssh_host_ed25519_key.pub) > /run/known",
)
server.succeed(ssh("test $(id -un) = operator"))


def check_links(live: str, boot: str) -> None:
    server.succeed(f"test $(realpath /run/current-system) = {live}")
    server.succeed(f"test $(realpath {profile}) = {boot}")
    server.succeed(f"grep -m1 ' init=' /boot/grub/grub.cfg | grep -F ' init={boot}/init '")


def phase(attempt: str, expected: str, old: str = a, new: str = b) -> dict:
    server.wait_until_succeeds(
        f"grep -q {attempt} {receipt} && "
        f"grep -Eq '\"phase\": *\"({expected}|review|committed|reverted)\"' {receipt}",
        timeout=dt.timedelta(minutes=7),
    )
    row = json.loads(server.succeed(f"cat {receipt}"))
    assert row["phase"] == expected and row["attempt"] == attempt, row
    assert (row["host"], row["old"], row["new"]) == ("server", old, new), row
    assert (row["revision"], row["identity"]) == (revision, identity), row
    if row["kind"] == "first":
        assert row["key"] == server.succeed(f"sha256sum {key}").split()[0]
        if expected in ("waiting", "committed"):
            fingerprint = server.succeed(f"ssh-keygen -lf {public_key} -E sha256").split()[1]
            assert row["fingerprint"] == fingerprint
    server.succeed(f"test $(stat -c %U:%G:%a {receipt}) = root:wheel:640")
    if expected == "waiting":
        check_links(new, old)
        assert server.succeed(f"sha256sum {worker}").split()[0] == approved
        server.succeed(f"test $(stat -c %U:%a {worker}) = root:444")
        for name, target in (("old", old), ("new", new), ("worker", worker)):
            server.succeed(f"test $(realpath {roots}/{attempt}-{name}) = {target}")
    else:
        target = old if expected == "reverted" else new
        check_links(target, target)
        server.wait_until_succeeds(f'test -z "$(ls -A {roots})"', timeout=dt.timedelta(seconds=15))
    return row


def helper(attempt: str, fingerprint: str = approved) -> str:
    return f"{python} -IB /etc/trial-helper/attend.py {fingerprint} {attempt} {a} {b} {revision} {identity}"


def start(number: int) -> str:
    attempt = hashlib.sha256(f"{number:064x}".encode("ascii")).hexdigest()
    command = f"sudo -kn true && {helper(attempt)} && echo handed-off && sleep 180"
    # A genuine SSH client stays attached across the handoff. Restarting the
    # proxy must break the connection and leave the trial running under PID 1.
    status, output = server.execute(ssh(command), timeout=None)
    assert status == 255 and "handed-off" in output, (status, output)
    return attempt


def confirm_command(attempt: str, number: int) -> str:
    return ssh(f"{helper(attempt)} {number}")


def attended(attempt: str, number: int) -> str:
    return f"{b}/sw/bin/operator-pty {confirm_command(attempt, number)}"
