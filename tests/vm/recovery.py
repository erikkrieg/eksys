with subtest("A changed runtime public key blocks persistence"):
    attempt = start(8)
    waiting = phase(attempt, "waiting")
    server.succeed(f"cut -d' ' -f1-2 /run/client.pub > {public_key}")
    assert server.succeed(f"ssh-keygen -lf {public_key} -E sha256").split()[1] != waiting["fingerprint"]
    server.succeed(attended(attempt, 8))
    reverted = phase(attempt, "reverted")
    assert reverted["reason"] == "saving"
    assert reverted["fingerprint"] == waiting["fingerprint"]


with subtest("A boot restore failure records review even after system links return to baseline"):
    attempt = start(9)
    assert phase(attempt, "waiting")["fingerprint"] == waiting["fingerprint"]
    server.succeed("touch /run/fail-boot /run/fail-restore", attended(attempt, 9))
    server.wait_until_succeeds(f"grep -q 'review' {receipt}", timeout=dt.timedelta(minutes=3))
    row = json.loads(server.succeed(f"cat {receipt}"))
    assert row["phase"] == "review" and row["reason"] == "recovery"
    server.succeed("test -e /run/restore-triggered", f"test $(cat /run/failed-boot) = {b}")
    check_links(a, a)
    assert "Resolve the earlier" in server.fail(ssh(helper("c" * 64)))
    assert json.loads(server.succeed(f"cat {receipt}")) == row
