{
  description = "Pinned tools for Capstan and Keel in agentfiles";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";
  };

  outputs =
    { nixpkgs, ... }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "aarch64-darwin"
      ];
      forEachSystem = f: nixpkgs.lib.genAttrs systems (system: f (pkgsFor system));

      # bws and claude-code carry unfree licenses; allow just those through.
      pkgsFor =
        system:
        import nixpkgs {
          inherit system;
          config.allowUnfreePredicate =
            pkg: builtins.elem (nixpkgs.lib.getName pkg) [ "bws" "claude-code" ];
        };

      # Use upstream's patched release until nixpkgs ships the fix for CVE-2026-145650.
      capstanPnpm =
        pkgs:
        let
          version = "12.10.0";
          asset = {
            x86_64-linux = {
              platform = "linux-x64";
              hash = "sha256-VPcWfh1dA1zdg+zRqPTQbue7YsrwRjA8gRD7En+IEgc=";
            };
            aarch64-linux = {
              platform = "linux-arm64";
              hash = "sha256-W32pQGwGBO8/YnInjZESWa5gTXlSKvl+37uYuVRxbZk=";
            };
            aarch64-darwin = {
              platform = "darwin-arm64";
              hash = "sha256-s20q8nJC4ZCzDJv2IfunjkjxDMgw4gA+1dw+xuAQCvA=";
            };
          }.${pkgs.stdenv.hostPlatform.system};
        in
        pkgs.stdenv.mkDerivation {
          pname = "pnpm";
          inherit version;
          src = pkgs.fetchurl {
            url = "https://github.com/pnpm/pnpm/releases/download/v${version}/pnpm-${asset.platform}.tar.gz";
            inherit (asset) hash;
          };
          nativeBuildInputs = [ pkgs.makeWrapper ]
            ++ pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pkgs.autoPatchelfHook ];
          buildInputs = pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pkgs.stdenv.cc.cc.lib ];
          dontUnpack = true;
          dontStrip = true;
          installPhase = ''
            runHook preInstall
            mkdir -p "$out/bin"
            tar -xzf "$src" -C "$out/bin"
            ln -s pnpm "$out/bin/pn"
            makeWrapper "$out/bin/pnpm" "$out/bin/pnpx" --add-flags dlx
            ln -s pnpx "$out/bin/pnx"
            runHook postInstall
          '';
        };

      # Provide the same pinned tools on every node without touching its Nix profile.
      capstanTools =
        pkgs:
        pkgs.buildEnv {
          name = "capstan-tools";
          paths = [
            (pkgs.python3.withPackages (python: [ python.pyyaml ]))
            pkgs.nodejs_22
            (capstanPnpm pkgs)
          ];
        };

      # What the keel CLI runs, kept out of the workstation's own profile.
      # Full ansible bundles ansible-core plus the ansible.posix and
      # community.general collections, so keel configure needs no
      # ansible-galaxy network installs.
      keelTools =
        pkgs:
        pkgs.buildEnv {
          name = "keel-tools";
          paths = [
            pkgs.opentofu
            pkgs.jq
            pkgs.minisign
            pkgs.age
            pkgs.age-plugin-yubikey
            pkgs.bws
            pkgs.ansible
            (pkgs.python3.withPackages (python: [ python.pyyaml ]))
          ]
          # keel view's VNC viewer; the workstation that watches nodes is Linux.
          ++ pkgs.lib.optionals pkgs.stdenv.hostPlatform.isLinux [ pkgs.tigervnc ];
        };

      # Built on configured nodes by the nix/runtime/agent roles. Each role
      # gives its package a separate out-link so a node only downloads the
      # tools it enables.
      keelNodeTools =
        pkgs:
        pkgs.buildEnv {
          name = "keel-node-tools";
          paths = [
            pkgs.ripgrep
            pkgs.just
            pkgs.shellcheck
            pkgs.shfmt
            pkgs.jq
            pkgs.minisign
          ];
        };
    in
    {
      packages = forEachSystem (pkgs: {
        capstan-tools = capstanTools pkgs;
        keel-tools = keelTools pkgs;
        keel-node-tools = keelNodeTools pkgs;
        keel-kache = pkgs.kache;
        keel-claude-code = pkgs.claude-code;
        keel-codex = pkgs.codex;
        keel-paseo = pkgs.callPackage ./nix/keel-paseo { };
        default = capstanTools pkgs;
      });

      devShells = forEachSystem (pkgs: {
        default = pkgs.mkShell { packages = [ (capstanTools pkgs) ]; };
      });
    };
}
