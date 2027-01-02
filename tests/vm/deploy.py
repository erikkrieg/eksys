with subtest("Losing the first connection before handoff leaves no trial"):
    assert "worker changed" in server.fail(ssh(helper("0" * 64, "0" * 64)))
    status, output = server.execute(
        ssh("echo before-handoff && sudo -kn systemctl restart tailscaled && sleep 60"),
        timeout=None,
    )
    assert status == 255 and "before-handoff" in output, (status, output)
    server.wait_for_unit("tailscaled.service")
    server.succeed(f"test ! -e {receipt}")
    check_links(a, a)


with subtest("The watchdog restarts without extending the deadline and recovers without a client"):
    attempt = start(1)
    waiting = phase(attempt, "waiting")
    uptime = float(server.succeed("cut -d' ' -f1 /proc/uptime"))
    assert 240 < waiting["deadline"] / 1e9 - uptime <= 300
    service = f"eksys-watch-{attempt}.service"
    for signal in ("TERM", "STOP"):
        pid = server.get_unit_property(service, "MainPID")
        server.succeed(f"systemctl kill --kill-whom=main --signal={signal} {service}")
        server.wait_until_succeeds(
            f"systemctl is-active {service} && test $(systemctl show -p MainPID --value {service}) != {pid}",
            timeout=dt.timedelta(seconds=50),
        )
        assert phase(attempt, "waiting") == waiting
    assert phase(attempt, "reverted")["reason"] == "timeout"
    status, _ = server.execute(
        ssh(f"sudo -k -n -H -- {python} -IB {worker} confirm server {attempt} </dev/null"),
        timeout=None,
    )
    assert status == 65  # The exact NOPASSWD probe reached the worker without a proof.
    assert "Withholding confirmation" in server.fail(confirm_command(attempt, 1))
    # Even an already privileged caller cannot replay the expired proof.
    assert "no longer awaiting" in server.fail(
        f"printf '%064x' 1 | {python} -IB {worker} confirm server {attempt} 2>&1"
    )
    check_links(a, a)


with subtest("A failed service after activation cannot produce a success receipt"):
    server.succeed("touch /run/fail-activation")
    attempt = start(2)
    assert phase(attempt, "reverted")["reason"] == "testing"
    server.succeed(f"test $(cat /run/failed-active) = {b}", "unlink /run/fail-activation")


with subtest("Killing the trial worker during a stalled health check triggers local recovery"):
    server.succeed("touch /run/hold-health")
    attempt = start(3)
    server.wait_until_succeeds("test -e /run/health-started", timeout=dt.timedelta(seconds=90))
    server.succeed(f"systemctl kill --kill-whom=main --signal=KILL eksys-trial-{attempt}.service")
    assert phase(attempt, "reverted")["reason"] == "testing"
    server.succeed("unlink /run/hold-health")


with subtest("The worker repeats local health checks after confirmation"):
    attempt = start(4)
    phase(attempt, "waiting")
    server.succeed("touch /run/fail-health", attended(attempt, 4))
    assert phase(attempt, "reverted")["reason"] == "saving"
    server.succeed("test -e /run/health-failed", "unlink /run/fail-health")


with subtest("A boot installation failure after selecting B restores both links to A"):
    attempt = start(5)
    phase(attempt, "waiting")
    server.succeed("touch /run/fail-boot", attended(attempt, 5))
    assert phase(attempt, "reverted")["reason"] == "saving"
    server.succeed(f"test $(cat /run/failed-boot) = {b}", "unlink /run/fail-boot")


with subtest("A fresh SSH login confirms the exact trial and persists B once"):
    server.succeed("touch /run/retry-health")
    attempt = start(6)
    waiting = phase(attempt, "waiting")
    server.succeed("test -e /run/health-retried")
    probe = ssh(
        f"test $(id -un) = operator && ! sudo -kn true 2>/dev/null && cat {receipt}"
    )
    assert json.loads(server.succeed(probe)) == waiting
    assert "Incorrect deployment" in server.fail(attended(attempt, 7))
    assert phase(attempt, "waiting") == waiting
    server.succeed(attended(attempt, 6))
    committed = phase(attempt, "committed")
    assert "no longer awaiting" in server.fail(attended(attempt, 6))
    assert json.loads(server.succeed(probe)) == committed
    server.succeed(f"test $(grep -c {b} /run/live-activations) = 6")
