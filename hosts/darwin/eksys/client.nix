# Validate before inserting client data into SSH, Rex Lua or a builder entry.
# The public default has no hosts. The fleet workflow also checks that an
# explicitly selected client is nonempty and verifies the decoded host key.
client:
let
  fields = names: obj: builtins.isAttrs obj && builtins.attrNames obj == names;
  matches = pattern: value: builtins.isString value && builtins.match pattern value != null;
  validHost = host:
    (fields [ "alias" "rexId" "user" ] host
      || (fields [ "alias" "rexApp" "rexId" "user" ] host && builtins.isBool host.rexApp))
    && matches "[a-z]([a-z0-9-]{0,61}[a-z0-9])?" host.alias
    && matches "[a-z_][a-z0-9_-]{0,31}" host.user
    && matches "host:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}" host.rexId;

  indexBy = field: builtins.listToAttrs (map (host: {
    name = host.${field};
    value = host;
  }) client.hosts);
  unique = index: builtins.length (builtins.attrNames index) == builtins.length client.hosts;
  hosts = indexBy "alias";
  inherit (client) builder;
  validBuilder = builder == null || (
    fields [ "alias" "publicHostKey" ] builder
    && builtins.isString builder.alias && builtins.hasAttr builder.alias hosts
    # Base64 of a comment-free OpenSSH ed25519 key with an optional final LF.
    && matches "c3NoLWVkMjU1MTkgQUFBQUMzTnphQzFsWkRJMU5URTVBQUFBS[A-Za-z0-9+/]{58}[K=]" builder.publicHostKey
  );
in
if !(fields [ "builder" "hosts" "version" ] client
  && builtins.isInt client.version && client.version == 1 && builtins.isList client.hosts)
then throw "Invalid fleet client format. Expected version 1 with hosts and builder."
else if !(builtins.all validHost client.hosts)
then throw "Invalid fleet client host. Check the SSH alias, user and Rex ID."
else if !(unique hosts && unique (indexBy "rexId"))
then throw "Fleet client aliases and Rex IDs must each be unique."
else if !validBuilder
then throw "Invalid fleet builder. Check the host reference and pinned public key."
else { inherit hosts builder; }
