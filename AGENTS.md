# GitHub access on the fleet

Use the connected GitHub app for Codex repository operations. Local edits,
tests and commits use the checkout. If the app is unavailable, keep the
changes local and report which GitHub operation needs access.

Keep personal GitHub logins, tokens and forwarded SSH agents off servers.
The NixOS fetch service uses a dedicated read-only deploy key. Leave key
registration and revocation to the operator on the Mac. Use `just check`
for inspection. Publishing a change and activating it are separate decisions.
