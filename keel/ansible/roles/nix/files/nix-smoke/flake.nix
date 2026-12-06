{
  # The smoke build keel-verify runs as the execution user: a flake with no
  # inputs, so `nix build` needs no network and proves the daemon builds for
  # an untrusted, unprivileged user.
  description = "Keel Nix smoke build: an untrusted user builds through the daemon";
  outputs =
    _:
    let
      smoke = system: derivation {
        name = "keel-nix-smoke";
        inherit system;
        builder = "/bin/sh";
        args = [ "-c" "echo keel-nix-works > $out" ];
      };
    in
    {
      packages.x86_64-linux.default = smoke "x86_64-linux";
      packages.aarch64-linux.default = smoke "aarch64-linux";
    };
}
