"""Behavior tests for the rebuild workflow.

Run Nix offline in a per-test store. The disposable system records its
activation and the simulated privileged shell can only access an existing
build. No test uses a real login, system profile or remote repository.
"""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
NIX = shutil.which("nix")
JUST = shutil.which("just")
GIT = shutil.which("git")

HOSTS = """
{
  outputs = { self }: {
    darwinConfigurations = { ek_pro = {}; eksys = {}; };
    homeConfigurations = { dev_vm = {}; dev_vm_agent = {}; };
  };
}
"""

# A buildable stand-in for a host system. It builds offline by unpacking an
# archive from an input, so a rebuild reaches activation without any real host
# configuration.
SYSTEM = """
{
  inputs.dependency.url = "path:%s";
  inputs.extra.url = "path:%s";
  outputs = { self, dependency, ... }:
    let
      system = name: derivation {
        inherit name;
        system = "builtin";
        builder = "builtin:fetchurl";
        url = "file://${dependency.archive}";
        unpack = true;
        outputHashAlgo = "sha256";
        outputHashMode = "recursive";
        outputHash = builtins.hashFile "sha256" dependency.archive;
      };
    in {
      darwinConfigurations = {
        ek_pro.system = system "ek_pro";
        eksys.system = system "eksys";
        spare.system = system "spare";
      };
      homeConfigurations = {
        dev_vm.activationPackage = system "dev_vm";
        dev_vm_agent.activationPackage = system "dev_vm_agent";
      };
    };
}
"""

# The stand-in system's darwin-rebuild, which records the system it activates.
# Like the real one, switch first builds FLAKE#NAME again and sets the system
# profile, while activate uses the system it belongs to.
DARWIN_REBUILD = r"""
system=${0%/sw/bin/darwin-rebuild}
if [ "$1" = switch ]; then
  system=$(nix build --no-link --print-out-paths \
    "${3%#*}#darwinConfigurations.${3#*#}.system") || exit
  nix-env -p /nix/var/nix/profiles/system --set "$system" || exit
fi
[ "$1" = activate ] || exit 1
[ -z "${FAIL_ACTIVATION:-}" ] || exit 1
echo "${system#"$FAKE_STORE"}" >> "$FAKE_ACTIVATIONS"
"""


class Workspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "scripts").mkdir()
        for name in ("Justfile", "scripts/nix.sh", "scripts/activate.sh"):
            shutil.copy2(ROOT / name, self.repo / name)
        self.activations = self.root / "activations"
        self.home_switches = self.root / "home-switches"
        self.profiles = self.root / "profiles"
        self.state = self.root / "state"
        self.store = self.root / "store"
        # Use the host's actual tools, including on NixOS. A missing stub
        # cannot fall through to a real sudo on this restricted PATH.
        tools = self.root / "bin"
        tools.mkdir()
        for name in ("bash", "sh", "git", "just", "grep", "dirname", "mkdir", "mv",
                     "mktemp", "sed", "cat", "env"):
            (tools / name).symlink_to(shutil.which(name))
        fakes = self.root / "fakes.sh"
        fakes.write_text(f"""
hostname() {{ echo "${{FAKE_HOST:-unmatched-hostname}}"; }}
uname() {{ echo "${{FAKE_OS:-Darwin}}"; }}
id() {{ echo "${{FAKE_LOGIN:-ekrieg}}"; }}
test() {{
  if [[ "$1" == -f && "$2" == /etc/NIXOS ]]; then
    [[ "$FAKE_OS" == NixOS ]]
  else
    builtin test "$@"
  fi
}}
gh() {{ echo synthetic-token; }}
nix() {{
  if [ -n "${{FAKE_ROOT:-}}" ]; then
    echo "error: root cannot fetch the user's private flake inputs" >&2
    return 1
  fi
  if [[ "$3" == run ]]; then
    # Record Home Manager's requested switch after evaluating the actual
    # fixture target. The tests must never install a real user profile.
    shift 3
    if [[ "$1" == --no-update-lock-file ]]; then shift; fi
    [[ "$1" == .#home-manager && "$2" == -- && "$3" == switch && "$4" == --flake ]] || return 1
    local target=${{5#.#}}
    "{NIX}" --store "$FAKE_STORE" --offline --extra-experimental-features 'nix-command flakes' \
      eval --raw --no-update-lock-file ".#homeConfigurations.$target.activationPackage.drvPath" >/dev/null || return 1
    echo "$target" >> "$FAKE_HOME_SWITCHES"
    return
  fi
  "{NIX}" --store "$FAKE_STORE" --offline "$@"
}}
sudo() {{
  [[ "$1" == -H && "$2" == bash && "$3" == -c && "$#" == 6 ]] || return 1
  [[ -z "$NIX_CONFIG$GH_TOKEN$GITHUB_TOKEN" ]] || return 1
  # Resolve the logical output path inside this test's local Nix store.
  FAKE_ROOT=1 bash -c 'source "$BASH_ENV" || exit 1; '"$4" "$5" "$FAKE_STORE$6"
}}
nix-env() {{
  [ "$1" = -p ] && [ "$3" = --set ] && echo "$2 ${{4#"$FAKE_STORE"}}" >> "$FAKE_PROFILES"
}}
""")
        self.env = {
            "PATH": str(tools),
            "HOME": str(self.root),
            "BASH_ENV": str(fakes),
            "XDG_STATE_HOME": str(self.state),
            "FAKE_ACTIVATIONS": str(self.activations),
            "FAKE_HOME_SWITCHES": str(self.home_switches),
            "FAKE_PROFILES": str(self.profiles),
            "FAKE_STORE": str(self.store),
            "NIX_REMOTE": str(self.store),
            "NIX_CONF_DIR": str(self.root / "no-system-settings"),
            "NIX_USER_CONF_FILES": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        }

    def remember(self, target):
        (self.state / "eksys").mkdir(parents=True, exist_ok=True)
        (self.state / "eksys" / "target").write_text(target + "\n")

    def remembered(self):
        target = self.state / "eksys" / "target"
        return target.read_text().strip() if target.exists() else None

    def run_command(self, *args, **env):
        return subprocess.run(args, cwd=self.repo, env=dict(self.env, **env),
                              capture_output=True, text=True)

    def write_flake(self, content):
        (self.repo / "flake.nix").write_text(content)
        # Give Nix a checkout boundary of its own, even if an ancestor of
        # the test directory looks like a Git repository.
        for args in (("init", "-q"), ("add", "flake.nix"), ("commit", "-qm", "Fixture")):
            result = self.run_command(GIT, *args)
            self.assertEqual(result.returncode, 0, result.stderr)

    def activated(self):
        """The systems activated so far, in order."""
        return self.activations.read_text().split() if self.activations.exists() else []

    def activation_count(self):
        return len(self.activated())

    def profile_changes(self):
        """The (profile, system) pairs root has set, in order."""
        if not self.profiles.exists():
            return []
        return [tuple(line.split()) for line in self.profiles.read_text().splitlines()]


class TargetSelectionTests(Workspace):
    def setUp(self):
        super().setUp()
        self.write_flake(HOSTS)

    def select(self, namespace, host="unmatched-hostname"):
        # Bash invoked with -c can skip BASH_ENV under an SSH session.
        return self.run_command(BASH, "-c",
                                f'source "$BASH_ENV"; source ./scripts/nix.sh; select_target {namespace}',
                                FAKE_HOST=host)

    def test_selects_the_configuration_named_after_the_hostname(self):
        for namespace, host in (("darwinConfigurations", "ek_pro"),
                                ("homeConfigurations", "dev_vm"),
                                ("homeConfigurations", "dev_vm_agent")):
            with self.subTest(host=host):
                result = self.select(namespace, host=host)
                self.assertEqual(result.stdout.strip(), host, result.stderr)

    def test_the_remembered_target_outranks_the_hostname(self):
        self.remember("ek_pro")
        for host in ("eksys", "unmatched-hostname"):
            with self.subTest(host=host):
                result = self.select("darwinConfigurations", host=host)
                self.assertEqual(result.stdout.strip(), "ek_pro", result.stderr)

    def test_selects_nothing_without_a_hostname_match_or_a_remembered_target(self):
        result = self.select("darwinConfigurations")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")

    def test_a_stale_target_stops_even_when_the_hostname_matches(self):
        self.remember("retired_host")
        result = self.select("darwinConfigurations", host="ek_pro")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("retired_host", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_a_remembered_target_that_no_longer_exists_is_never_substituted(self):
        self.remember("retired_host")
        result = self.select("darwinConfigurations")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "")

    def test_an_unselected_nixos_host_must_choose_a_fleet_target(self):
        result = self.select("nixosConfigurations", host="fixture")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fleet/fixture", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_private_selection_does_not_evaluate_the_public_flake(self):
        self.remember("fleet/fixture")
        (self.repo / "flake.nix").write_text('throw "unexpected public evaluation"')
        result = self.select("nixosConfigurations")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "fleet/fixture")


class FleetDispatchTests(Workspace):
    def record_python_arguments(self):
        runner = self.root / "bin/python3"
        runner.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        runner.chmod(0o700)

    def test_nixos_never_probes_the_workstation_github_login(self):
        marker = self.root / "gh-requested"
        with Path(self.env["BASH_ENV"]).open("a") as fakes:
            fakes.write('\ngh() { echo "$*" >> "$HOME/gh-requested"; echo synthetic-token; }\n')
        result = self.run_command(BASH, "scripts/nix.sh", "config", "show", "--json", FAKE_OS="NixOS")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("github.com", json.loads(result.stdout)["access-tokens"]["value"])
        result = self.run_command(JUST, "update", "nixpkgs", FAKE_OS="NixOS")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("just update fleet REV", result.stderr)
        self.assertFalse(marker.exists())

    def test_provisioning_commands_have_no_rebuild_side_effects(self):
        self.record_python_arguments()
        for command, expected in (
                (("fleet-key", "inspect", "fixture"), ("fleet_keys.py", "inspect", "fixture")),
                (("fleet-key", "register", "fixture", "SHA256:fake"), ("fleet_keys.py", "register", "fixture", "SHA256:fake")),
                (("fleet-key", "revoke", "fixture", "SHA256:fake"), ("fleet_keys.py", "revoke", "fixture", "SHA256:fake")),
                (("fleet-seed", "fixture", "a" * 64), ("fleet_seed.py", "send", "fixture", "a" * 64))):
            with self.subTest(command=command):
                result = self.run_command(JUST, *command)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["-B", "-I", "scripts/" + expected[0], *expected[1:]])
                blocked = self.run_command(JUST, *command, FAKE_OS="NixOS")
                self.assertNotEqual(blocked.returncode, 0)
                self.assertIn("admin Mac", blocked.stderr)
                self.assertEqual(blocked.stdout, "")
        self.assertIsNone(self.remembered())
        self.assertEqual(self.activated(), [])

    def test_deploy_dispatch_preserves_arguments_without_rebuilding(self):
        self.record_python_arguments()
        self.remember("fleet/previous")
        commit = "a" * 64
        system = "/nix/store/" + "b" * 32 + "-test-system"
        # Python validates hostnames. Neither shell should interpret them.
        literal = 'fixture $(echo expanded > "$HOME/unquoted")'
        apply = ("deploy-remote", "apply", "fixture", commit, "seed-" + commit, system + ".drv", system)
        for platform in ("Darwin", "Linux", "NixOS"):
            for command, expected in (
                    ((JUST, "deploy", "fixture"), ("deploy", "fixture", "main")),
                    ((JUST, "deploy", "fixture", commit), ("deploy", "fixture", commit)),
                    ((JUST, "deploy", literal), ("deploy", literal, "main")),
                    ((BASH, "./scripts/nix.sh", "deploy-remote", "status", literal),
                     ("deploy-remote", "status", literal)),
                    ((BASH, "./scripts/nix.sh", *apply), apply)):
                with self.subTest(platform=platform, command=command):
                    result = self.run_command(*command, FAKE_OS=platform)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.splitlines(),
                                     ["-B", "-I", "scripts/fleet_deploy.py", *expected])
                    self.assertFalse((self.root / "unquoted").exists())
                    self.assertEqual(self.remembered(), "fleet/previous")
                    self.assertFalse(self.store.exists())
                    self.assertEqual(self.profile_changes(), [])
                    self.assertEqual(self.activated(), [])
                    self.assertFalse(self.home_switches.exists())

    def test_only_opted_in_targets_reach_the_private_command(self):
        self.remember("fleet/node")
        # Keep this checkout without a flake. Private dispatch must happen
        # before public target enumeration, including on the update path.
        self.record_python_arguments()
        commit = "a" * 64
        for command, expected in (
                (("b",), ("rebuild", "fleet/node", "")),
                (("check", "fleet/eksys"), ("check", "fleet/eksys", "")),
                (("bt", "fleet/node", commit), ("select", "fleet/node", commit)),
                (("update", "fleet"), ("update", "fleet/node", "")),
                (("update", "fleet", "previous"), ("update", "fleet/node", "previous"))):
            with self.subTest(command=command):
                result = self.run_command(JUST, *command, FAKE_OS="NixOS")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), ["-B", "-I", "scripts/fleet.py", *expected])
                self.assertEqual(self.remembered(), "fleet/node")
        self.remember("ek_pro")
        self.write_flake(HOSTS)
        result = self.run_command(JUST, "update", "fleet")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires a selected fleet target", result.stderr)
        self.assertEqual(self.remembered(), "ek_pro")

    def test_nixos_sudo_receives_only_a_prebuilt_system(self):
        # There is no sudo in PATH. Use a recording function in its place.
        with Path(self.env["BASH_ENV"]).open("a") as fakes:
            fakes.write('\nsudo() { echo "$*"; test -z "$NIX_CONFIG$GH_TOKEN$GITHUB_TOKEN"; }\n')
        path = "/nix/store/" + "a" * 32 + "-test-system"
        result = self.run_command(BASH, "scripts/activate.sh", "nixos", path,
                                  GH_TOKEN="synthetic", NIX_CONFIG="max-jobs = 2")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"-H nixos-rebuild switch --store-path {path}")
        bad = self.run_command(BASH, "scripts/activate.sh", "nixos", path + "/extra")
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(bad.stdout, "")


class RebuildTests(Workspace):
    def setUp(self):
        super().setUp()
        self.env["FAKE_HOST"] = "ek_pro"
        tree = self.root / "system"
        (tree / "sw" / "bin").mkdir(parents=True)
        rebuild = tree / "sw" / "bin" / "darwin-rebuild"
        rebuild.write_text(f"#!{BASH}" + DARWIN_REBUILD)
        rebuild.chmod(0o755)
        packed = subprocess.run((NIX, "--store", str(self.store), "--offline",
                                 "--extra-experimental-features", "nix-command",
                                 "nar", "pack", str(tree)), env=self.env, capture_output=True)
        self.assertEqual(packed.returncode, 0, packed.stderr)
        self.dependencies = {}
        for name in ("dependency", "extra"):
            path = self.root / name
            path.mkdir()
            (path / "system.nar").write_bytes(packed.stdout)
            (path / "flake.nix").write_text(
                "{ outputs = { self }: { archive = ./system.nar; }; }\n")
            self.dependencies[name] = path
        self.lock = self.repo / "flake.lock"
        self.write_flake(SYSTEM % (self.dependencies["dependency"], self.dependencies["extra"]))
        result = self.run_command(BASH, "scripts/nix.sh", "flake", "lock")
        self.assertEqual(result.returncode, 0, result.stderr)

    def system(self, name):
        """The system that the flake defines for a target."""
        result = self.run_command(BASH, "scripts/nix.sh", "eval", "--raw",
                                  f".#darwinConfigurations.{name}.system.outPath")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_rebuild_activates_the_selected_and_requested_targets(self):
        result = self.run_command(JUST, "b", GH_TOKEN="synthetic", GITHUB_TOKEN="synthetic")
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_command(JUST, "bt", "spare")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.activated(), [self.system("ek_pro"), self.system("spare")])

    def test_root_records_and_activates_the_system_this_user_built(self):
        # Root cannot fetch the user's private inputs, so it must not evaluate
        # the flake again; only this user's build can reach them.
        result = self.run_command(JUST, "b")
        self.assertEqual(result.returncode, 0, result.stderr)
        system = self.system("ek_pro")
        self.assertEqual(self.profile_changes(), [("/nix/var/nix/profiles/system", system)])
        self.assertEqual(self.activated(), [system])

    def test_an_explicit_target_is_remembered_for_later_rebuilds(self):
        # The hostname matches ek_pro here, so the remembered value must win.
        result = self.run_command(JUST, "bt", "spare")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.remembered(), "spare")
        result = self.run_command(BASH, "-c",
                                  "source ./scripts/nix.sh; select_target darwinConfigurations")
        self.assertEqual(result.stdout.strip(), "spare", result.stderr)
        result = self.run_command(JUST, "b")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.activated(), [self.system("spare")] * 2)

    def test_a_failed_rebuild_is_not_remembered_recorded_or_activated(self):
        result = self.run_command(JUST, "bt", "no_such_host")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(self.remembered())
        self.assertEqual(self.profile_changes(), [])
        self.assertEqual(self.activated(), [])

    def test_bare_mac_name_requires_a_choice(self):
        for args in (("b",), ("bt", "eksys")):
            with self.subTest(args=args):
                result = self.run_command(JUST, *args, FAKE_HOST="eksys")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("public/eksys", result.stderr)
                self.assertIn("just check fleet/eksys main", result.stderr)
                self.assertIsNone(self.remembered())
        self.remember("eksys")
        result = self.run_command(JUST, "b")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("public/eksys", result.stderr)
        self.assertEqual(self.remembered(), "eksys")
        self.assertEqual(self.profile_changes(), [])
        self.assertEqual(self.activated(), [])

    def test_explicit_public_mac_is_remembered_and_reused(self):
        self.remember("eksys")
        for args in (("bt", "public/eksys"), ("b",)):
            result = self.run_command(JUST, *args, FAKE_LOGIN="ek")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.remembered(), "public/eksys")
        self.assertEqual(self.activated(), [self.system("eksys")] * 2)

    def test_personal_and_work_mac_logins_cannot_cross_activate(self):
        for target, login in (("fleet/eksys", "ekrieg"), ("public/eksys", "ekrieg"), ("ek_pro", "ek")):
            with self.subTest(target=target):
                result = self.run_command(JUST, "bt", target, FAKE_LOGIN=login)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Mac login", result.stderr)
                self.assertIsNone(self.remembered())
        self.assertEqual(self.profile_changes(), [])

    def test_work_vm_profiles_still_switch_as_the_user(self):
        for name in ("dev_vm", "dev_vm_agent"):
            for args in (("bt", name), ("b",)):
                result = self.run_command(JUST, *args, FAKE_OS="Linux")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.remembered(), name)
        self.assertEqual(self.home_switches.read_text().splitlines(),
                         ["dev_vm"] * 2 + ["dev_vm_agent"] * 2)
        self.assertEqual(self.profile_changes(), [])
        self.assertEqual(self.activated(), [])

    def test_public_checks_only_evaluate_and_preserve_selection(self):
        self.remember("spare")
        locked = self.lock.read_bytes()
        for target in ("public/eksys", "ek_pro", "dev_vm", "dev_vm_agent"):
            with self.subTest(target=target):
                result = self.run_command(JUST, "check", target)
                self.assertEqual(result.returncode, 0, result.stderr)
                name = target.split("/")[-1]
                self.assertRegex(result.stdout.strip(), rf"^/nix/store/[a-z0-9]{{32}}-{name}\.drv$")
        self.assertFalse((self.store / self.system("eksys").lstrip("/")).exists())
        self.assertEqual(self.lock.read_bytes(), locked)
        self.assertEqual(self.remembered(), "spare")
        self.assertEqual(self.profile_changes(), [])
        self.assertEqual(self.activated(), [])
        self.assertFalse(self.home_switches.exists())

    def test_invalid_targets_and_nonfleet_revisions_are_refused(self):
        for action in ("bt", "check"):
            for args in (("public/other",), ("../bad",), ("ek_pro#x",), ("ek_pro", "abc")):
                with self.subTest(action=action, args=args):
                    result = self.run_command(JUST, action, *args)
                    self.assertNotEqual(result.returncode, 0)
                    expected = "Invalid target" if len(args) == 1 else "Only fleet targets"
                    self.assertIn(expected, result.stderr)
        self.assertEqual(self.profile_changes(), [])
        self.assertIsNone(self.remembered())

    def test_failed_activation_keeps_previous_target(self):
        self.remember("ek_pro")
        result = self.run_command(JUST, "bt", "public/eksys", FAIL_ACTIVATION="1", FAKE_LOGIN="ek")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.remembered(), "ek_pro")
        self.assertIn("profile may have changed", result.stderr)
        # Confirm the user build actually reached the simulated privileged step.
        self.assertEqual(self.profile_changes(), [("/nix/var/nix/profiles/system", self.system("eksys"))])
        self.assertEqual(self.activated(), [])

    def test_public_mac_never_switches_on_linux(self):
        for system in ("Linux", "NixOS"):
            with self.subTest(system=system):
                result = self.run_command(JUST, "bt", "public/eksys", FAKE_OS=system)
                self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.profile_changes(), [])
        self.assertFalse(self.home_switches.exists())
        self.assertIsNone(self.remembered())

    def test_a_failed_update_leaves_the_lockfile_and_system_alone(self):
        locked = self.lock.read_bytes()
        # "extra" is unreachable but unused, so only updating it can fail.
        shutil.rmtree(self.dependencies["extra"])
        result = self.run_command(JUST, "update", "extra")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.activation_count(), 0)
        self.assertEqual(self.lock.read_bytes(), locked)
        result = self.run_command(JUST, "b")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.activation_count(), 1, "the skipped rebuild would have worked")

    def test_a_successful_update_activates_once(self):
        before = self.lock.read_bytes()
        (self.dependencies["dependency"] / "revision").write_text("new content")
        result = self.run_command(JUST, "update", "dependency")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.lock.read_bytes(), before)
        committed = self.run_command(GIT, "show", "HEAD:flake.lock")
        self.assertEqual(committed.returncode, 0, committed.stderr)
        self.assertEqual(committed.stdout, self.lock.read_text())
        self.assertEqual(self.activation_count(), 1)

    def test_private_client_cannot_be_updated_as_a_public_lock_input(self):
        before = self.lock.read_bytes()
        result = self.run_command(JUST, "update", "fleet-client")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("just update fleet", result.stderr)
        self.assertEqual(self.lock.read_bytes(), before)
        self.assertEqual(self.profile_changes(), [])
        self.assertEqual(self.activated(), [])

    def test_existing_nix_settings_and_any_configured_token_survive(self):
        for github, expected in (
            ("", "synthetic-token"),
            (" github.com=explicit-token", "explicit-token"),
            ("\nextra-access-tokens = github.com=extra-token", "extra-token"),
        ):
            with self.subTest(github=github or "supplied by gh"):
                config = "max-jobs = 3\naccess-tokens = gitlab.example=other-token" + github
                result = self.run_command(BASH, "scripts/nix.sh", "config", "show",
                                          "--json", NIX_CONFIG=config)
                self.assertEqual(result.returncode, 0, result.stderr)
                settings = json.loads(result.stdout)
                self.assertEqual(settings["max-jobs"]["value"], 3)
                self.assertEqual(settings["access-tokens"]["value"],
                                 {"gitlab.example": "other-token", "github.com": expected})


class FetchTests(Workspace):
    """A local bare repository stands in for GitHub."""

    def setUp(self):
        super().setUp()
        self.remote = self.repo / "remote.git"
        self.publisher = self.repo / "publisher"
        self.checkout = self.repo / "checkout"
        self.git(self.repo, "init", "-q", "--bare", str(self.remote))
        self.git(self.repo, "clone", "-q", str(self.remote), str(self.publisher))
        self.publish("main")
        self.publish("26.05")
        self.set_default("26.05")
        self.git(self.repo, "clone", "-q", str(self.remote), str(self.checkout))

    def git(self, cwd, *args):
        result = subprocess.run((GIT, *args), cwd=cwd, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def publish(self, branch):
        """Push a new commit to the remote branch and return its hash."""
        self.git(self.publisher, "commit", "-q", "--allow-empty", "--no-gpg-sign", "-m", branch)
        self.git(self.publisher, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        return self.git(self.publisher, "rev-parse", "HEAD")

    def set_default(self, branch):
        self.git(self.remote, "symbolic-ref", "HEAD", f"refs/heads/{branch}")

    def fetch(self):
        result = self.run_command(JUST, "--justfile", str(self.repo / "Justfile"),
                                  "--working-directory", str(self.checkout), "fetch")
        self.assertEqual(result.returncode, 0, result.stderr)
        return (self.git(self.checkout, "branch", "--show-current"),
                self.git(self.checkout, "rev-parse", "HEAD"))

    def test_fetch_moves_from_an_old_branch_to_the_default_branch(self):
        self.git(self.checkout, "checkout", "-q", "main")
        tip = self.publish("26.05")
        self.assertEqual(self.fetch(), ("26.05", tip))

    def test_fetch_follows_the_default_branch_to_a_new_release(self):
        tip = self.publish("26.11")
        self.set_default("26.11")
        self.assertEqual(self.fetch(), ("26.11", tip))
        tip = self.publish("26.11")
        self.assertEqual(self.fetch(), ("26.11", tip), "later fetches keep pulling the release")


if __name__ == "__main__":
    unittest.main()
