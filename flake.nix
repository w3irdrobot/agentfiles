{
  description = "Pinned tools for Capstan and Keel, the agent harness and fleet tooling in agentfiles";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs =
    { nixpkgs, ... }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];
      # bws (the Bitwarden Secrets Manager CLI) is unfree in nixpkgs; allow just
      # that package by name and nothing else.
      forEachSystem =
        f:
        nixpkgs.lib.genAttrs systems (
          system:
          f (
            import nixpkgs {
              inherit system;
              config.allowUnfreePredicate = pkg: nixpkgs.lib.getName pkg == "bws";
            }
          )
        );

      # Capstan's scripts run with this Python, Node, and pnpm, and capstan-guard
      # with this gitleaks, so every node gets the versions in flake.lock without
      # touching its Nix profile.
      capstanTools =
        pkgs:
        pkgs.buildEnv {
          name = "capstan-tools";
          paths = [
            (pkgs.python3.withPackages (python: [ python.pyyaml ]))
            pkgs.nodejs_22
            pkgs.pnpm
            pkgs.gitleaks
          ];
        };

      # Keel's scripts run with this Python; the rest are the tools its commands
      # drive. Added up front so later tickets don't edit the flake.
      keelTools =
        pkgs:
        pkgs.buildEnv {
          name = "keel-tools";
          paths = [
            (pkgs.python3.withPackages (python: [ python.pyyaml ]))
            pkgs.opentofu
            pkgs.ansible
            pkgs.ansible-lint
            pkgs.bws
            pkgs.age
            pkgs.age-plugin-yubikey
            pkgs.just
          ];
        };
    in
    {
      packages = forEachSystem (pkgs: {
        capstan-tools = capstanTools pkgs;
        keel-tools = keelTools pkgs;
        default = capstanTools pkgs;
      });

      devShells = forEachSystem (pkgs: {
        default = pkgs.mkShell { packages = [ (capstanTools pkgs) ]; };
      });
    };
}
