"""Exercise pairing and a second deployment through the installed verifier."""

c = server.succeed("realpath /run/current-system/specialisation/update").strip()
openssl = f"{b}/sw/bin/openssl"
submit = f"{python} -IB /etc/trial-helper/submit.py"
pin = "/var/lib/eksys-deploy/mac.der"
socket_path = "/run/eksys-deploy.sock"


def require_password() -> None:
    output = server.fail(ssh("LC_ALL=C sudo -kn /run/current-system/sw/bin/true 2>&1", tty=False))
    assert "a password is required" in output, output


def approve(old: str, new: str, number: int, parent: str = "none") -> tuple[str, str]:
    # The guest's root-only fixture stands in for the Mac Secure Enclave.
    # Never export a private key or include a proof in the signed packet.
    attempt = hashlib.sha256(f"{number:064x}".encode("ascii")).hexdigest()
    expires = int(server.succeed("date +%s")) + 300
    message = dict(
        purpose="eksys-deploy-v1", host="server", attempt=attempt,
        revision=revision, identity=identity, old=old, system=new,
        kind="first" if old == a else "update", worker=approved,
        predecessor=parent, expires=expires,
    )
    canonical = json.dumps(message, sort_keys=True, separators=(",", ":"))
    signature = server.succeed(
        f"printf %s {shlex.quote(canonical)} | {openssl} dgst -sha256 "
        "-sign /run/signer.pem | base64 -w0"
    )
    packet = json.dumps(dict(message=message, public=signer, signature=signature))
    server.succeed(f"printf %s {shlex.quote(packet)} > /run/approval.json", "chmod 0644 /run/approval.json")
    return attempt, hashlib.sha256(canonical.encode("ascii")).hexdigest()


def handoff(pair: bool) -> None:
    mode = "pair" if pair else "start"
    command = ssh(f"{submit} {mode} && echo handed-off && sleep 180", tty=pair)
    if pair:
        command = f"{b}/sw/bin/operator-pty {command}"
    status, output = server.execute(command, timeout=None)
    assert status == 255 and "handed-off" in output, (status, output)


def confirm(number: int) -> str:
    # Deterministic test challenge like the legacy fixture. No PTY or sudo.
    return ssh(f"printf '%064x' {number} | {submit} confirm 2>&1", tty=False)


with subtest("Pair with one password and survive loss of the SSH session"):
    require_password()
    server.succeed(
        f"test ! -e {pin} && test ! -e {socket_path}",
        f"umask 077; {openssl} genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out /run/signer.pem",
    )
    signer = server.succeed(f"{openssl} pkey -in /run/signer.pem -pubout -outform DER | base64 -w0")
    server.fail(ssh("test -r /run/signer.pem", tty=False))
    first, approval = approve(a, b, 1)
    handoff(pair=True)
    waiting = phase(first, "waiting")
    assert waiting["approval"] == approval and waiting["kind"] == "first"
    server.wait_for_unit("eksys-deploy.socket")
    server.succeed(
        f"test $(stat -c %U:%a {socket_path}) = operator:600",
        f"test $(stat -c %U:%a {pin}) = root:644",
        f"test $(base64 -w0 {pin}) = {signer}",
    )
    require_password()
    assert "different deployment" in server.fail(confirm(2))
    assert phase(first, "waiting") == waiting
    server.succeed(confirm(1))
    initial = phase(first, "committed")
    assert initial["approval"] == approval


with subtest("Reject a modified selection without prompting or changing either system"):
    second, approval = approve(b, c, 2, "committed-" + first)
    assert "did not confirm" in server.fail(ssh(f"{submit} tamper 2>&1", tty=False))
    assert phase(first, "committed") == initial


with subtest("Update without a terminal or sudo and reject a replay of the approval"):
    handoff(pair=False)
    assert phase(second, "waiting", b, c)["approval"] == approval
    require_password()
    server.succeed(confirm(2))
    final = phase(second, "committed", b, c)
    assert final["approval"] == approval and final["kind"] == "update"
    assert "did not confirm" in server.fail(ssh(f"{submit} replay 2>&1", tty=False))
    assert phase(second, "committed", b, c) == final
    server.succeed(
        f"test $(base64 -w0 {pin}) = {signer}",
        f"test $(grep -c {c} /run/live-activations) = 1",
    )
    assert server.succeed(f"sha256sum {key}").split()[0] == initial["key"]
    require_password()
