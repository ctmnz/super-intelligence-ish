{
  description = "LocalCloud EC2 - Local QEMU/KVM EC2 service with FastAPI, custom Terraform provider, and Ansible playbooks";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  };

  outputs = { self, nixpkgs }:
    let
      supportedSystems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = nixpkgs.lib.genAttrs supportedSystems;

      pkgsFor = system:
        import nixpkgs {
          inherit system;
          config = {
            # Required for HashiCorp Terraform (BSL 1.1 license)
            allowUnfree = true;
          };
        };

      devPackagesFor = system:
        let
          pkgs = pkgsFor system;
          qemuPkg = if system == "x86_64-linux" then pkgs.qemu_kvm else pkgs.qemu;
        in
        with pkgs; [
          # Python backend (FastAPI, SQLite, pycdlib, pytest)
          python313
          uv
          sqlite

          # Virtualization (qemu-system-x86_64, qemu-img)
          qemuPkg

          # Terraform + Go (for building the custom Terraform provider)
          terraform
          go

          # Ansible playbooks & templates
          ansible

          # Networking, SSH, and verification CLI utilities
          openssh
          iproute2
          curl
          jq
          gnupg
          redis
          gnumake
        ];
    in
    {
      # Development shell with every tool required by the project:
      #   nix develop
      devShells = forAllSystems (system:
        let
          pkgs = pkgsFor system;
        in
        {
          default = pkgs.mkShell {
            name = "local-cloud-dev";
            packages = devPackagesFor system;

            shellHook = ''
              export PATH="$PWD/.venv/bin:$PATH"
              echo "============================================================"
              echo " LocalCloud EC2 Dev Shell (Nix Flake)"
              echo "============================================================"
              echo "  Python    : $(python3 --version)"
              echo "  uv        : $(uv --version)"
              echo "  QEMU      : $(qemu-system-x86_64 --version 2>/dev/null | head -n1 || echo 'not x86_64')"
              echo "  Go        : $(go version)"
              echo "  Terraform : $(terraform version | head -n1)"
              echo "  Ansible   : $(ansible --version | head -n1)"
              if [ -r /dev/kvm ] && [ -w /dev/kvm ]; then
                echo "  KVM       : available (/dev/kvm)"
              else
                echo "  KVM       : unavailable (QEMU will fall back to TCG emulation)"
              fi
              if [ -x /run/wrappers/bin/qemu-bridge-helper ] && [ -f /etc/qemu/bridge.conf ]; then
                echo "  Bridge    : configured ($(tr '\n' ' ' < /etc/qemu/bridge.conf))"
              else
                echo "  Bridge    : not configured (enable nixosModules.default or use user NAT mode)"
              fi
              echo "------------------------------------------------------------"
              echo "  Quick commands:"
              echo "    uv sync && uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload"
              echo "    localcloud --help"
              echo "    ./terraform/scripts/install-provider.sh"
              echo "    uv run pytest -v"
              echo "============================================================"
            '';
          };
        });

      # Convenient `nix run` entrypoints
      apps = forAllSystems (system:
        let
          pkgs = pkgsFor system;
          envPath = pkgs.lib.makeBinPath (devPackagesFor system);

          mkApp = name: description: script: {
            type = "app";
            meta.description = description;
            program = toString (pkgs.writeShellScript name ''
              export PATH="${envPath}:$PATH"
              ${script}
            '');
          };
        in
        {
          server = mkApp "local-cloud-server" "Start the LocalCloud EC2 FastAPI server and web UI" ''
            set -euo pipefail
            uv sync
            exec uv run uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload "$@"
          '';

          cli = mkApp "local-cloud-cli" "Run the localcloud CLI against the LocalCloud EC2 API" ''
            set -euo pipefail
            if [ ! -x .venv/bin/localcloud ]; then
              uv sync --quiet
            fi
            exec uv run localcloud "$@"
          '';

          install-provider = mkApp "local-cloud-install-provider" "Build and install the custom Go Terraform provider" ''
            set -euo pipefail
            exec ./terraform/scripts/install-provider.sh "$@"
          '';

          test = mkApp "local-cloud-test" "Run the LocalCloud EC2 pytest suite" ''
            set -euo pipefail
            uv sync
            exec uv run pytest -v "$@"
          '';
        });

      # Optional NixOS host module to declaratively enable KVM, virbr0 bridge,
      # and setuid qemu-bridge-helper for rootless internal VM networking.
      nixosModules.default = { config, lib, pkgs, ... }:
        let
          cfg = config.services.local-cloud;
        in
        {
          options.services.local-cloud = {
            enable = lib.mkEnableOption "LocalCloud EC2 host virtualization (KVM + virbr0 bridge helper)";

            bridges = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ "virbr0" ];
              description = "Linux bridges allowed in /etc/qemu/bridge.conf for rootless QEMU bridge networking.";
            };

            users = lib.mkOption {
              type = lib.types.listOf lib.types.str;
              default = [ ];
              description = "Host users granted access to the kvm and libvirtd groups.";
            };
          };

          config = lib.mkIf cfg.enable {
            virtualisation.libvirtd.enable = true;

            environment.etc."qemu/bridge.conf".text =
              lib.concatMapStringsSep "\n" (br: "allow ${br}") cfg.bridges + "\n";

            security.wrappers.qemu-bridge-helper = {
              setuid = true;
              owner = "root";
              group = "root";
              source = "${pkgs.qemu_kvm}/libexec/qemu-bridge-helper";
            };

            users.users = lib.genAttrs cfg.users (_: {
              extraGroups = [ "kvm" "libvirtd" ];
            });
          };
        };
    };
}
