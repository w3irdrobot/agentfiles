{
  lib,
  stdenv,
  nodejs_22,
  pnpm,
  pnpmConfigHook,
  fetchPnpmDeps,
  makeWrapper,
}:

# Paseo ships prebuilt JavaScript; nothing is compiled here. pnpmConfigHook
# installs dependencies with --ignore-scripts, so node-pty and esbuild use the
# binaries their packages ship. The allowBuilds list in pnpm-workspace.yaml
# only applies when installing locally to regenerate the lockfile.
stdenv.mkDerivation (finalAttrs: {
  pname = "keel-paseo";
  version = "0.21.5";

  # Only the pnpm pin files; default.nix is build machinery and has no
  # business in the output or the deps fetch. Bump the version here and in
  # package.json together, then refresh pnpmDeps.hash (see the keel README's
  # upgrade section).
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./package.json
      ./pnpm-lock.yaml
      ./pnpm-workspace.yaml
    ];
  };

  nativeBuildInputs = [
    nodejs_22
    pnpm
    pnpmConfigHook
    makeWrapper
  ];

  pnpmDeps = fetchPnpmDeps {
    pname = "keel-paseo";
    inherit (finalAttrs) version src;
    inherit pnpm;
    fetcherVersion = 5;
    hash = "sha256-d66H/tXUH2hoZTlv9FxYqh0Y2HdjGFLXX2ztd+7nka4=";
  };

  dontBuild = true;

  installPhase = ''
    runHook preInstall

    mkdir -p $out/lib/paseo $out/bin
    cp -a . $out/lib/paseo/
    # The pnpm shim resolves node from PATH; pin it to the Nix Node.js.
    makeWrapper $out/lib/paseo/node_modules/.bin/paseo $out/bin/paseo \
      --prefix PATH : ${nodejs_22}/bin

    runHook postInstall
  '';

  meta = {
    description = "Paseo, the agent daemon and CLI, from its signed npm release";
    homepage = "https://github.com/getpaseo/paseo";
    license = lib.licenses.asl20;
    mainProgram = "paseo";
    platforms = lib.platforms.linux ++ lib.platforms.darwin;
  };
})
