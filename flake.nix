{
  description = "Pinned tools for Capstan, the agent harness in agentfiles";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs =
    { nixpkgs, ... }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];
      forEachSystem = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});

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
    in
    {
      packages = forEachSystem (pkgs: {
        capstan-tools = capstanTools pkgs;
        default = capstanTools pkgs;
      });

      devShells = forEachSystem (pkgs: {
        default = pkgs.mkShell { packages = [ (capstanTools pkgs) ]; };
      });
    };
}
